"""Read-only diagnostics from device cereal services, separate from the vendored v1 scene."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, fields, replace
from typing import Any

from aiohttp import WSMsgType, web

from openpilot.selfdrive.hioniq.hioniq_bridge.frame import SceneFrame
from openpilot.selfdrive.hioniq.hioniq_bridge.live import CerealBus, LiveSource
from openpilot.selfdrive.hioniq.hioniq_bridge.server import Broadcaster, token_ok

SIGNAL_TTL_MS = 1000
CALIBRATION_TTL_MS = 3000
CAPABILITIES = "plannerSignal.v1, cameraCalibration.v1"
SERVICES = ("longitudinalPlan", "carControl", "liveCalibration")


def age_ms(now_ns: int, stamp_ns: int) -> int | None:
  return (now_ns - stamp_ns + 999_999) // 1_000_000 if 0 < stamp_ns <= now_ns else None


@dataclass(frozen=True)
class PlannerSignal:
  stamp_ns: int
  observation: str
  stop_requested: bool
  control: tuple[int, bool] | None

  def to_wire(self, now_ns: int) -> dict[str, Any] | None:
    age = age_ms(now_ns, self.stamp_ns)
    if age is None or age >= SIGNAL_TTL_MS:
      return None
    body = {"schemaVersion": 1, "ageMs": age, "observation": self.observation, "stopRequest": "none"}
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


class DiagnosticBus(CerealBus):
  """Own the extra conflated sockets alongside the other shared bus subscriptions."""

  def __init__(self, addr: str):
    super().__init__(addr)
    self.diagnostic_sockets = [self._messaging.sub_sock(service, addr=addr, conflate=True) for service in SERVICES]

  def receive(self) -> list[Any]:
    events = super().receive()
    for sock in self.diagnostic_sockets:
      if (raw := sock.receive(non_blocking=True)) is not None:
        events.append(self._messaging.log_from_bytes(raw))
    return events


class Diagnostics:
  def __init__(self, bus):
    self.bus = bus
    self.samples: dict[str, Any] = {}

  def receive(self) -> list[Any]:
    scene_events = []
    events = self.bus.receive()
    now_ns = time.monotonic_ns()
    for event in events:
      service = event.which()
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
    event = self.samples.get("longitudinalPlan")
    if event is None or not event.valid or age_ms(tick_ns, event.logMonoTime) is None:
      return None
    plan = event.longitudinalPlan
    if plan.signalDetectionSuspended:
      return PlannerSignal(event.logMonoTime, "paused", False, None)
    # The published observation is group-level evidence. The stop flag is the planner's
    # red stop intent, which can outlive a confirmed observation.
    color = {1: "red", 2: "green", 3: "mixed"}.get(plan.signalObservationColor, "unknown")
    control = self.samples.get("carControl")
    authority = None
    if control is not None and control.valid and age_ms(tick_ns, control.logMonoTime) is not None:
      authority = (control.logMonoTime, bool(control.carControl.longActive))
    return PlannerSignal(event.logMonoTime, color, plan.trafficState == 1, authority)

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
  protocol: int = 1

  def to_json(self) -> str:
    base = SceneFrame(**{field.name: getattr(self, field.name) for field in fields(SceneFrame)}).to_json()
    if self.protocol == 1:
      return base
    body = json.loads(base)
    body["version"] = 2
    now = time.monotonic_ns()
    for key, diagnostic in (("plannerSignal", self.planner_signal), ("cameraCalibration", self.camera_calibration)):
      if diagnostic is not None and (value := diagnostic.to_wire(now)) is not None:
        body[key] = value
    return json.dumps(body, allow_nan=False, separators=(",", ":"))


class DiagnosticSource(LiveSource):
  def __init__(self, *, bus, params_dir):
    self.diagnostics: Diagnostics

    def make_bus(addr):
      self.diagnostics = Diagnostics(bus(addr))
      return self.diagnostics

    super().__init__(bus=make_bus, params_dir=params_dir)

  def ticks(self):
    for frame, tick_ns in super().ticks():
      yield DiagnosticFrame(
        **{field.name: getattr(frame, field.name) for field in fields(SceneFrame)},
        planner_signal=self.diagnostics.signal(tick_ns),
        camera_calibration=self.diagnostics.calibration(tick_ns),
      ), tick_ns


class DiagnosticBroadcaster(Broadcaster):
  """Use the existing latest-frame queue independently for each wire version."""

  def __init__(self, token: str):
    super().__init__(token)
    self.v2 = Broadcaster(token)

  @property
  def count(self) -> int:
    return super().count + self.v2.count

  def offer(self, frame: SceneFrame, scheduled_at: float) -> None:
    super().offer(frame, scheduled_at)
    if isinstance(frame, DiagnosticFrame) and self.v2.count:
      self.v2.offer(replace(frame, protocol=2), scheduled_at)

  async def close(self, drain_s: float = 0) -> None:
    await super().close(drain_s)
    await self.v2.close(drain_s)

  async def handle(self, request: web.Request) -> web.StreamResponse:
    minimum = request.headers.getall("Hioniq-Protocol-Min", [])
    maximum = request.headers.getall("Hioniq-Protocol-Max", [])
    if not minimum and not maximum:
      return await super().handle(request)
    if not token_ok(self.token, request.query.get("token")):
      return web.Response(status=401, text="token required\n")
    if not all(len(values) == 1 and values[0].isascii() and values[0].isdecimal() and len(values[0]) <= 9
               for values in (minimum, maximum)):
      return web.Response(status=400, text="invalid protocol range\n")
    lo, hi = int(minimum[0]), int(maximum[0])
    if lo <= 0 or hi < lo:
      return web.Response(status=400, text="invalid protocol range\n")
    version = min(hi, 2)
    if version < lo:
      return web.Response(status=426, text="unsupported protocol range\n")
    ws = web.WebSocketResponse(heartbeat=10.0)
    ws.headers.update({"Hioniq-Protocol-Min": "1", "Hioniq-Protocol-Max": "2", "Hioniq-Protocol": str(version)})
    if version == 2:
      ws.headers["Hioniq-Capabilities"] = CAPABILITIES
    clients = self.v2 if version == 2 else self
    await ws.prepare(request)
    clients.add(ws)
    try:
      async for msg in ws:
        if msg.type == WSMsgType.ERROR:
          break
    finally:
      clients.remove(ws)
    return ws
