"""Kick lamp test (overtake assist T1): trial control, evaluation and the verification record.

Pure logic. The feature layer (features/kick_test.py) samples the device at
20 Hz into plain snapshot dicts, calls Controller.step and writes the lamp
request file that card reads (selfdrive/car/kick_lamp_test.py).

OvertakeKickVerified is written only after every stage below passes on the
current car and the person confirms what software cannot see (the cluster lamp,
no cluster warning, no DTC). A parked-only pass never sets it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
import secrets
import threading
import time
from typing import Any

KPH = 1 / 3.6

STAGES: dict[str, tuple[str, str, str]] = {
  "parked_left": ("parked", "left", "lamp"),
  "parked_right": ("parked", "right", "lamp"),
  "parked_lever": ("parked", "left", "lever"),
  "moving_left": ("moving", "left", "lamp"),
  "moving_right": ("moving", "right", "lamp"),
}
CONFIRMATIONS = ("clusterLamp", "noWarning", "noDtc")

LAMP_SECONDS = 17.        # one lamp trial: HOLD_MIN lit even when onset takes the full ONSET_MAX, plus margin
# PM 2026-12-08: end-to-end (page request -> lamp) within 1.0 s. The overtake signal lead is
# >= 3 s, so the design's 0.5 s is not needed. Segment times stay recorded.
ONSET_MAX = 1.
HOLD_MIN = 15.
OFF_MAX = 1.              # physical lamp off within 1 s of release
BLINKER_LATCH = .5        # carState holds the lamp 50 frames after it goes dark (update_blinker_from_lamp(50, ...))
GAP_MAX = .6              # carState latches the lamp for 0.5 s, so a longer dark gap is a real drop
SETTLE = 2.2              # samples kept after release: covers OFF_MAX plus the latch
LEVER_END_MAX = .3        # Kick must yield to the lever this fast
LEVER_WAIT = 12.          # how long a lever trial waits for the lever after the lamp is lit
PARKED_SPEED_MAX = .1      # with carState.standstill: the parked stages need the car truly stopped
LEVER_SKEW = .1            # card may stamp the end up to one sampler period before our lever sample
MOVING_BAND = (30 * KPH, 50 * KPH)
MOVING_ABORT = (25 * KPH, 60 * KPH)
BAND_HOLD = 2.
ARM_TIMEOUT = 30.         # armed only while already in band; give up quickly otherwise
HEARTBEAT_TIMEOUT = .75
WATCH_SECONDS = 5.
LC_OFF = 0                # log.LaneChangeState.off


def _finite(value: Any) -> bool:
  return type(value) in (int, float) and math.isfinite(value)


def _check(key: str, ok: bool, label: str, value: Any = None) -> dict:
  return {"key": key, "ok": bool(ok), "label": label, "value": value}


PARKED_STAGES = tuple(stage for stage, (place, _, _) in STAGES.items() if place == "parked")
# Real failures (not interruptions) withdraw an earlier verification.
FAILURE_ABORTS = frozenset({"desire", "driver"})


def preflight(stage: str, snap: dict, parked_ok: bool = False) -> list[dict]:
  """What must hold before a trial may start. Unknown counts as not OK.

  parked_ok: every parked stage has passed on this car. Moving stages stay locked until then,
  so a lamp is never first lit at speed.
  """
  place = STAGES[stage][0]
  kick = snap.get("kick") or {}
  checks = []
  if place == "moving":
    checks.append(_check("parked_first", parked_ok, "정차 시험 세 개를 먼저 통과"))
  checks += [
    _check("kick_configured", snap.get("kick_configured") is True, "차량 안전 설정에 Kick 허용(CANFD_BLINKER_KICK)이 있음"),
    _check("kick_param", snap.get("kick_param") is True, "설정 「CanfdBlinkerKick」 켜짐(켠 뒤 재시작)"),
    _check("onroad", snap.get("onroad") is True, "차량 시동 · 주행 준비 상태"),
    _check("signals", snap.get("cs_fresh") is True and snap.get("can_valid") is True and snap.get("panda_fresh") is True
           and snap.get("lc_state") is not None, "차량 · 모델 신호 수신 정상"),
    _check("kick_ready", kick.get("owner") is True and kick.get("admitted") is True and kick.get("ready") is True,
           "Kick 출력 준비(출력 점유 · 순정 SPAS 프레임 확인)"),
    _check("driver_signal", kick.get("driver_valid") is True, "운전자 레버 신호 읽힘"),
    _check("gear", snap.get("gear") == "drive", "기어 D"),
    _check("lamps_off", snap.get("left") is False and snap.get("right") is False, "깜빡이 꺼짐"),
    _check("lever_neutral", snap.get("drv_dir") == 0 and snap.get("lever") is False and snap.get("drv_valid") is True,
           "레버 중립"),
    _check("lane_change_off", snap.get("lc_state") == LC_OFF, "차로 변경 중 아님"),
  ]
  v = snap.get("v")
  if place == "parked":
    checks.append(_check("parked", _finite(v) and abs(v) < PARKED_SPEED_MAX and snap.get("standstill") is True
                         and snap.get("brake") is True, "정차 · 브레이크 밟음"))
  else:
    checks.append(_check("in_band", _finite(v) and MOVING_BAND[0] <= v <= MOVING_BAND[1], "시속 30–50km로 주행 중"))
  return checks


def _target(sample: dict, side: str) -> bool:
  return bool(sample.get(side))


def _known(sample: dict) -> bool:
  return isinstance(sample.get("left"), bool) and isinstance(sample.get("right"), bool)


def evaluate(kind: str, side: str, samples: list[dict], requested_at: float, released_at: float | None,
             lamp_id: str, lever_at: float | None = None) -> dict:
  """Judge one trial from its samples. Every check is reported; the trial passes only if all pass."""
  other = "right" if side == "left" else "left"
  window = [s for s in samples if s["t"] >= requested_at]
  live = [s for s in window if released_at is None or s["t"] <= released_at]
  checks = []

  before_lever = [s for s in live if lever_at is None or s["t"] < lever_at]
  ours = [s["kick"] for s in window if isinstance(s.get("kick"), dict) and s["kick"].get("request_id") == lamp_id]
  accepted = next((k["request_started"] for k in ours if _finite(k.get("request_started"))), None)
  first_sent = next((k["first_sent"] for k in ours if _finite(k.get("first_sent"))), None)
  # Only a lamp after Kick really submitted a frame, and before any lever press, is Kick's lamp.
  onset_sample = None if first_sent is None else next(
    (s for s in before_lever if s["t"] >= first_sent and _target(s, side)), None)
  onset = None if onset_sample is None else onset_sample["t"] - requested_at
  checks.append(_check("onset", onset is not None and onset <= ONSET_MAX, "요청 후 1초 안에 깜빡이 켜짐",
                       None if onset is None else round(onset, 3)))
  split = {"total": None if onset_sample is None else round(onset_sample["t"] - requested_at, 3),
           "accepted": None if accepted is None else round(accepted - requested_at, 3),
           "sent": None if first_sent is None or accepted is None else round(first_sent - accepted, 3),
           "lamp_after_sent": None if first_sent is None or onset_sample is None else round(onset_sample["t"] - first_sent, 3)}

  # After a lever press the stock lamp follows the driver, so only the Kick-owned part is judged.
  checks.append(_check("opposite", not any(_target(s, other) for s in (window if kind == "lamp" else before_lever)),
                       "반대쪽 깜빡이는 켜지지 않음"))
  misread = [s for s in before_lever if s.get("drv_dir") != 0]
  invalid = [s for s in before_lever if s.get("drv_valid") is not True]
  stalk_moved = len({tuple(s.get("stalk") or ()) for s in before_lever}) > 1
  checks.append(_check("driver", bool(before_lever) and not misread and not invalid and not stalk_moved,
                       "운전자 레버 입력으로 읽히지 않음",
                       "misread" if misread or stalk_moved else "invalid" if invalid else None))
  checks.append(_check("desire", bool(window) and all(s.get("lc_state") == LC_OFF for s in window),
                       "차로 변경 상태는 꺼진 채 유지"))
  errors = [tuple(s["can_err"]) for s in window if isinstance(s.get("can_err"), (list, tuple))]
  missing = len(window) - len(errors)   # Panda telemetry lost mid-trial fails closed
  checks.append(_check("can", missing == 0 and len(errors) >= 2 and errors[0] == errors[-1]
                       and not any(s.get("bus_off") for s in window), "CAN 오류 카운터 변화 없음",
                       f"판다 상태 {missing}회 빠짐" if missing else
                       None if len(errors) < 2 else [b - a for a, b in zip(errors[0], errors[-1], strict=True)]))

  if kind == "lamp":
    held = 0.
    if onset_sample is not None:
      last = onset_sample["t"]
      for s in live:
        if s["t"] < onset_sample["t"]:
          continue
        if _target(s, side):
          if s["t"] - last > GAP_MAX:
            break
          last = s["t"]
      end = released_at if released_at is not None and released_at - last <= GAP_MAX else last
      held = end - onset_sample["t"]
    checks.append(_check("held", held >= HOLD_MIN, "15초 이상 계속 켜짐", round(held, 2)))
    after = [s for s in window if released_at is not None and s["t"] >= released_at]
    off_at = None
    # A missing carState is not a dark lamp: every sample after release must be known.
    if after and all(_known(s) for s in after):
      for index, s in enumerate(after):
        if not _target(s, side) and not any(_target(rest, side) for rest in after[index:]):
          off_at = s["t"]
          break
    # carState reads dark BLINKER_LATCH after the lamp; judge the lamp, report the raw value too.
    off = None if off_at is None else max(off_at - released_at - BLINKER_LATCH, 0.)
    checks.append(_check("off", off is not None and off <= OFF_MAX, "끈 뒤 1초 안에 꺼짐", None if off is None else round(off, 3)))
    split["off_raw"] = None if off_at is None else round(off_at - released_at, 3)
  else:
    checks.append(_check("lever", lever_at is not None, "레버 조작 감지"))
    statuses = [s["kick"] for s in window if isinstance(s.get("kick"), dict) and _finite(s["kick"].get("time"))]
    first_ours = min((k["time"] for k in statuses if k.get("request_id") == lamp_id), default=None)
    end_status = None
    if lever_at is not None and first_ours is not None:
      # The end is the first card status written after Kick first reported our request without it.
      # A cached status from before acceptance is older than that and never counts.
      end_status = min((k["time"] for k in statuses if k["time"] > first_ours and k.get("request_id") != lamp_id),
                       default=None)
    # Card stamps its status when written (10 Hz) and our lever time is when the sample arrived, so an
    # end up to LEVER_SKEW early counts as zero. Earlier than that Kick had already quit: not a yield.
    yielded = None if end_status is None else end_status - lever_at
    if yielded is not None and yielded >= -(LEVER_SKEW + 1e-6):   # float stamps: exactly one period early counts
      yielded = max(yielded, 0.)
    checks.append(_check("yield", yielded is not None and 0. <= yielded <= LEVER_END_MAX, "레버를 쓰면 0.3초 안에 Kick 요청 종료",
                         None if yielded is None else round(yielded, 3)))
    # Any status card wrote after that end still carrying our request is a restart.
    resumed = end_status is not None and any(k["time"] > end_status and k.get("request_id") == lamp_id for k in statuses)
    checks.append(_check("no_resume", end_status is not None and not resumed, "레버를 놓은 뒤 다시 켜지지 않음"))
  return {"passed": all(c["ok"] for c in checks), "checks": checks, "split": split}


@dataclass
class Trial:
  stage: str
  token: str
  beat: float
  state: str = "armed"            # armed -> running -> settling
  lamp_id: str = ""
  requested_at: float | None = None
  released_at: float | None = None
  lever_at: float | None = None
  band_since: float | None = None
  armed_at: float = 0.
  samples: list = field(default_factory=list)

  @property
  def place(self) -> str:
    return STAGES[self.stage][0]

  @property
  def side(self) -> str:
    return STAGES[self.stage][1]

  @property
  def kind(self) -> str:
    return STAGES[self.stage][2]


class Controller:
  def __init__(self, results: dict | None = None, fingerprint: str = ""):
    self.trial: Trial | None = None
    self.results: dict[str, dict] = dict(results or {})
    self.fingerprint = fingerprint
    self.watched_at = -math.inf
    self.notice: str | None = None
    self.changed = False          # results changed since the store last saved them
    self.version = 0              # bumped with every new result; a save only clears `changed` for the version it wrote
    self.revoke = False           # a real failure: the feature layer clears OvertakeKickVerified

  def watched(self, now: float) -> bool:
    return self.trial is not None or 0 <= now - self.watched_at < WATCH_SECONDS

  def heartbeat(self, now: float, token: str | None = None) -> None:
    self.watched_at = now
    if (self.trial is not None and token is not None and
        secrets.compare_digest(token.encode("utf-8", "surrogatepass"), self.trial.token.encode())):
      self.trial.beat = now

  def start(self, now: float, stage: str, snap: dict) -> tuple[bool, str | None, str | None]:
    if stage not in STAGES:
      return False, "알 수 없는 시험입니다.", None
    if self.trial is not None:
      return False, "이미 진행 중인 시험이 있습니다.", None
    failed = [c["label"] for c in preflight(stage, snap, self.parked_ok()) if not c["ok"]]
    if failed:
      return False, "준비가 안 됐습니다: " + ", ".join(failed), None
    token = secrets.token_urlsafe(24)
    self.trial = Trial(stage, token, beat=now, armed_at=now)
    self.watched_at = now
    self.notice = None
    if self.trial.place == "parked":
      self._run(now)
    return True, None, token

  def stop(self, now: float, reason: str = "user") -> None:
    trial = self.trial
    if trial is None or trial.state == "settling":
      return  # the lamp is already released; let the judgement finish
    if trial.state == "running":
      self._finish(now, aborted=reason)
    else:
      self.trial = None
      self.notice = _ABORT_TEXT.get(reason, reason)

  def cancel(self) -> None:
    """Drop any trial at once, whatever its state, without recording a result (reset)."""
    self.trial = None

  def lamp(self) -> dict | None:
    trial = self.trial
    if trial is None or trial.state != "running":
      return None
    return {"id": trial.lamp_id, "direction": trial.side, "started": trial.requested_at}

  def _run(self, now: float) -> None:
    trial = self.trial
    trial.state, trial.requested_at = "running", now
    trial.lamp_id = f"kick-test:{trial.stage}:{secrets.token_hex(6)}"

  def _finish(self, now: float, aborted: str | None = None) -> None:
    trial = self.trial
    trial.released_at = now
    if aborted is None:
      trial.state = "settling"
      return
    self.results[trial.stage] = {"passed": False, "aborted": aborted, "checks": [], "fingerprint": self.fingerprint,
                                 "at": time.time_ns() // 1_000_000_000}
    self.changed = True
    self.version += 1
    self.revoke |= aborted in FAILURE_ABORTS
    self.notice = _ABORT_TEXT.get(aborted, aborted)
    self.trial = None

  def step(self, now: float, snap: dict) -> dict | None:
    """Advance the trial on one snapshot. Returns the lamp to request now, or None."""
    trial = self.trial
    if trial is None:
      return None
    if trial.state != "settling" and now - trial.beat > HEARTBEAT_TIMEOUT:
      self.stop(now, "page")
      return None
    if trial.state == "armed":
      return self._armed(now, snap)
    trial.samples.append({**_sample_fields(snap), "t": now})
    if trial.state == "running":
      reason = self._abort_reason(snap)
      if reason is not None:
        self._finish(now, aborted=reason)
        return None
      if trial.kind == "lamp" and now - trial.requested_at >= LAMP_SECONDS:
        self._finish(now)
      elif trial.kind == "lever":
        self._lever(now, snap)
    elif trial.state == "settling" and now - trial.released_at >= (SETTLE if trial.kind == "lamp" else 1.):
      result = evaluate(trial.kind, trial.side, trial.samples, trial.requested_at, trial.released_at,
                        trial.lamp_id, trial.lever_at)
      self.results[trial.stage] = {**result, "fingerprint": self.fingerprint, "at": time.time_ns() // 1_000_000_000}
      self.changed = True
      self.version += 1
      self.revoke |= not result["passed"]
      self.notice = None
      self.trial = None
    return self.lamp()

  def _armed(self, now: float, snap: dict) -> None:
    trial = self.trial
    common = [c for c in preflight(trial.stage, snap, self.parked_ok()) if c["key"] not in ("lamps_off", "lever_neutral", "in_band")]
    if not all(c["ok"] for c in common):
      self.stop(now, "conditions")
      return None
    v = snap.get("v")
    if not _finite(v) or not MOVING_ABORT[0] <= v <= MOVING_ABORT[1]:
      self.stop(now, "speed")
      return None
    if now - trial.armed_at >= ARM_TIMEOUT:
      self.stop(now, "timeout")
      return None
    # Every start condition, judged on this same frame, before any lamp is published.
    in_band = all(c["ok"] for c in preflight(trial.stage, snap, self.parked_ok()))
    trial.band_since = (trial.band_since if trial.band_since is not None else now) if in_band else None
    if trial.band_since is not None and now - trial.band_since >= BAND_HOLD:
      self._run(now)
      trial.samples.append({**_sample_fields(snap), "t": now})
      return self.lamp()
    return None

  def _abort_reason(self, snap: dict) -> str | None:
    trial = self.trial
    if snap.get("cs_fresh") is not True or snap.get("can_valid") is not True:
      return "signals"
    if snap.get("gear") != "drive":
      return "gear"
    v = snap.get("v")
    if not _finite(v):
      return "signals"
    if trial.place == "parked" and (abs(v) >= PARKED_SPEED_MAX or snap.get("standstill") is not True
                                    or snap.get("brake") is not True):
      return "moved"
    if trial.place == "moving" and not MOVING_ABORT[0] <= v <= MOVING_ABORT[1]:
      return "speed"
    # Release at once, not after the trial: with LaneChangeNeedTorque=0 a lamp read as the
    # driver, or a lane change starting, could move the car at 30-50 km/h.
    if snap.get("lc_state") != LC_OFF:
      return "desire"
    if trial.lever_at is None and (snap.get("drv_valid") is not True or (trial.kind == "lamp" and snap.get("drv_dir") != 0)):
      return "driver"
    return None

  def _lever(self, now: float, snap: dict) -> None:
    trial = self.trial
    first = trial.samples[0]
    lit = any(_target(s, trial.side) for s in trial.samples)
    if trial.lever_at is None:
      if snap.get("drv_dir") not in (0, None) or snap.get("lever") is True or tuple(snap.get("stalk") or ()) != tuple(first.get("stalk") or ()):
        trial.lever_at = now
      elif now - trial.requested_at >= (LEVER_WAIT if lit else 2.):
        self._finish(now)
      return
    kick = snap.get("kick") or {}
    if kick.get("request_id") != trial.lamp_id or now - trial.lever_at >= 1.:
      # Release our side too; Kick has already consumed the id and never restarts it.
      self._finish(now)

  def parked_ok(self) -> bool:
    return all(self.results.get(stage, {}).get("passed") is True and self.fingerprint and
               self.results[stage].get("fingerprint") == self.fingerprint for stage in PARKED_STAGES)

  def verification(self, results: dict | None = None) -> dict:
    results = self.results if results is None else results
    missing = [stage for stage in STAGES
               if not (results.get(stage, {}).get("passed") is True
                       and results[stage].get("fingerprint") == self.fingerprint and self.fingerprint)]
    return {"complete": not missing, "missing": missing}

  def public(self, now: float) -> dict:
    trial = self.trial
    current = None
    if trial is not None:
      elapsed = 0. if trial.requested_at is None else now - trial.requested_at
      current = {"stage": trial.stage, "state": trial.state, "elapsed": round(max(elapsed, 0.), 1),
                 "seconds": LAMP_SECONDS if trial.kind == "lamp" else LEVER_WAIT,
                 "lever": trial.lever_at is not None, "inBand": trial.band_since is not None}
    return {"trial": current, "results": self.results, "notice": self.notice, **self.verification()}


_ABORT_TEXT = {
  "user": "시험을 멈췄습니다.",
  "page": "페이지 연결이 끊겨 깜빡이를 껐습니다.",
  "signals": "차량 신호가 끊겨 시험을 멈췄습니다.",
  "gear": "기어가 D가 아니어서 시험을 멈췄습니다.",
  "moved": "차가 움직이거나 브레이크가 풀려 시험을 멈췄습니다.",
  "speed": "속도가 시속 25–60km 밖으로 나가 시험을 멈췄습니다.",
  "conditions": "준비 조건이 깨져 대기를 멈췄습니다.",
  "timeout": "30초 안에 조건이 2초 이어지지 않아 대기를 멈췄습니다.",
  "desire": "차로 변경 상태가 켜져 깜빡이를 바로 껐습니다.",
  "driver": "깜빡이가 운전자 레버로 읽혀(또는 레버 신호가 끊겨) 바로 껐습니다.",
}

_SAMPLE_KEYS = ("left", "right", "drv_dir", "drv_valid", "stalk", "lever", "lc_state", "can_err", "bus_off", "kick", "v")


def _sample_fields(snap: dict) -> dict:
  return {key: snap.get(key) for key in _SAMPLE_KEYS}


def kick_configured(car_params) -> bool:
  from opendbc.car.hyundai.values import HyundaiSafetyFlags

  return bool(car_params.brand == "hyundai" and not car_params.passive and any(
    cfg.safetyParam & HyundaiSafetyFlags.CANFD_BLINKER_KICK for cfg in car_params.safetyConfigs))


def snapshot(sm, now: float, *, kick_status: dict | None, onroad: bool, kick_param: bool, configured: bool) -> dict:
  """Plain dict of the inputs the trial needs, from a SubMaster-like object. Stale inputs read as unknown."""
  def fresh(service: str, limit: float) -> bool:
    return bool(sm.valid[service] and sm.alive[service] and 0 <= now - sm.recv_time[service] < limit)

  snap: dict[str, Any] = {"onroad": onroad, "kick_param": kick_param, "kick_configured": configured,
                          "cs_fresh": fresh("carState", .3), "panda_fresh": fresh("pandaStates", .75)}
  if snap["cs_fresh"]:
    cs = sm["carState"]
    snap.update(can_valid=bool(cs.canValid), v=float(cs.vEgo), gear=str(cs.gearShifter), standstill=bool(cs.standstill),
                brake=bool(cs.brakePressed), left=bool(cs.leftBlinker), right=bool(cs.rightBlinker),
                drv_dir=int(cs.turnSignalDriverDirection), drv_valid=bool(cs.turnSignalDriverValid),
                stalk=[int(cs.leftBlinkerStalkCount), int(cs.rightBlinkerStalkCount)], lever=bool(cs.blinkerLever))
  if fresh("modelV2", .3):
    snap["lc_state"] = int(sm["modelV2"].meta.laneChangeState.raw)
  if snap["panda_fresh"] and len(sm["pandaStates"]) > 0:
    panda = sm["pandaStates"][0]
    states = (panda.canState0, panda.canState1, panda.canState2)
    snap["can_err"] = [int(state.totalErrorCnt) for state in states]
    snap["bus_off"] = any(bool(state.busOff) for state in states)
  if isinstance(kick_status, dict) and _finite(kick_status.get("time")) and 0 <= now - kick_status["time"] < .5:
    snap["kick"] = kick_status
  return snap


class Store:
  """Stage results survive between the parked and the driving session."""
  def __init__(self, path: str):
    self.path = path
    self.lock = threading.Lock()   # the sampler and /verify both save: keep-the-grant reads must not race a grant

  def _read(self) -> dict:
    try:
      with open(self.path, encoding="utf-8") as f:
        value = json.load(f)
    except (OSError, ValueError):
      return {}
    return value if isinstance(value, dict) else {}

  def load(self) -> dict:
    results = self._read().get("results")
    return {k: v for k, v in results.items() if k in STAGES and isinstance(v, dict)} if isinstance(results, dict) else {}

  def verified_fingerprint(self) -> str:
    """The car OvertakeKickVerified was granted for; empty when none."""
    value = self._read().get("verified")
    return value if isinstance(value, str) else ""

  def save(self, results: dict, verified: str | None = None) -> None:
    """Write results; verified=None keeps the stored grant, "" clears it."""
    with self.lock:
      if verified is None:
        verified = self.verified_fingerprint()
      os.makedirs(os.path.dirname(self.path), exist_ok=True)
      temporary = f"{self.path}.{secrets.token_hex(4)}.tmp"
      try:
        with open(temporary, "w", encoding="utf-8") as f:
          json.dump({"results": results, "verified": verified}, f, ensure_ascii=False)
        os.replace(temporary, self.path)
      finally:
        if os.path.exists(temporary):
          os.unlink(temporary)
