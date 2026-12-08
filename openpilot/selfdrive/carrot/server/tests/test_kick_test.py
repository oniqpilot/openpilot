import asyncio
import threading
from types import SimpleNamespace as NS

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.car import kick_lamp_test
from openpilot.selfdrive.carrot.server.features import kick_test as feature, params as params_feature
from openpilot.selfdrive.carrot.server.services import kick_test, param_changes
from openpilot.selfdrive.carrot.server.services import params as params_service

DT = .05
KPH = 1 / 3.6


def snap(t, **changes):
  base = {
    "onroad": True, "kick_param": True, "kick_configured": True, "cs_fresh": True, "panda_fresh": True,
    "can_valid": True, "v": 0., "gear": "drive", "standstill": True, "brake": True, "left": False, "right": False,
    "drv_dir": 0, "drv_valid": True, "stalk": [0, 0], "lever": False, "lc_state": 0, "can_err": [0, 0, 0],
    "bus_off": False,
    "kick": {"time": t, "owner": True, "admitted": True, "ready": True, "driver_valid": True,
             "request_id": None, "first_sent": None},
  }
  base.update(changes)
  return base


class Car:
  """A synthetic car: the lamp follows the Kick request with a delay, like the cluster and the 0.5 s carState latch."""
  def __init__(self, controller, *, on_delay=.3, off_delay=.7, place="parked"):
    self.c = controller
    self.on_delay, self.off_delay = on_delay, off_delay
    self.place = place
    self.lamp_since = self.dark_since = None
    self.side = None
    self.kick_id = None
    self.first_sent = None
    self.overrides = {}

  def frame(self, t, lamp):
    if lamp is not None:
      self.dark_since = None
      if self.lamp_since is None:
        self.lamp_since, self.side, self.kick_id, self.first_sent = t, lamp["direction"], lamp["id"], t + .1
    elif self.lamp_since is not None and self.dark_since is None:
      self.dark_since, self.kick_id = t, None
    lit = (self.lamp_since is not None and t - self.lamp_since >= self.on_delay and
           (self.dark_since is None or t - self.dark_since < self.off_delay))
    if self.dark_since is not None and not lit:
      self.lamp_since = None
    s = snap(t, left=lit and self.side == "left", right=lit and self.side == "right")
    s["kick"] = {**s["kick"], "request_id": self.kick_id, "first_sent": self.first_sent if self.kick_id else None,
                 "request_started": self.lamp_since if self.kick_id else None}
    if self.place == "moving":
      s.update(v=40 * KPH, standstill=False, brake=False)
    for key, value in self.overrides.items():
      s[key] = value(t) if callable(value) else value
    return s

  def run(self, start, seconds, token=None):
    t, lamp = start, self.c.lamp()
    end = start + seconds
    while t < end and (self.c.trial is not None or t - start < .2):
      t = round(t + DT, 3)
      self.c.heartbeat(t, token)
      lamp = self.c.step(t, self.frame(t, lamp))
    return t


def start_parked(stage="parked_left", t=100.):
  c = kick_test.Controller(fingerprint="HYUNDAI_IONIQ_9")
  ok, error, token = c.start(t, stage, snap(t))
  assert ok, error
  return c, token


def test_parked_lamp_trial_passes_on_a_healthy_car():
  c, token = start_parked()
  assert c.lamp()["direction"] == "left" and c.lamp()["id"].startswith(kick_lamp_test.PREFIX)
  Car(c).run(100., 25., token)
  result = c.results["parked_left"]
  assert result["passed"], [ch for ch in result["checks"] if not ch["ok"]]
  values = {ch["key"]: ch["value"] for ch in result["checks"]}
  # End to end from the page request (PM: <= 1.0 s); segment times are kept.
  assert values["onset"] == pytest.approx(.4, abs=.06)
  assert result["split"]["accepted"] == pytest.approx(.05, abs=.06)
  assert values["held"] >= 15.
  # carState reads dark 0.5 s after the lamp; the gate judges the lamp.
  assert values["off"] == pytest.approx(.3, abs=.06)
  assert result["split"]["off_raw"] == pytest.approx(.8, abs=.06)
  assert result["split"]["sent"] == pytest.approx(.1, abs=.06)
  assert c.trial is None and c.lamp() is None


@pytest.mark.parametrize("fault, failed", [
  ({"on_delay": 1.1}, "onset"),                                      # lamp later than 1 s end to end
  ({"off_delay": 1.9}, "off"),                                       # lamp lingers after release
  ({"overrides": {"can_err": lambda t: [0, 3 if t > 105 else 0, 0]}}, "can"),
  ({"overrides": {"right": lambda t: 106 < t < 106.1}}, "opposite"),
])
def test_parked_lamp_trial_fails_each_criterion(fault, failed):
  c, token = start_parked()
  car = Car(c, **{k: v for k, v in fault.items() if k != "overrides"})
  car.overrides = fault.get("overrides", {})
  car.run(100., 25., token)
  result = c.results["parked_left"]
  assert not result["passed"]
  assert [ch["key"] for ch in result["checks"] if not ch["ok"]] == [failed]


