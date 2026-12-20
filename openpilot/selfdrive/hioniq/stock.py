"""Stock v1.0 messages as the hash-pinned bridge reads them: the bridge's edge onto the stock core (CONTRACTS slice 5).

The vendored hioniq_bridge reads fork names (liveTracks, carState.bodyState, lead.status). Each stock event goes
through oniq/compat/view.fork_view, which maps renamed fields and raises AbsentField (an AttributeError) for a field
stock does not produce, so the bridge's getattr(x, name, default) takes its default. This module adds what fork_view
cannot decide alone, one row per entry of compat.fieldmap.to_fix() the bridge reaches:

  carState.speedLimit       stock has no HDA limit: NaN, which the bridge's _finite turns into "no limit".
  carState.brakeLights      12.16's formula (carstate.py update_canfd): brakePressed or a lit lamp (hioniqBody
                            brakeLamp: TCS BrakeLight / 0x412) or aEgo < -0.5. Without a fresh hioniqBody the lamp
                            term is left out (as 12.16 did for a missing 0x412).
  carState.bodyState        from a fresh hioniqBody (oniq/body/bodyd.py: on by default on the Ioniq 9), under the 12.16
                            names, plus automaticHeadlights (the CarStatus name; 12.16 had no such field); absent
                            otherwise, so the bridge sends no body fields.
  liveTracks.points.aRel    stock RadarPoint has none: NaN, which the bridge turns into "accel unknown".
  liveTracks.points.radarSource
                            "": every stock track is a plain front-radar track, never a corner one.
  track and lead ids        stock numbers radar tracks from 0 per drive, a new id each time a slot reappears; carrot
                            numbered front slot n as 32 + n, and the bridge treats ids 32..63 as copies of the raw slot
                            it decodes itself (frame._front_slot) whenever carParams says CAN-FD Hyundai without a radar
                            group flag (stock: extFlags absent, read as 0). So stock ids are moved past that window by
                            TRACK_ID_OFFSET, tracks and radarState leads alike, and no stock track claims to be a copy.
  longitudinalPlan, carrotMan, softHoldActive
                            carrot planner fields: absent on stock. diagnostics.py reports no planner signal or intent.

`can` events are passed through unwrapped: Event.can and CanData are the same in both schemas, and wrapping ~100
frames per batch in views would cost the bridge far more CPU than the decode itself.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from openpilot.oniq.compat.view import SERVICE_RENAMES, AbsentField, StructView, fork_view
from openpilot.selfdrive.hioniq.hioniq_bridge.frame import SERVICES as SCENE_SERVICES

BODY_SERVICE = "hioniqBody"
BODY_MAX_AGE_NS = 1_000_000_000  # bodyd publishes at 10 Hz
TRACK_ID_OFFSET = 1000
BRAKE_DECEL = -0.5  # m/s^2, 12.16 brakeLights

_BODY_TRI = {  # 12.16 carState.bodyState name -> hioniqBody field
  "locked": "locked", "frontLeftDoorOpen": "doorFrontLeft", "frontRightDoorOpen": "doorFrontRight",
  "rearLeftDoorOpen": "doorRearLeft", "rearRightDoorOpen": "doorRearRight", "trunkOpen": "tailgate",
  "lowBeam": "headlampLow", "highBeam": "headlampHigh", "automaticHeadlights": "headlampAuto",
}


def stock_service(fork_name: str) -> str:
  return SERVICE_RENAMES.get(fork_name, fork_name)


class CanEvent:
  """A stock `can` event under its own reader: which, logMonoTime, valid and can are the same in both schemas."""
  __slots__ = ("_event",)

  def __init__(self, event: Any) -> None:
    self._event = event

  def which(self) -> str:
    return "can"

  @property
  def logMonoTime(self) -> int:
    return self._event.logMonoTime

  @property
  def valid(self) -> bool:
    return self._event.valid

  @property
  def can(self) -> Any:
    return self._event.can


class BodyStateView:
  """One hioniqBody under the 12.16 carState.bodyState names; Tri reads as its name (unknown / no / yes)."""
  __slots__ = ("_body",)

  def __init__(self, body: Any) -> None:
    self._body = body

  def __getattr__(self, name: str) -> Any:
    if name in _BODY_TRI:
      return str(getattr(self._body, _BODY_TRI[name]))
    if name == "windowsKnown":
      return bool(self._body.windowFlagsKnown)
    if name == "windowOpenFlags":
      return int(self._body.windowFlags)
    if name == "seatPosition":
      return float(self._body.driverSeatSlide)
    raise AttributeError(name)


class CarStateView:
  def __init__(self, car_state: StructView, body: Any | None) -> None:
    self._car_state = car_state
    self._body = body

  def __getattr__(self, name: str) -> Any:
    if name == "speedLimit":
      return math.nan
    if name == "bodyState":
      if self._body is None:
        raise AbsentField("carState.bodyState: no fresh hioniqBody")
      return BodyStateView(self._body)
    if name == "brakeLights":
      lamp = self._body is not None and str(self._body.brakeLamp) == "yes"
      return bool(self._car_state.brakePressed) or lamp or float(self._car_state.aEgo) < BRAKE_DECEL
    return getattr(self._car_state, name)


class TrackView:
  __slots__ = ("_point",)

  def __init__(self, point: StructView) -> None:
    self._point = point

  def __getattr__(self, name: str) -> Any:
    if name == "trackId":
      return int(self._point.trackId) + TRACK_ID_OFFSET
    if name == "aRel":
      return math.nan
    if name == "radarSource":
      return ""
    return getattr(self._point, name)


class TracksView:
  def __init__(self, tracks: StructView) -> None:
    self._tracks = tracks
    self.points = [TrackView(p) for p in tracks.points]

  def __getattr__(self, name: str) -> Any:
    return getattr(self._tracks, name)


class LeadView:
  __slots__ = ("_lead",)

  def __init__(self, lead: StructView) -> None:
    self._lead = lead

  def __getattr__(self, name: str) -> Any:
    if name == "radarTrackId":
      track_id = int(self._lead.radarTrackId)
      return track_id + TRACK_ID_OFFSET if track_id >= 0 else track_id
    return getattr(self._lead, name)


class RadarStateView:
  def __init__(self, radar: StructView) -> None:
    self._radar = radar
    self.leadOne, self.leadTwo = LeadView(radar.leadOne), LeadView(radar.leadTwo)

  def __getattr__(self, name: str) -> Any:
    return getattr(self._radar, name)


def nav_speed_limit_for_pinned(speed_limit_ms: float) -> float:
  """Stock navInstruction.speedLimit is m/s, always. The pinned nav.nav_instruction_speed_limit_kph guesses the unit
  (carrot sent km/h there): it takes values >= 45 as km/h and anything below 30 as m/s, so a stock 30.0 m/s would show
  as 30 km/h instead of 108. This gives it a value it reads back as exactly round(m/s * 3.6) km/h: the km/h figure when
  that is >= 45, else the km/h figure in m/s (< 12.5, read as m/s). Not finite or <= 0.1 passes through (no limit)."""
  if not math.isfinite(speed_limit_ms) or speed_limit_ms <= 0.1:
    return speed_limit_ms
  kph = round(speed_limit_ms * 3.6)
  return float(kph) if kph >= 45 else kph / 3.6


class NavInstructionView:
  def __init__(self, nav: StructView) -> None:
    self._nav = nav

  @property
  def speedLimit(self) -> float:
    return nav_speed_limit_for_pinned(float(self._nav.speedLimit))

  def __getattr__(self, name: str) -> Any:
    return getattr(self._nav, name)


class AdaptedEvent:
  """A fork_view event whose member is replaced by one of the views above."""
  __slots__ = ("_event", "_member")

  def __init__(self, event: Any, member: Any) -> None:
    self._event = event
    self._member = member

  def which(self) -> str:
    return self._event.which()

  @property
  def logMonoTime(self) -> int:
    return self._event.logMonoTime

  @property
  def valid(self) -> bool:
    return self._event.valid

  @property
  def stock(self) -> Any:
    return self._event.stock

  def __getattr__(self, name: str) -> Any:
    if name == self._event.which():
      return self._member
    return getattr(self._event, name)


class StockAdapter:
  """Stock events in, events the bridge can read out. Keeps the newest hioniqBody for the carState that follows."""

  def __init__(self) -> None:
    self.body: Any = None  # the newest hioniqBody event

  def _fresh_body(self, at_ns: int) -> Any | None:
    body = self.body
    if body is None or not body.valid or not 0 <= at_ns - body.logMonoTime <= BODY_MAX_AGE_NS:
      return None
    return body.hioniqBody

  def adapt(self, events: list[Any]) -> list[Any]:
    """In time order. hioniqBody is consumed here (the bridge has no reader for it); stock-only services are left out."""
    out = []
    for event in sorted(events, key=lambda e: e.logMonoTime):
      which = event.which()
      if which == BODY_SERVICE:
        if self.body is None or self.body.logMonoTime <= event.logMonoTime:
          self.body = event
        continue
      if which == "can":
        out.append(CanEvent(event))
        continue
      view = fork_view(event)
      fork = view.which()
      if fork == "carState":
        out.append(AdaptedEvent(view, CarStateView(view.carState, self._fresh_body(event.logMonoTime))))
      elif fork == "liveTracks":
        out.append(AdaptedEvent(view, TracksView(view.liveTracks)))
      elif fork == "radarState":
        out.append(AdaptedEvent(view, RadarStateView(view.radarState)))
      elif fork == "navInstruction":
        out.append(AdaptedEvent(view, NavInstructionView(view.navInstruction)))
      else:
        out.append(view)
    return out


class StockBus:
  """live.CerealBus on stock v1.0's msgq: loopback only (stock sub_sock has no addr), stock service names, every
  event through StockAdapter. `extra`: more fork-named services to read conflated (diagnostics')."""

  def __init__(self, addr: str = "127.0.0.1", extra: tuple[str, ...] = ()) -> None:
    from openpilot.cereal import messaging
    from openpilot.cereal.services import SERVICE_LIST
    del addr  # stock msgq has no remote subscribers; the bridge only ever used loopback
    self._messaging = messaging
    names = [stock_service(s) for s in (*SCENE_SERVICES, *extra)]
    self.services = [s for s in dict.fromkeys(names) if s in SERVICE_LIST] + [BODY_SERVICE]
    self._latest = [messaging.sub_sock(s, conflate=True) for s in self.services]
    self._can = messaging.sub_sock("can")
    self.adapter = StockAdapter()
    from openpilot.selfdrive.hioniq.road import RoadReader
    self.road = RoadReader()

  def discard_pending(self) -> None:
    """Drain existing subscriptions without parsing or adapting events while the scene has no consumers."""
    for sock in (*self._latest, self._can, *self.road.sockets.values()):
      self._messaging.drain_sock_raw(sock)
    self.road.discard()

  def receive(self) -> list[Any]:
    from_bytes = self._messaging.log_from_bytes
    events = [from_bytes(raw) for sock in self._latest if (raw := sock.receive(non_blocking=True)) is not None]
    self.road.receive(self, events)
    events += [from_bytes(raw) for raw in self._messaging.drain_sock_raw(self._can)]
    return self.adapter.adapt(events)


def read_car_params(params_dir: Path) -> Any:
  """live.read_car_params on stock: CarParams is opendbc's car.capnp now (stock cereal exports no `car`), read by
  fork names. None while card has not written it."""
  from opendbc.car.structs import car
  from openpilot.cereal import messaging
  for key in ("CarParams", "CarParamsPersistent"):
    try:
      data = (params_dir / key).read_bytes()
    except OSError:
      continue
    if data:
      try:
        return StructView(messaging.log_from_bytes(data, car.CarParams), "CarParams")
      except Exception:  # a half-written or foreign value: try the next key
        continue
  return None


def install() -> None:
  """Point the pinned live reader at stock CarParams. live.LiveReader looks the function up at each call."""
  from openpilot.selfdrive.hioniq.hioniq_bridge import live
  live.read_car_params = read_car_params


def replay_events(stock_events: list[Any]) -> list[Any]:
  """A stock log's events, ready for hioniq_bridge.sources.sample_frames (replay of what the live bus would give)."""
  from openpilot.oniq.compat.view import resolve
  adapter = StockAdapter()
  events = [e for e in stock_events if e.which() in ("can", BODY_SERVICE) or
            resolve("Event", fork_view(e).which())[0] == "mapped"]
  return adapter.adapt(events)
