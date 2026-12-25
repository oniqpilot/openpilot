"""Read-only diagnostics from device cereal services, separate from the vendored v1 scene.

oniq (stock v1.0 core): the wire is selfdrive/hioniq/ws.py (no aiohttp on the car), the bus is stock.StockBus. The
planner signal and intent read carrot planner fields stock does not have (longitudinalPlan.trafficState / xState,
carrotMan): on stock they are absent, so signal() and intent() return None and the v2 frame carries neither. Camera
calibration maps to stock extrinsicsCalibration.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from openpilot.common.swaglog import cloudlog
from openpilot.oniq.compat.view import AbsentField
from openpilot.oniq.navi.bump_display import BUMP_MAX_AGE_NS, BumpDisplay, navi_bump
from openpilot.oniq.navi.road_display import ROAD_MAX_AGE_NS, CameraDisplay, camera_ahead, factory_limit
from openpilot.oniq.navi.turn_display import TURN_MAX_AGE_NS, preview_turn
from openpilot.oniq.voice_indicator import VoiceIndicator
from openpilot.selfdrive.hioniq.hioniq_bridge.frame import SceneFrame
from openpilot.selfdrive.hioniq.hioniq_bridge.live import LIMITS_NS, LiveSource
from openpilot.selfdrive.hioniq.hioniq_bridge.nav import Nav
from openpilot.selfdrive.hioniq.road import RoadHub
from openpilot.selfdrive.hioniq.stock import StockBus
from openpilot.selfdrive.hioniq.ws import Broadcaster, Reject, Request, Upgrade, WebSocket

SIGNAL_TTL_MS = 1000
CALIBRATION_TTL_MS = 3000
INTENT_TTL_MS = 1000
# bookmark.v1: bookmark.CAPABILITY
CAPABILITIES = "plannerSignal.v1, cameraCalibration.v1, intent.v1, bookmark.v1, roadVideoSetting.v1, speedLimitSetting.v1, personalitySetting.v1"
# The plain link: the scene only. secureLink.v1 tells an app that can that a scan of the QR brings the rest.
PLAIN_CAPABILITIES = "plannerSignal.v1, cameraCalibration.v1, intent.v1"
SERVICES = ("longitudinalPlan", "carControl", "liveCalibration", "carrotMan", "oniqNavi")

# carrot XState values (selfdrive/carrot/carrot_functions.py). Copied, not imported: the planner module pulls in the
# whole control stack, and this process only reads.
X_LEAD, X_E2E_STOP, X_E2E_STOPPED, X_E2E_STOP_PREPARE = 0, 3, 5, 6
STOP_GAP_KEY = "StopDistanceCarrot"  # cm; the planner's stopping gap behind its stop point
STOP_ADJUST_KEY = "TrafficStopDistanceAdjust"  # cm, signed; the signal-stop obstacle offset
STOP_GAP_DEFAULT_M = 5.5
STOP_GAP_RANGE_M = (2.0, 12.0)
STOP_ADJUST_RANGE_M = (-6.0, 6.0)
STOP_PARAMS_REFRESH_NS = 5_000_000_000
# SignalAssistMode (selfdrive/carrot/signal_mode.py): 0 means no colour detector runs, so the wire says "off" instead of
# "unknown" (detector on, nothing seen). 3 runs the detector for display only. Read from its Params file like the stop
# settings; a missing or unknown value is 0, as signal_mode.read_mode treats it, and the detector is then off too.
SIGNAL_MODE_KEY = "SignalAssistMode"
SIGNAL_MODES = (0, 1, 2, 3)
SIGNAL_MODE_REFRESH_NS = 1_000_000_000
# The detector's display endpoint (selfdrive/carrot/signal_display.py). Read only when the planner has no colour: in
# mode 3 it never has one, and in modes 1/2 only while longitudinal control is active. A packet counts while it is as
# fresh as the planner's own observation (signal_start_guard.SignalStartGuard.MAX_AGE); the display's longer UI hold
# is never sent as a current colour.
DISPLAY_PATH = Path("/dev/shm/carrot_signal_display.json")
DISPLAY_MAX_AGE_NS = 650_000_000
# A radar lead at or below this speed is one the car is queueing behind, not following.
LEAD_STOPPED_MS = 1.5
LEAD_SERVICE = "radarState"  # already a scene subscription: sampled here, never a new socket
CAR_SERVICE = "carState"  # likewise; its softHoldActive is the driver's hold, which the planner also shows as e2eStopped
SAMPLED = (LEAD_SERVICE, CAR_SERVICE)

# carrotMan.desiredSource (selfdrive/carrot/deceleration_source.py) grouped by what the driver is told.
SLOWDOWN_REASONS = {
  "vturn": "curve", "curve": "curve", "hda_curve": "curve", "hda_ramp": "curve", "ramp": "curve", "route": "curve",
  "section": "section", "hda_section": "section",
  "cam": "camera", "hda": "camera", "police": "camera", "waze": "camera",
  "bump": "bump", "hda_bump": "bump",
  "school": "school",
  "atc": "turn", "atc2": "turn", "turn": "turn",
  "road": "road",
}
NO_LIMIT_KMH = 250


def age_ms(now_ns: int, stamp_ns: int) -> int | None:
  return (now_ns - stamp_ns + 999_999) // 1_000_000 if 0 < stamp_ns <= now_ns else None


@dataclass(frozen=True)
class PlannerSignal:
  stamp_ns: int
  observation: str
  stop_requested: bool
  control: tuple[int, bool] | None
  seen_ns: int | None = None  # capture time of a colour taken from the detector's display endpoint

  def to_wire(self, now_ns: int) -> dict[str, Any] | None:
    age = age_ms(now_ns, self.stamp_ns)
    if age is None or age >= SIGNAL_TTL_MS:
      return None
    observation = self.observation
    if self.seen_ns is not None:
      # A detector colour is as old as its camera frame, and is no current colour past the freshness limit.
      if 0 <= now_ns - self.seen_ns <= DISPLAY_MAX_AGE_NS:
        age = max(age, age_ms(now_ns, self.seen_ns) or 0)
      else:
        observation = "unknown"
    body = {"schemaVersion": 1, "ageMs": age, "observation": observation, "stopRequest": "none"}
    if self.stop_requested:
      control_age = age_ms(now_ns, self.control[0]) if self.control is not None else None
      body["stopRequest"] = "unknown"
      if control_age is not None and control_age < SIGNAL_TTL_MS:
        body["stopRequest"] = "controlled" if self.control[1] else "uncontrolled"
        body["controlAgeMs"] = max(age, control_age)
    return body


@dataclass(frozen=True)
class CameraCalibration:
  stamp_ns: int
  status: str
  percent: int | None

  def to_wire(self, now_ns: int) -> dict[str, Any] | None:
    age = age_ms(now_ns, self.stamp_ns)
    if age is None or age >= CALIBRATION_TTL_MS:
      return None
    return {"schemaVersion": 1, "ageMs": age, "status": self.status, "percent": self.percent}


@dataclass(frozen=True)
class Slowdown:
  stamp_ns: int
  reason: str
  target_kmh: int


@dataclass(frozen=True)
class Intent:
  """What the planner is about to do, for display only: a stop and its cause, or a speed cap and its cause."""
  stamp_ns: int
  stop: str
  stop_reason: str
  control: tuple[int, bool] | None
  stop_gap_m: float
  stop_adjust_m: float | None = None
  slowdown: Slowdown | None = None

  def to_wire(self, now_ns: int) -> dict[str, Any] | None:
    age = age_ms(now_ns, self.stamp_ns)
    if age is None or age >= INTENT_TTL_MS:
      return None
    control_age = age_ms(now_ns, self.control[0]) if self.control is not None else None
    control = "unknown"
    if control_age is not None and control_age < INTENT_TTL_MS:
      control = "controlled" if self.control[1] else "uncontrolled"
    body: dict[str, Any] = {"schemaVersion": 1, "ageMs": age, "stop": self.stop, "stopReason": self.stop_reason,
                            "control": control, "stopGapM": round(self.stop_gap_m, 2)}
    if self.stop_adjust_m is not None:
      body["stopAdjustM"] = round(self.stop_adjust_m, 2)
    if self.slowdown is not None:
      slow_age = age_ms(now_ns, self.slowdown.stamp_ns)
      if slow_age is not None and slow_age < INTENT_TTL_MS:
        body["slowdown"] = {"reason": self.slowdown.reason, "targetKmh": self.slowdown.target_kmh, "ageMs": slow_age}
    return body


def slowdown_reason(source: str) -> str | None:
  base = source.strip().lower()
  for suffix in (":v", ":n", ":c"):
    base = base.removesuffix(suffix)
  return SLOWDOWN_REASONS.get(base)


def read_param_m(params_dir: Path, key: str, bounds: tuple[float, float]) -> float | None:
  """A centimetre setting in metres, read-only from its Params file; None when missing or out of [bounds]."""
  try:
    value = float((params_dir / key).read_text().strip()) / 100.0
  except (OSError, ValueError):
    return None
  return value if bounds[0] <= value <= bounds[1] else None


class DiagnosticBus(StockBus):
  """The scene's stock bus plus the diagnostic services stock has (conflated); carrotMan has no stock service."""

  def __init__(self, addr: str):
    super().__init__(addr, extra=SERVICES)