@pytest.mark.parametrize("overrides, reason", [
  ({"drv_dir": lambda t: 1 if 103 < t < 103.2 else 0}, "driver"),   # lamp read as the driver
  ({"drv_valid": lambda t: t < 103}, "driver"),                     # lever can no longer be judged
  ({"lc_state": lambda t: 1 if t > 104 else 0}, "desire"),          # a lane change is starting
  ({"lc_state": lambda t: None if t > 104 else 0}, "desire"),       # model state unknown
])
def test_dangerous_readings_release_the_lamp_at_once(overrides, reason):
  c, token = start_parked()
  car = Car(c)
  car.overrides = overrides
  t, lamp = 100., c.lamp()
  while c.trial is not None and t < 120:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
  assert t < 104.2 and lamp is None                 # released on the first bad frame, not after 16 s
  assert c.results["parked_left"]["aborted"] == reason and c.revoke


def test_interruptions_do_not_revoke_but_real_failures_do():
  c, token = start_parked()
  Car(c).run(100., 1., token)
  c.stop(101.)
  assert c.results["parked_left"]["aborted"] == "user" and not c.revoke
  c, token = start_parked()
  Car(c, on_delay=1.1).run(100., 25., token)
  assert not c.results["parked_left"]["passed"] and c.revoke


def test_dropped_lamp_fails_the_hold():
  c, token = start_parked()
  car = Car(c)
  car.overrides = {"left": lambda t: car.lamp_since is not None and t - car.lamp_since >= .3 and not 107 < t < 108}
  car.run(100., 25., token)
  checks = {ch["key"]: ch for ch in c.results["parked_left"]["checks"]}
  assert not checks["held"]["ok"] and checks["held"]["value"] < 15


def test_lost_heartbeat_releases_the_lamp_and_records_an_abort():
  c, token = start_parked()
  car = Car(c)
  lamp = c.lamp()
  t = 100.
  for _ in range(40):
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
  assert lamp is not None
  # Another client beating without the token does not keep the lamp alive.
  for _ in range(20):
    t = round(t + DT, 3)
    c.heartbeat(t, "someone-else")
    lamp = c.step(t, car.frame(t, lamp))
  assert lamp is None and c.trial is None
  assert c.results["parked_left"] == {**c.results["parked_left"], "passed": False, "aborted": "page"}


@pytest.mark.parametrize("change, reason", [
  ({"brake": False}, "moved"),
  ({"v": .5}, "moved"),
  ({"gear": "park"}, "gear"),
  ({"cs_fresh": False}, "signals"),
])
def test_parked_trial_aborts_when_the_car_is_not_held(change, reason):
  c, token = start_parked()
  car = Car(c)
  [(key, value)] = change.items()
  car.overrides = {key: lambda t: value if t > 102 else snap(t)[key]}
  car.run(100., 25., token)
  assert c.results["parked_left"]["aborted"] == reason
  assert c.lamp() is None


@pytest.mark.parametrize("change, missing", [
  ({"kick_configured": False}, "kick_configured"),
  ({"kick_param": False}, "kick_param"),
  ({"brake": False}, "parked"),
  ({"gear": "park"}, "gear"),
  ({"left": True}, "lamps_off"),
  ({"drv_dir": 2}, "lever_neutral"),
  ({"kick": None}, "kick_ready"),
  ({"lc_state": None}, "signals"),
])
def test_start_refuses_unless_every_precondition_holds(change, missing):
  c = kick_test.Controller(fingerprint="HYUNDAI_IONIQ_9")
  s = snap(100., **change)
  assert [ch["key"] for ch in kick_test.preflight("parked_left", s) if not ch["ok"]][:1] == [missing]
  ok, error, token = c.start(100., "parked_left", s)
  assert not ok and token is None and c.trial is None and error.startswith("준비가 안 됐습니다")


def test_unknown_stage_and_second_trial_are_refused():
  c, _ = start_parked()
  assert c.start(100.1, "parked_right", snap(100.1))[0] is False
  assert kick_test.Controller().start(100., "overtake", snap(100.))[0] is False


PASSED = {"passed": True, "checks": [], "fingerprint": "HYUNDAI_IONIQ_9"}


def parked_done():
  return {stage: dict(PASSED) for stage in kick_test.PARKED_STAGES}


def test_moving_stages_stay_locked_until_parked_stages_pass():
  c = kick_test.Controller(parked_done(), fingerprint="HYUNDAI_IONIQ_9")
  del c.results["parked_lever"]
  moving = snap(100., v=40 * KPH, standstill=False, brake=False)
  ok, error, _ = c.start(100., "moving_left", moving)
  assert not ok and "정차 시험 세 개를 먼저 통과" in error
  c.results["parked_lever"] = {**PASSED, "fingerprint": "KIA_EV9"}    # passed on another car does not count
  assert not c.start(100., "moving_left", moving)[0]
  c.results["parked_lever"] = dict(PASSED)
  assert c.start(100., "moving_left", moving)[0]


def test_moving_start_needs_the_car_already_in_band():
  c = kick_test.Controller(parked_done(), fingerprint="HYUNDAI_IONIQ_9")
  ok, error, _ = c.start(100., "moving_right", snap(100., v=10 * KPH, standstill=False, brake=False))
  assert not ok and "시속 30–50km로 주행 중" in error


def test_moving_trial_waits_for_the_band_then_runs_untouched():
  c = kick_test.Controller(parked_done(), fingerprint="HYUNDAI_IONIQ_9")
  ok, _, token = c.start(100., "moving_right", snap(100., v=40 * KPH, standstill=False, brake=False))
  assert ok and c.trial.state == "armed" and c.lamp() is None
  car = Car(c, place="moving")
  speed = {"v": lambda t: 28 * KPH if t < 110 else 40 * KPH}   # a dip below the band restarts the 2 s
  car.overrides = speed
  t, lamp = 100., None
  while t < 111.9:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
  assert lamp is None and c.trial.state == "armed"   # in band for < 2 s
  while c.trial is not None and t < 140:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
  result = c.results["moving_right"]
  assert result["passed"], [ch for ch in result["checks"] if not ch["ok"]]


def test_armed_trial_gives_up_after_30_s_out_of_band():
  c = kick_test.Controller(parked_done(), fingerprint="HYUNDAI_IONIQ_9")
  _, _, token = c.start(100., "moving_left", snap(100., v=40 * KPH))
  car = Car(c, place="moving")
  car.overrides = {"v": lambda t: 28 * KPH}            # inside the abort window, below the run band
  t, lamp, lit = 100., None, False
  while c.trial is not None and t < 200:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
    lit |= lamp is not None
  assert not lit and 130. <= t <= 130.1 and c.notice == kick_test._ABORT_TEXT["timeout"]


def test_armed_trial_never_lights_while_a_lane_change_is_active():
  c = kick_test.Controller(parked_done(), fingerprint="HYUNDAI_IONIQ_9")
  _, _, token = c.start(100., "moving_left", snap(100., v=40 * KPH))
  car = Car(c, place="moving")
  car.overrides = {"lc_state": lambda t: 1 if t > 100.5 else 0}
  t, lamp, lit = 100., None, False
  while c.trial is not None and t < 110:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
    lit |= lamp is not None
  # Armed (unlit) trials end without a result; it must be the lane change at 100.5 s that ended it.
  assert not lit and c.trial is None and "moving_left" not in c.results
  assert 100.5 < t <= 100.6 and c.notice == kick_test._ABORT_TEXT["conditions"]


def test_moving_trial_aborts_outside_the_speed_window():
  c = kick_test.Controller(parked_done(), fingerprint="HYUNDAI_IONIQ_9")
  _, _, token = c.start(100., "moving_left", snap(100., v=40 * KPH))
  car = Car(c, place="moving")
  car.overrides = {"v": lambda t: 40 * KPH if t < 106 else 65 * KPH}
  car.run(100., 30., token)
  assert c.results["moving_left"]["aborted"] == "speed"


def lever_run(c, token, *, lever_at=102., yield_delay=.1, resume=False):
  car = Car(c)
  t, lamp = 100., c.lamp()
  pressed_until = None if lever_at is None else lever_at + .4
  while c.trial is not None and t < 120:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    s = car.frame(t, lamp)
    if lever_at is not None and lever_at <= t < pressed_until:
      s["drv_dir"], s["lever"] = 2, True
      s["right"] = True   # the stock lamp follows the driver
    if lever_at is not None and t >= lever_at + yield_delay:
      s["kick"] = {**s["kick"], "request_id": c.trial.lamp_id if resume and t > lever_at + 1 else None, "time": t}
    lamp = c.step(t, s)
  return c.results["parked_lever"]


def test_lever_trial_passes_when_kick_yields_fast():
  c, token = start_parked("parked_lever")
  result = lever_run(c, token)
  assert result["passed"], [ch for ch in result["checks"] if not ch["ok"]]


def test_lever_trial_does_not_credit_the_drivers_lamp_as_kick_onset():
  # Kick accepted the request but never submitted a frame; the stock lamp lights from the lever.
  c, token = start_parked("parked_lever")
  t = 100.
  lamp_id = c.trial.lamp_id
  while c.trial is not None and t < 120:
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    pressed = 100.2 <= t < 100.6
    s = snap(t, left=pressed, drv_dir=1 if pressed else 0, lever=pressed)
    s["kick"] = {**s["kick"], "request_id": lamp_id if t < 100.3 else None, "request_started": 100.05, "first_sent": None}
    c.step(t, s)
  checks = {ch["key"]: ch["ok"] for ch in c.results["parked_lever"]["checks"]}
  assert checks["onset"] is False and not c.results["parked_lever"]["passed"]


def lever_trace(status):
  """A lever trial trace: lamp lit 100.4-101.0, lever pressed at 101.0; status(t) gives card's report."""
  samples = []
  for i in range(60):
    t = round(100 + i * DT, 3)
    s = snap(t, left=100.4 <= t < 101.0, drv_dir=1 if 101.0 <= t < 101.4 else 0)
    s["kick"] = status(t)
    samples.append({**s, "t": t})
  return samples


LEVER_ID = "kick-test:parked_lever:x"
OURS = {"request_id": LEVER_ID, "request_started": 100.05, "first_sent": 100.1}


def test_lever_yield_ignores_a_cached_status_from_before_acceptance():
  def status(t):
    if t < 100.1 or 101.0 <= t < 101.1:
      return {"time": 99.9, "request_id": None}          # idle status cached before the request, seen again after the press
    if t < 101.5:
      return {"time": t, **OURS}
    return {"time": t, "request_id": None}               # Kick really ended 0.5 s after the lever
  result = kick_test.evaluate("lever", "left", lever_trace(status), 100., 102., LEVER_ID, lever_at=101.)
  checks = {ch["key"]: ch for ch in result["checks"]}
  assert checks["yield"]["ok"] is False and checks["yield"]["value"] == pytest.approx(.5, abs=.06)


def test_kick_quitting_before_the_lever_is_not_a_yield():
  def status(t):
    if 100.1 <= t < 100.6:
      return {"time": t, **OURS}
    return {"time": t if t >= 100.6 else 99.9, "request_id": None}   # Kick ended at 100.6, lever only at 101.0
  result = kick_test.evaluate("lever", "left", lever_trace(status), 100., 102., LEVER_ID, lever_at=101.)
  checks = {ch["key"]: ch for ch in result["checks"]}
  assert checks["yield"]["ok"] is False and checks["yield"]["value"] == pytest.approx(-.4, abs=.06)