def read_signal_mode(params_dir: Path) -> int:
  try:
    value = int((params_dir / SIGNAL_MODE_KEY).read_text().strip())
  except (OSError, ValueError):
    return 0
  return value if value in SIGNAL_MODES else 0


class DisplayColour:
  """Forward signal colour on the detector's display endpoint and its capture time: (0 none, 1 red, 2 green,
  3 mixed; ns or None)."""

  def __init__(self, path: Path = DISPLAY_PATH):
    self.path = path
    self._raw: bytes | None = None
    self._record: Any = None

  def read(self, now_ns: int) -> tuple[int, int | None]:
    from openpilot.selfdrive.carrot.signal_display import MAX_BYTES, SIZE, visible_tracks
    from openpilot.selfdrive.carrot.signal_start_guard import SignalStartGuard
    try:
      with self.path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
      if len(raw) > MAX_BYTES:
        return 0, None
      if raw != self._raw:
        self._raw, self._record = raw, json.loads(raw)
      record = self._record
      seen_ns = round(record["timestamp"] * 1e9)
      if not 0 <= now_ns - seen_ns <= DISPLAY_MAX_AGE_NS:
        return 0, None
      now_s = now_ns / 1e9
      # Same front-of-car region the planner's observation colour uses; colours from this packet only.
      tracks = visible_tracks(record, now_s, (record["frame_id"], now_s, *SIZE, False), hold=True)
      colours = {t["state"] for t in tracks if SignalStartGuard.front(t["box"])}
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
      self._raw = self._record = None
      return 0, None
    colour = int("red" in colours) + 2 * int("green" in colours)
    return colour, seen_ns if colour else None