def test_kick_ending_exactly_one_period_before_the_lever_sample_is_a_zero_yield():
  def status(t):
    if 100.1 <= t < 102.3:
      return {"time": t, **OURS}
    return {"time": t if t >= 102.3 else 99.9, "request_id": None}   # end stamped at 102.3, lever sampled at 102.4
  result = kick_test.evaluate("lever", "left", lever_trace(status), 100., 103., LEVER_ID, lever_at=102.4)
  checks = {ch["key"]: ch for ch in result["checks"]}
  assert checks["yield"]["ok"] is True and checks["yield"]["value"] == 0.


def test_parked_stage_refuses_creeping_at_standstill():
  c = kick_test.Controller(fingerprint="HYUNDAI_IONIQ_9")
  ok, error, _ = c.start(100., "parked_left", snap(100., v=.2, standstill=True, brake=True))
  assert not ok and "정차" in error


def test_parked_lamp_is_released_when_the_car_creeps_at_standstill():
  c, token = start_parked()
  car = Car(c)
  car.overrides = {"v": lambda t: 0. if t < 102 else .2}            # standstill and brake still reported
  t = car.run(100., 25., token)
  assert t < 102.2 and c.results["parked_left"]["aborted"] == "moved"


def test_lost_panda_telemetry_fails_the_can_check():
  c, token = start_parked()
  car = Car(c)
  car.overrides = {"can_err": lambda t: [0, 0, 0] if t < 101 else None,      # pandaStates stop after 1 s
                   "panda_fresh": lambda t: t < 101}
  car.run(100., 25., token)
  result = c.results["parked_left"]
  assert [ch["key"] for ch in result["checks"] if not ch["ok"]] == ["can"]


@pytest.mark.parametrize("v", [.2, .05])
def test_parked_stage_refuses_a_car_that_is_not_at_standstill(v):
  c = kick_test.Controller(fingerprint="HYUNDAI_IONIQ_9")
  ok, error, _ = c.start(100., "parked_left", snap(100., v=v, standstill=False))
  assert not ok and "정차" in error


def test_parked_lamp_is_released_when_standstill_ends():
  c, token = start_parked()
  car = Car(c)
  car.overrides = {"standstill": lambda t: t < 102}                  # creeping at vEgo 0 with the brake held
  t = car.run(100., 25., token)
  assert t < 102.2 and c.results["parked_left"]["aborted"] == "moved"


def test_lever_restart_after_the_first_end_fails_no_resume():
  def status(t):
    if 100.1 <= t < 101.0 or t == 101.25:
      return {"time": t, **OURS}                         # ...and the same request once more 0.25 s after the end
    return {"time": t if t >= 101.0 else 99.9, "request_id": None}
  result = kick_test.evaluate("lever", "left", lever_trace(status), 100., 102., LEVER_ID, lever_at=101.)
  checks = {ch["key"]: ch["ok"] for ch in result["checks"]}
  assert checks["yield"] and checks["no_resume"] is False and not result["passed"]


def test_missing_carstate_after_release_is_not_a_dark_lamp():
  c, token = start_parked()
  car = Car(c)
  car.overrides = {"left": lambda t: None if t > 117.05 else (car.lamp_since is not None and t - car.lamp_since >= .3),
                   "right": lambda t: None if t > 117.05 else False}
  car.run(100., 25., token)
  checks = {ch["key"]: ch["ok"] for ch in c.results["parked_left"]["checks"]}
  assert checks["held"] and checks["off"] is False


def test_non_ascii_token_is_ignored_not_an_error():
  c, token = start_parked()
  c.heartbeat(100.1, "토큰")
  c.heartbeat(100.1, "\ud800")      # a lone surrogate from JSON "\\ud800" must not raise
  c.heartbeat(100.1, token)
  assert c.trial.beat == 100.1


def test_cancel_during_settling_records_nothing():
  c, token = start_parked()
  car = Car(c)
  t, lamp = 100., c.lamp()
  while c.trial is None or c.trial.state != "settling":
    t = round(t + DT, 3)
    c.heartbeat(t, token)
    lamp = c.step(t, car.frame(t, lamp))
  c.cancel()
  for _ in range(60):
    t = round(t + DT, 3)
    c.step(t, car.frame(t, None))
  assert c.trial is None and "parked_left" not in c.results


@pytest.mark.parametrize("kwargs, failed", [
  ({"yield_delay": .5}, {"yield"}),
  ({"lever_at": None}, {"lever", "yield", "no_resume"}),
])
def test_lever_trial_fails_slow_or_missing_yield(kwargs, failed):
  c, token = start_parked("parked_lever")
  result = lever_run(c, token, **kwargs)
  assert not result["passed"]
  assert {ch["key"] for ch in result["checks"] if not ch["ok"]} == failed


def test_verification_needs_every_stage_on_this_car():
  c = kick_test.Controller(fingerprint="HYUNDAI_IONIQ_9")
  passed = {"passed": True, "checks": [], "fingerprint": "HYUNDAI_IONIQ_9"}
  c.results = {stage: dict(passed) for stage in kick_test.STAGES if not stage.startswith("moving")}
  assert c.verification() == {"complete": False, "missing": ["moving_left", "moving_right"]}
  c.results.update({stage: dict(passed) for stage in kick_test.STAGES})
  assert c.verification()["complete"]
  c.results["moving_left"]["fingerprint"] = "KIA_EV9"
  assert c.verification()["missing"] == ["moving_left"]
  c.fingerprint = ""
  assert not c.verification()["complete"]


def test_store_round_trip_keeps_only_known_stages(tmp_path):
  store = kick_test.Store(str(tmp_path / "state" / "kick.json"))
  assert store.load() == {}
  store.save({"parked_left": {"passed": True}, "bogus": {"passed": True}})
  assert store.load() == {"parked_left": {"passed": True}}


def test_snapshot_treats_stale_inputs_as_unknown():
  cs = NS(canValid=True, vEgo=1., gearShifter="drive", standstill=False, brakePressed=True, leftBlinker=True,
          rightBlinker=False, turnSignalDriverDirection=0, turnSignalDriverValid=True, leftBlinkerStalkCount=3,
          rightBlinkerStalkCount=4, blinkerLever=False)
  state = NS(totalErrorCnt=7, busOff=False)
  panda = NS(canState0=state, canState1=state, canState2=state)
  model = NS(meta=NS(laneChangeState=NS(raw=0)))
  services = {"carState": cs, "modelV2": model, "pandaStates": [panda]}
  class SM(NS):
    def __getitem__(self, key):
      return services[key]
  sm = SM(valid=dict.fromkeys(services, True), alive=dict.fromkeys(services, True),
          recv_time={"carState": 9.9, "modelV2": 9.0, "pandaStates": 9.9})
  s = kick_test.snapshot(sm, 10., kick_status={"time": 9.0}, onroad=True, kick_param=True, configured=True)
  assert s["left"] is True and s["stalk"] == [3, 4] and s["can_err"] == [7, 7, 7]
  assert "lc_state" not in s and "kick" not in s     # model and card status are stale


class FakeParams:
  def __init__(self, **values):
    self.values = {"OvertakeKickVerified": False, **values}

  def get_bool(self, key):
    return bool(self.values.get(key, False))

  def put_bool(self, key, value):
    self.values[key] = bool(value)

  def get(self, key):
    return self.values.get(key)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
  monkeypatch.setattr(param_changes, "CARROT_PARAM_CHANGES_PATH", str(tmp_path / "param-changes.jsonl"))
  writes = []
  fake = FakeParams()
  rt = feature.Runtime(clock=lambda: 100., store=kick_test.Store(str(tmp_path / "kick.json")),
                       read=lambda path, default=None: default, write=lambda path, value: writes.append(value),
                       remove=lambda path: writes.append(None), params=fake)
  rt.ensure_running = lambda: None
  monkeypatch.setattr(feature, "read_vehicle", lambda params=None: {"onroad": True, "kick_param": True,
                                                                     "configured": True, "fingerprint": "HYUNDAI_IONIQ_9"})
  return rt, fake, writes


def client_for(rt):
  app = web.Application()
  feature.register(app, rt)
  params_feature.register(app)
  return TestClient(TestServer(app))


def run(coro):
  return asyncio.run(coro)