class Diagnostics:
  def __init__(self, bus, params_dir: Path | None = None, display_path: Path = DISPLAY_PATH):
    self.bus = bus
    self.samples: dict[str, Any] = {}
    self.params_dir = params_dir
    self._stop_params: tuple[float, float | None] = (STOP_GAP_DEFAULT_M, None)
    self._stop_params_read_at: int | None = None
    self._signal_mode = 0
    self._signal_mode_read_at: int | None = None
    self.display = DisplayColour(display_path)
    # The newest message of every service this process drained (for `can`, the newest batch), for the frame log
    # (frame_log.py): which inputs each frame was built from. References only; nothing is copied or parsed here.
    self.latest: dict[str, Any] = {}

  def receive(self) -> list[Any]:
    scene_events = []
    events = self.bus.receive()
    now_ns = time.monotonic_ns()
    latest = self.latest
    for event in events:
      service = event.which()
      held = latest.get(service)
      if held is None or held.logMonoTime <= event.logMonoTime:
        latest[service] = event
      if service in SAMPLED and 0 < event.logMonoTime <= now_ns:
        self.samples[service] = event
      if service not in SERVICES:
        scene_events.append(event)
        continue
      if not 0 < event.logMonoTime <= now_ns:
        continue
      previous = self.samples.get(service)
      if previous is None or previous.logMonoTime <= event.logMonoTime:
        self.samples[service] = event
    return scene_events

  def signal(self, tick_ns: int) -> PlannerSignal | None:
    try:
      return self._signal(tick_ns)
    except AbsentField:  # stock planner: no carrot signal fields
      return None

  def _signal(self, tick_ns: int) -> PlannerSignal | None:
    event = self.samples.get("longitudinalPlan")
    if event is None or not event.valid or age_ms(tick_ns, event.logMonoTime) is None:
      return None
    plan = event.longitudinalPlan
    mode = self.signal_mode(tick_ns)
    if mode == 0:
      # No detector: nothing was looked at. The stop flag is the planner's model stop, not a seen red.
      return PlannerSignal(event.logMonoTime, "off", plan.trafficState == 1, self._control(tick_ns))
    if plan.signalDetectionSuspended:
      return PlannerSignal(event.logMonoTime, "paused", False, None)
    # The published observation is group-level evidence. The stop flag is the planner's
    # red stop intent, which can outlive a confirmed observation.
    colour, seen_ns = plan.signalObservationColor, None
    if colour not in (1, 2, 3) and mode is not None:
      colour, seen_ns = self.display.read(tick_ns)
    color = {1: "red", 2: "green", 3: "mixed"}.get(colour, "unknown")
    return PlannerSignal(event.logMonoTime, color, plan.trafficState == 1, self._control(tick_ns), seen_ns)

  def signal_mode(self, tick_ns: int) -> int | None:
    """SignalAssistMode from its Params file, re-read at most every second; None without a Params dir (tests)."""
    if self.params_dir is None:
      return None
    read_at = self._signal_mode_read_at
    if read_at is None or tick_ns - read_at >= SIGNAL_MODE_REFRESH_NS:
      self._signal_mode = read_signal_mode(self.params_dir)
      self._signal_mode_read_at = tick_ns
    return self._signal_mode

  def _control(self, tick_ns: int) -> tuple[int, bool] | None:
    control = self.samples.get("carControl")
    if control is not None and control.valid and age_ms(tick_ns, control.logMonoTime) is not None:
      return control.logMonoTime, bool(control.carControl.longActive)
    return None

  def stop_params(self, tick_ns: int) -> tuple[float, float | None]:
    """(stopping gap, signal-stop adjust) in metres, re-read from Params at most every few seconds."""
    read_at = self._stop_params_read_at
    if self.params_dir is not None and (read_at is None or tick_ns - read_at >= STOP_PARAMS_REFRESH_NS):
      gap = read_param_m(self.params_dir, STOP_GAP_KEY, STOP_GAP_RANGE_M)
      self._stop_params = (STOP_GAP_DEFAULT_M if gap is None else gap,
                           read_param_m(self.params_dir, STOP_ADJUST_KEY, STOP_ADJUST_RANGE_M))
      self._stop_params_read_at = tick_ns
    return self._stop_params

  def _scene_sample(self, service: str, tick_ns: int) -> Any | None:
    """A sampled scene service's latest message while the scene itself would still use it (live.LIMITS_NS)."""
    event = self.samples.get(service)
    if event is None or not event.valid or not 0 < event.logMonoTime <= tick_ns:
      return None
    return event if tick_ns - event.logMonoTime <= LIMITS_NS[service] else None

  def _lead_stopped(self, tick_ns: int) -> bool:
    radar = self._scene_sample(LEAD_SERVICE, tick_ns)
    if radar is None:
      return False
    lead = radar.radarState.leadOne
    return bool(lead.status) and lead.vLead <= LEAD_STOPPED_MS

  def _soft_hold(self, tick_ns: int) -> bool:
    car = self._scene_sample(CAR_SERVICE, tick_ns)
    return car is not None and car.carState.softHoldActive > 0

  def intent(self, tick_ns: int) -> Intent | None:
    try:
      return self._intent(tick_ns)
    except AbsentField:  # stock planner: no carrot xState
      return None

  def _intent(self, tick_ns: int) -> Intent | None:
    event = self.samples.get("longitudinalPlan")
    if event is None or not event.valid or age_ms(tick_ns, event.logMonoTime) is None:
      return None
    plan = event.longitudinalPlan
    stop, reason = "none", "none"
    # The planner's explicit user stop (user_stop_distance) also drives e2eStop/e2eStopped, but nothing sets it on the
    # device today, so it cannot be told apart here and would read as "model".
    if plan.xState == X_E2E_STOPPED:
      # The red-signal guard (trafficState red) has priority over the driver's hold in the planner, so a stop it owns
      # keeps its model reason; hold only renames a standstill the guard does not own.
      guard_owns = plan.trafficState == 1
      stop, reason = "stopped", "hold" if not guard_owns and self._soft_hold(tick_ns) else "model"
    elif plan.xState in (X_E2E_STOP, X_E2E_STOP_PREPARE):
      stop, reason = "stopping", "model"
    elif plan.xState == X_LEAD and plan.hasLead and self._lead_stopped(tick_ns):
      stop, reason = "stopping", "lead"
    slowdown = None
    carrot = self.samples.get("carrotMan")
    if carrot is not None and carrot.valid and age_ms(tick_ns, carrot.logMonoTime) is not None:
      target = int(carrot.carrotMan.desiredSpeed)
      category = slowdown_reason(str(carrot.carrotMan.desiredSource))
      if category is not None and 0 < target < NO_LIMIT_KMH:
        slowdown = Slowdown(carrot.logMonoTime, category, target)
    gap, adjust = self.stop_params(tick_ns)
    return Intent(event.logMonoTime, stop, reason, self._control(tick_ns), gap, adjust, slowdown)

  def inputs(self, tick_ns: int) -> dict[str, Any]:
    """What this tick's frame was built from, for the frame log: the newest message per service (references), the
    detector's display packet as last read, and the Params values read from files. Cheap: one dict copy."""
    return {"tick_ns": tick_ns, "events": dict(self.latest), "display": self.display._raw,
            "params": {"signalMode": self._signal_mode, "stopGapM": self._stop_params[0], "stopAdjustM": self._stop_params[1]}}

  def _navi(self, tick_ns: int, max_age_ns: int) -> Any | None:
    event = self.samples.get("oniqNavi")
    if event is None or not event.valid or not 0 < event.logMonoTime <= tick_ns or tick_ns - event.logMonoTime > max_age_ns:
      return None
    return event

  def speed_bump(self, tick_ns: int) -> tuple[int, BumpDisplay] | None:
    event = self._navi(tick_ns, BUMP_MAX_AGE_NS)
    bump = navi_bump(event.stock.oniqNavi) if event is not None else None
    return (event.logMonoTime, bump) if bump is not None else None

  def with_next_turn(self, nav: Nav | None, tick_ns: int) -> Nav | None:
    """The frame's nav with the stock navigation's next turn (oniqNavi.turnPreview) when no other source has a maneuver.

    Display only. Independent of OniqNextTurn, which is the Comma's own screen. The distance is known to some tens of
    metres and goes out unrounded: the app moves its road arrow with it, and rounds the figure it prints."""
    if nav is not None and nav.maneuver is not None:
      return nav
    event = self._navi(tick_ns, TURN_MAX_AGE_NS)
    turn = preview_turn(event.stock.oniqNavi) if event is not None else None
    return nav if turn is None else replace(nav or Nav(), maneuver=turn[0], distance=round(turn[1], 1))

  def _road(self, tick_ns: int) -> Any | None:
    """_navi for the limit and the camera, and only while the car's CAN reaches us. navid ages its signs by the CAN clock:
    with no `can` event at all (pandad gone) that clock stands still and it publishes the last sign as fresh.
    The newest `can` is often a few ms newer than the tick (it is drained after the tick's time is taken): that is fresh."""
    can = self.latest.get("can")
    if can is None or tick_ns - can.logMonoTime > ROAD_MAX_AGE_NS:
      return None
    return self._navi(tick_ns, ROAD_MAX_AGE_NS)

  def with_factory_limit(self, nav: Nav | None, tick_ns: int) -> Nav | None:
    """The frame's nav with the limit the factory navigation posts (road_display.factory_limit) when no other source has one.

    Display only. nav.speedLimit has no source field on the wire: on this car the other sources (navInstruction,
    carState) are empty, so the number the app shows is the factory navigation's."""
    if nav is not None and nav.speedLimit is not None:
      return nav
    event = self._road(tick_ns)
    limit = factory_limit(event.stock.oniqNavi) if event is not None else None
    return nav if limit is None else replace(nav or Nav(), speedLimit=limit)

  def speed_camera(self, tick_ns: int) -> tuple[int, CameraDisplay] | None:
    event = self._road(tick_ns)
    camera = camera_ahead(event.stock.oniqNavi) if event is not None else None
    return (event.logMonoTime, camera) if camera is not None else None

  def calibration(self, tick_ns: int) -> CameraCalibration | None:
    event = self.samples.get("liveCalibration")
    if event is None or not event.valid or age_ms(tick_ns, event.logMonoTime) is None:
      return None
    calibration = event.liveCalibration
    status, percent = str(calibration.calStatus), int(calibration.calPerc)
    if status not in {"uncalibrated", "calibrated", "invalid", "recalibrating"} or not 0 <= percent <= 100:
      return None
    return CameraCalibration(event.logMonoTime, status, None if status == "invalid" else percent)