def test_http_refuses_cross_site_and_non_json(runtime):
  rt, _, _ = runtime

  async def go():
    async with client_for(rt) as client:
      r = await client.post("/api/kick_test/start", json={"stage": "parked_left"}, headers={"Origin": "http://evil.example"})
      assert r.status == 403
      r = await client.post("/api/kick_test/start", data="stage=parked_left",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
      assert r.status == 415
      r = await client.post("/api/kick_test/heartbeat", json=[1])
      assert r.status == 400
  run(go())


def test_http_start_needs_preflight_and_verify_needs_all_stages(runtime):
  rt, fake, _ = runtime

  async def go():
    async with client_for(rt) as client:
      async def nonce():
        return (await (await client.post("/api/kick_test/heartbeat", json={})).json())["nonce"]
      r = await client.post("/api/kick_test/start", json={"stage": "parked_left", "nonce": await nonce()})
      assert r.status == 409          # no device snapshot yet: nothing is known, nothing starts
      rt.snap, rt.snap_at = snap(100.), 99.5          # older than 0.3 s: not trusted
      r = await client.post("/api/kick_test/start", json={"stage": "parked_left", "nonce": await nonce()})
      assert r.status == 409
      rt.snap_at = 99.9
      r = await client.post("/api/kick_test/start", json={"stage": "parked_left"})
      assert r.status == 409          # no nonce from an open page
      used = await nonce()
      r = await client.post("/api/kick_test/start", json={"stage": "parked_left", "nonce": used})
      body = await r.json()
      assert r.status == 200 and body["token"] and body["trial"]["stage"] == "parked_left"
      await client.post("/api/kick_test/stop", json={})
      r = await client.post("/api/kick_test/start", json={"stage": "parked_left", "nonce": used})
      assert r.status == 409          # single use
      r = await client.post("/api/kick_test/stop", json={})
      assert (await r.json())["trial"] is None
      confirm = {"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)}
      r = await client.post("/api/kick_test/verify", json=confirm)
      assert r.status == 409 and fake.values["OvertakeKickVerified"] is False
      passed = {"passed": True, "checks": [], "fingerprint": "HYUNDAI_IONIQ_9"}
      rt.controller.results = {stage: dict(passed) for stage in kick_test.STAGES}
      r = await client.post("/api/kick_test/verify", json=confirm)
      assert r.status == 409          # memory says complete, but the stored record does not
      rt.store.save(rt.controller.results)
      r = await client.post("/api/kick_test/verify", json={"confirmations": {**confirm["confirmations"], "noDtc": False}})
      assert r.status == 400 and fake.values["OvertakeKickVerified"] is False
      r = await client.post("/api/kick_test/verify", json=confirm)
      assert r.status == 200 and (await r.json())["verified"] is True
      assert fake.values["OvertakeKickVerified"] is True and rt.store.verified_fingerprint() == "HYUNDAI_IONIQ_9"
      r = await client.post("/api/kick_test/reset", json={})
      assert r.status == 200 and fake.values["OvertakeKickVerified"] is False
      assert rt.controller.results == {} and rt.store.load() == {} and rt.store.verified_fingerprint() == ""
  run(go())


def test_verify_refuses_results_from_another_car(runtime, monkeypatch):
  rt, fake, _ = runtime
  passed = {"passed": True, "checks": [], "fingerprint": "HYUNDAI_IONIQ_9"}
  rt.controller.results = {stage: dict(passed) for stage in kick_test.STAGES}
  monkeypatch.setattr(feature, "read_vehicle", lambda params=None: {"onroad": True, "kick_param": True,
                                                                     "configured": True, "fingerprint": "KIA_EV9"})

  async def go():
    async with client_for(rt) as client:
      r = await client.post("/api/kick_test/verify", json={"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)})
      assert r.status == 409
  run(go())
  assert fake.values["OvertakeKickVerified"] is False


def test_verification_is_bound_to_the_car_it_was_granted_for(runtime, monkeypatch):
  rt, fake, _ = runtime
  rt.store.save({}, verified="HYUNDAI_IONIQ_9")
  fake.values["OvertakeKickVerified"] = True
  assert rt.state()["verified"] is True
  other = {"onroad": True, "kick_param": True, "configured": True, "fingerprint": "KIA_EV9"}
  monkeypatch.setattr(feature, "read_vehicle", lambda params=None: other)
  assert rt.vehicle["fingerprint"] == "HYUNDAI_IONIQ_9"  # the 1 s vehicle cache still holds the old car
  assert rt.state()["verified"] is False                 # never shown as unlocked for another car
  rt.guard()
  assert fake.values["OvertakeKickVerified"] is False    # and the flag itself is withdrawn
  fake.values["OvertakeKickVerified"] = True
  monkeypatch.setattr(feature, "read_vehicle", lambda params=None: {**other, "fingerprint": ""})
  rt.guard()
  assert fake.values["OvertakeKickVerified"] is True     # unknown identity: no rewrite on a guess


def test_a_result_save_never_clobbers_a_grant_written_meanwhile(tmp_path):
  store = kick_test.Store(str(tmp_path / "kick.json"))
  store.save({"parked_left": PASSED})
  read_grant, go_on = threading.Event(), threading.Event()
  real = store.verified_fingerprint

  def slow_read():
    value = real()
    if threading.current_thread().name == "sampler":
      read_grant.set()
      go_on.wait(2)                                        # the sampler pauses right after reading "no grant"
    return value
  store.verified_fingerprint = slow_read
  sampler = threading.Thread(target=store.save, args=({"parked_left": PASSED},), name="sampler")
  sampler.start()
  assert read_grant.wait(2)
  grant = threading.Thread(target=store.save, args=({"parked_left": PASSED}, "HYUNDAI_IONIQ_9"))
  grant.start()
  grant.join(.2)
  go_on.set()
  sampler.join(2)
  grant.join(2)
  assert store.verified_fingerprint() == "HYUNDAI_IONIQ_9"


def test_reset_wins_over_a_sampler_save_copied_before_it(runtime):
  rt, _, _ = runtime
  rt.controller.results = {"parked_left": dict(PASSED)}
  rt.controller.changed = True
  reached, go_on = threading.Event(), threading.Event()
  real = rt._persist

  def paused(*args, **kwargs):
    if threading.current_thread().name == "sampler":
      reached.set()
      go_on.wait(2)                                      # the sampler has copied the results, not written yet
    return real(*args, **kwargs)
  rt._persist = paused
  original = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    sampler = threading.Thread(target=rt.tick, args=(NS(update=lambda timeout: None),), name="sampler")
    sampler.start()
    assert reached.wait(2)

    async def go():
      async with client_for(rt) as client:
        return (await client.post("/api/kick_test/reset", json={})).status
    assert run(go()) == 200
    go_on.set()
    sampler.join(2)
  finally:
    kick_test.snapshot = original
  assert rt.store.load() == {} and rt.controller.results == {}


def test_failed_save_never_raises_the_flag(runtime):
  rt, fake, _ = runtime
  rt.controller.fingerprint = "HYUNDAI_IONIQ_9"
  rt.controller.results = {stage: dict(PASSED) for stage in kick_test.STAGES}
  rt.store.save({stage: dict(PASSED) for stage in kick_test.STAGES})   # complete: only the save can stop it

  def broken(results, verified=None):
    raise OSError("disk full")
  rt.store.save = broken

  async def go():
    async with client_for(rt) as client:
      r = await client.post("/api/kick_test/verify", json={"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)})
      return r.status
  assert run(go()) == 500
  assert fake.values["OvertakeKickVerified"] is False


def test_failed_save_still_withdraws_the_flag(runtime):
  rt, fake, _ = runtime
  fake.values["OvertakeKickVerified"] = True
  rt.store.save({}, verified="HYUNDAI_IONIQ_9")   # granted for this car, so guard() is not what clears it
  real = rt.store.save

  def broken(results, verified=None):
    raise OSError("disk full")
  rt.store.save = broken
  original = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    sm = NS(update=lambda timeout: None)
    rt.controller.revoke = True
    rt.tick(sm)
    assert fake.values["OvertakeKickVerified"] is False and rt.controller.revoke is True   # store write retried
    rt.store.save = real
    rt.tick(sm)
    assert rt.controller.revoke is False and rt.store.verified_fingerprint() == ""
  finally:
    kick_test.snapshot = original

  fake.values["OvertakeKickVerified"] = True
  rt.store.save = broken

  async def go():
    async with client_for(rt) as client:
      return (await client.post("/api/kick_test/reset", json={})).status
  assert run(go()) == 500 and fake.values["OvertakeKickVerified"] is False


def test_failed_result_save_retries_on_the_next_tick(runtime):
  rt, _, _ = runtime
  calls = []
  real = rt.store.save

  def flaky(results, verified=None):
    calls.append(dict(results))
    if len(calls) == 1:
      raise OSError("busy")
    real(results, verified)
  rt.store.save = flaky
  rt.controller.results = {"parked_left": dict(PASSED)}
  rt.controller.changed = True
  original = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    sm = NS(update=lambda timeout: None)
    rt.tick(sm)
    assert rt.controller.changed is True
    rt.tick(sm)
  finally:
    kick_test.snapshot = original
  assert rt.controller.changed is False and rt.store.load() == {"parked_left": PASSED}



def test_a_result_newer_than_the_save_stays_dirty(runtime):
  """The sampler copied a pass; a parked retest of that stage starts and is stopped before the save returns. The
  abort must still be saved: clearing the dirty flag would let a restart reload the old pass."""
  rt, _, _ = runtime
  rt.controller.fingerprint = "HYUNDAI_IONIQ_9"
  rt.controller.results = {"parked_left": dict(PASSED)}
  rt.controller.changed = True
  real = rt.store.save
  saved = []

  def save(results, verified=None):
    saved.append(dict(results))
    if len(saved) == 1:   # the user's retest lands while the old snapshot is being written
      with rt.lock:
        ok, _, _ = rt.controller.start(100., "parked_left", snap(100.))
        assert ok
        rt.controller.stop(100., "user")
    real(results, verified)
  rt.store.save = save
  original = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    sm = NS(update=lambda timeout: None)
    rt.tick(sm)
    assert saved[0]["parked_left"]["passed"] is True
    assert rt.controller.changed is True       # the abort is newer than what was written
    rt.tick(sm)
  finally:
    kick_test.snapshot = original
  assert rt.controller.changed is False
  assert rt.store.load()["parked_left"]["passed"] is False


def test_a_result_newer_than_a_revocation_save_stays_dirty(runtime):
  """A real failure is being saved (revocation: flag down, store without the grant). A parked retest of a passed stage
  starts and is stopped before that save returns: its abort is newer than the snapshot on disk and must stay dirty."""
  rt, fake, _ = runtime
  fake.values["OvertakeKickVerified"] = True
  rt.controller.fingerprint = "HYUNDAI_IONIQ_9"
  rt.controller.results = {"parked_left": dict(PASSED), "parked_right": {**PASSED, "passed": False}}
  rt.controller.changed = rt.controller.revoke = True
  real = rt.store.save
  saved = []

  def save(results, verified=None):
    saved.append((dict(results), verified))
    if len(saved) == 1:
      with rt.lock:
        ok, _, _ = rt.controller.start(100., "parked_left", snap(100.))
        assert ok
        rt.controller.stop(100., "user")
    real(results, verified)
  rt.store.save = save
  original = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    sm = NS(update=lambda timeout: None)
    rt.tick(sm)
    assert saved[0][1] == "" and saved[0][0]["parked_left"]["passed"] is True   # the revocation save, old snapshot
    assert fake.values["OvertakeKickVerified"] is False
    assert rt.controller.changed is True       # the abort is newer than what was written
    rt.tick(sm)
  finally:
    kick_test.snapshot = original
  assert rt.controller.changed is False and rt.controller.revoke is False
  assert rt.store.load()["parked_left"]["passed"] is False and rt.store.verified_fingerprint() == ""


def test_guard_never_clears_a_first_verification_in_flight(runtime):
  """/verify raises the flag, then writes the car-bound grant. The sampler's guard runs between the two for the
  same car: it must not see 'flag without grant' and clear it, or the request answers 200 with the toggle locked."""
  rt, fake, _ = runtime
  rt.controller.fingerprint = "HYUNDAI_IONIQ_9"
  rt.controller.results = {stage: dict(PASSED) for stage in kick_test.STAGES}
  rt.store.save({stage: dict(PASSED) for stage in kick_test.STAGES})
  real = rt.store.save
  guards = []

  def save(results, verified=None):
    if verified == "HYUNDAI_IONIQ_9":           # the grant write of /verify: the flag is already up
      assert fake.values["OvertakeKickVerified"] is True
      guard = threading.Thread(target=rt.guard, name="sampler-guard")
      guard.start()
      guard.join(.3)                             # give a racing guard every chance to run now
      guards.append(guard)
    real(results, verified)
  rt.store.save = save

  async def go():
    async with client_for(rt) as client:
      r = await client.post("/api/kick_test/verify", json={"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)})
      return r.status, await r.json()
  status, body = run(go())
  guards[0].join(2)
  assert not guards[0].is_alive()
  assert status == 200 and body["verified"] is True
  assert fake.values["OvertakeKickVerified"] is True and rt.store.verified_fingerprint() == "HYUNDAI_IONIQ_9"
  rt.guard()   # a later guard for the same car keeps it
  assert fake.values["OvertakeKickVerified"] is True


def test_a_guard_queued_across_a_car_swap_checks_the_car_now(runtime, monkeypatch):
  """The old car's grant is on disk and the car was swapped. /verify for the new car holds verify_lock (flag still
  false) while the sampler's guard, started while the old car was current, waits for it. After the verification the
  guard must compare the new grant with the car now, not with the car it saw before it waited."""
  rt, fake, _ = runtime
  car = {"onroad": True, "kick_param": True, "configured": True, "fingerprint": "KIA_EV9"}
  monkeypatch.setattr(feature, "read_vehicle", lambda params=None: dict(car))
  car["fingerprint"] = "HYUNDAI_IONIQ_9"      # the swap
  rt.controller.fingerprint = "HYUNDAI_IONIQ_9"
  rt.controller.results = {stage: {**PASSED, "fingerprint": "HYUNDAI_IONIQ_9"} for stage in kick_test.STAGES}
  rt.store.save(rt.controller.results, verified="KIA_EV9")
  real = feature._write_verified
  guards = []

  def write(params, value):
    if value is True and not guards:          # inside verify_lock, before the flag is raised
      assert rt.verify_lock.locked() and fake.values["OvertakeKickVerified"] is False
      rt.vehicle, rt.vehicle_at = {**car, "fingerprint": "KIA_EV9"}, rt.clock()   # the sampler's view: the old car
      guard = threading.Thread(target=rt.guard, name="sampler-guard")
      guard.start()
      guard.join(.3)                            # queued on the lock
      assert guard.is_alive()
      guards.append(guard)
    return real(params, value)
  monkeypatch.setattr(feature, "_write_verified", write)

  async def go():
    async with client_for(rt) as client:
      r = await client.post("/api/kick_test/verify", json={"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)})
      return r.status, await r.json()
  status, body = run(go())
  guards[0].join(2)
  assert status == 200 and body["verified"] is True
  assert fake.values["OvertakeKickVerified"] is True and rt.store.verified_fingerprint() == "HYUNDAI_IONIQ_9"

def test_reset_during_settling_leaves_no_result(runtime):
  rt, _, _ = runtime
  ok, _, token = rt.controller.start(100., "parked_left", snap(100.))
  rt.controller.trial.state, rt.controller.trial.released_at = "settling", 116.

  async def go():
    async with client_for(rt) as client:
      return (await client.post("/api/kick_test/reset", json={})).status
  assert run(go()) == 200
  assert rt.controller.step(130., snap(130.)) is None
  assert rt.controller.trial is None and rt.controller.results == {}
  assert rt.controller.changed is False and rt.store.load() == {}   # nothing left for the sampler to save


def test_tick_renews_the_request_file_and_removes_it_when_unwatched(runtime):
  rt, _, writes = runtime
  clock = [100.]
  rt.clock = lambda: clock[0]
  sm = NS(update=lambda timeout: None)
  feature_snapshot = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    rt.controller.heartbeat(100.)
    rt.tick(sm)
    assert writes[-1] == {"renewed": 100., "lamp": None}
    ok, _, token = rt.controller.start(100., "parked_left", snap(100.))
    assert ok
    clock[0] = 100.05
    rt.controller.heartbeat(100.05, token)
    rt.tick(sm)
    assert writes[-1]["lamp"]["direction"] == "left" and writes[-1]["renewed"] == 100.05
    rt.controller.stop(100.1)
    clock[0] = 110.
    rt.tick(sm)
    assert writes[-1] is None
  finally:
    kick_test.snapshot = feature_snapshot


def test_generic_param_write_refuses_the_verification_flag(runtime):
  rt, _, _ = runtime

  async def go():
    async with client_for(rt) as client:
      r = await client.post("/api/param_set", json={"name": "OvertakeKickVerified", "value": 1})
      return r.status
  assert run(go()) == 403


def test_profile_qr_and_backup_restore_refuse_the_verification_flag():
  # Profiles, QR import and backup restore all apply through restore_param_values_validated.
  outcome = params_service.restore_param_values_validated({"OvertakeKickVerified": 1}, source="profile")
  assert [(e["key"], e["status"]) for e in outcome["preview"]["entries"]] == [("OvertakeKickVerified", "invalid")]
  assert outcome["result"]["ok_cnt"] == 0


def test_real_failure_after_verification_clears_the_flag(runtime):
  rt, fake, _ = runtime
  fake.values["OvertakeKickVerified"] = True
  rt.store.save({}, verified="HYUNDAI_IONIQ_9")
  sm = NS(update=lambda timeout: None)
  original = kick_test.snapshot
  try:
    kick_test.snapshot = lambda sm, now, **kw: snap(now)
    rt.controller.revoke = True
    rt.tick(sm)
  finally:
    kick_test.snapshot = original
  assert fake.values["OvertakeKickVerified"] is False and rt.store.verified_fingerprint() == ""


def test_service_write_restore_and_backup_paths_refuse_the_verification_flag():
  with pytest.raises(ValueError):
    params_service.set_param_value("OvertakeKickVerified", 1)
  assert "OvertakeKickVerified" in params_service.BACKUP_INTERNAL_PARAMS
  assert "OvertakeKickVerified" not in params_service.filter_param_backup_values({"OvertakeKickVerified": 1, "SteerRatio": 1})