@dataclass(frozen=True)
class DiagnosticFrame(SceneFrame):
  planner_signal: PlannerSignal | None = None
  camera_calibration: CameraCalibration | None = None
  intent: Intent | None = None
  speed_bump: tuple[int, BumpDisplay] | None = None
  speed_camera: tuple[int, CameraDisplay] | None = None
  voice_relay: str = ""
  voice_relay_pulse: bool = False
  protocol: int = 1
  # For the frame log only, never on the wire: the reader's tick (monotonic ns) and Diagnostics.inputs at that tick.
  tick_ns: int | None = field(default=None, compare=False)
  inputs: Any = field(default=None, compare=False, repr=False)

  def navi_wire(self, now_ns: int) -> dict[str, dict[str, Any]]:
    """What the factory navigation says lies ahead, each part only while its message is fresh at now_ns."""
    body: dict[str, dict[str, Any]] = {}
    if self.speed_bump is not None:
      stamp, bump = self.speed_bump
      if 0 <= now_ns - stamp <= BUMP_MAX_AGE_NS:
        body["speedBump"] = {"distance": bump.distance, "state": "slowing" if bump.slowing else "recognized",
                             "source": bump.source}
    if self.speed_camera is not None:
      stamp, camera = self.speed_camera
      if 0 <= now_ns - stamp <= ROAD_MAX_AGE_NS:
        body["speedCamera"] = {"distance": round(camera.distance, 1), "kph": camera.kph}
    return body

  def to_json(self, now_ns: int | None = None) -> str:
    """The wire body; the diagnostics' ages are measured at now_ns (default: now, the send time)."""
    base = SceneFrame(**{f.name: getattr(self, f.name) for f in fields(SceneFrame)}).to_json()
    if self.protocol == 1:
      return base
    body = json.loads(base)
    body["version"] = 2
    now = time.monotonic_ns() if now_ns is None else now_ns
    for key, diagnostic in (("plannerSignal", self.planner_signal), ("cameraCalibration", self.camera_calibration),
                            ("intent", self.intent)):
      if diagnostic is not None and (value := diagnostic.to_wire(now)) is not None:
        body[key] = value
    body.update(self.navi_wire(now))
    if self.voice_relay:
      body["voiceRelay"] = self.voice_relay
      body["voiceRelayPulse"] = self.voice_relay_pulse
    return json.dumps(body, allow_nan=False, separators=(",", ":"))


class DiagnosticSource(LiveSource):
  def __init__(self, *, bus, params_dir, display_path: Path = DISPLAY_PATH):
    self.diagnostics: Diagnostics
    self.active: Callable[[], bool] = lambda: True
    self.road_hub: RoadHub | None = None
    self.voice_indicator = VoiceIndicator()
    self.navi_failed: set[str] = set()

    def make_bus(addr):
      reader = bus(addr)
      if hasattr(reader, "road"):
        reader.road.hub = self.road_hub
      self.diagnostics = Diagnostics(reader, params_dir, display_path)
      return self.diagnostics

    super().__init__(bus=make_bus, params_dir=params_dir)

  def _navi_part(self, name: str, tick_ns: int, *held: Any) -> Any:
    """Diagnostics.<name>(*held, tick_ns). An error costs that value only (held, or None): raised out of ticks() it would
    drop every phone. Logged once per part."""
    try:
      return getattr(self.diagnostics, name)(*held, tick_ns)
    except Exception:
      if name not in self.navi_failed:
        cloudlog.exception(f"hioniq bridge: {name} failed")
      self.navi_failed.add(name)
      return held[0] if held else None

  def ticks(self):
    frames = super().ticks()
    while not self._stop.is_set():
      # Keep the listening socket available, but build scenes only for a consumer. Once subscribed, drain raw
      # packets during idle periods so CAN/video queues cannot accumulate and replay stale traffic on reconnect.
      while not self.active():
        if hasattr(self, "diagnostics"):
          self.diagnostics.bus.discard_pending()
        if self._stop.wait(0.05):
          return
      try:
        frame, tick_ns = next(frames)
      except StopIteration:
        return
      voice_relay, pulse = self.voice_indicator.status()
      nav = self._navi_part("with_next_turn", tick_ns, frame.nav)
      frame = replace(frame, nav=self._navi_part("with_factory_limit", tick_ns, nav))
      yield DiagnosticFrame(
        **{f.name: getattr(frame, f.name) for f in fields(SceneFrame)},
        planner_signal=self.diagnostics.signal(tick_ns),
        camera_calibration=self.diagnostics.calibration(tick_ns),
        intent=self.diagnostics.intent(tick_ns),
        speed_bump=self._navi_part("speed_bump", tick_ns),
        speed_camera=self._navi_part("speed_camera", tick_ns),
        voice_relay=voice_relay,
        voice_relay_pulse=pulse > 0,
        tick_ns=tick_ns,
        inputs=self.diagnostics.inputs(tick_ns),
      ), tick_ns


class DiagnosticBroadcaster(Broadcaster):
  """Use the existing latest-frame queue independently for each wire version. Every frame also goes to the recorder
  (frame_log.FrameRecorder), whether or not a client is connected; its offer never blocks or raises."""

  def __init__(self, token: str | None, recorder: Any = None, on_message: Callable[[str], Any] | None = None,
               settings: Any = None, secret: str | None = None):
    super().__init__(token, secret)
    self.road_hub: RoadHub | None = None
    self.v2 = Broadcaster(token, secret)
    self.on_message = self.v2.on_message = on_message  # one handler for both wire versions (bookmark requests)
    self.v2.settings = settings  # settings_hub.SettingsHub or None
    self.recorder = recorder
    self.v2.on_sent = getattr(recorder, "sent", None)  # the log keeps the payload of the first v2 send that completed

  @property
  def count(self) -> int:
    return super().count + self.v2.count

  def offer(self, frame: SceneFrame, scheduled_at: float) -> None:
    if self.recorder is not None:
      self.recorder.offer(frame)
    super().offer(frame, scheduled_at)
    if isinstance(frame, DiagnosticFrame) and self.v2.count:
      self.v2.offer(replace(frame, protocol=2), scheduled_at)

  def refuse(self) -> None:
    super().refuse()
    self.v2.refuse()

  async def close(self, drain_s: float = 0) -> None:
    await asyncio.gather(super().close(drain_s), self.v2.close(drain_s))

  def end_plain(self) -> list[WebSocket]:
    return super().end_plain() + self.v2.end_plain()

  def handle(self, request: Request) -> Upgrade | Reject:
    """The 12.16 protocol negotiation on ws.py: no Hioniq-Protocol headers is v1 (Broadcaster.handle); otherwise the
    token, then one decimal Min and Max each, v2 when the range allows it."""
    minimum = request.headers.get("hioniq-protocol-min", [])
    maximum = request.headers.get("hioniq-protocol-max", [])
    if "hioniq_discovery" in request.query or (not minimum and not maximum):
      return super().handle(request)
    if not self.authorized(request):
      return Reject(401, "Unauthorized", "token required\n")
    if not all(len(values) == 1 and values[0].isascii() and values[0].isdecimal() and len(values[0]) <= 9
               for values in (minimum, maximum)):
      return Reject(400, "Bad Request", "invalid protocol range\n")
    lo, hi = int(minimum[0]), int(maximum[0])
    if lo <= 0 or hi < lo:
      return Reject(400, "Bad Request", "invalid protocol range\n")
    version = min(hi, 2)
    if version < lo:
      return Reject(426, "Upgrade Required", "unsupported protocol range\n")
    headers = {"Hioniq-Protocol-Min": "1", "Hioniq-Protocol-Max": "2", "Hioniq-Protocol": str(version)}
    if version == 2 and not request.secure:
      headers["Hioniq-Capabilities"] = f"{PLAIN_CAPABILITIES}, secureLink.v1" if self.secret else PLAIN_CAPABILITIES
    elif version == 2:
      headers["Hioniq-Capabilities"] = CAPABILITIES if self.v2.settings is None else f"{CAPABILITIES}, settings.v1"
    clients = self.v2 if version == 2 else self
    hub = self.road_hub
    if version == 2 and request.secure and hub is not None and request.header("Hioniq-Road") == "1":
      headers["Hioniq-Capabilities"] += ", road.v1"
      return Upgrade(lambda ws: hub.serve(ws, clients.serve_client), headers)
    return Upgrade(clients.serve_client, headers)
