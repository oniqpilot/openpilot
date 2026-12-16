"""Stock events seen through the fork's names: the edge where the hioniq bridge and the lab tools meet stock v1.0.

The bridge (selfdrive/hioniq in the fork, hash-pinned to the hioniq repo) and tools/eval read capnp readers by fork
name: `event.which() == "liveTracks"`, `lead.status`, `getattr(car_state, "bodyState", None)`. `fork_view(event)`
wraps one stock Event so that code keeps working, with three rules decided per field from the two frozen ordinal
tables, never from a guess:

  mapped    the stock field with the same name (or a listed rename: liveTracks -> radarTracks, status -> present) and
            the same type (struct types compared through STRUCT_RENAMES). Read straight from the stock reader.
  absent    stock has no such field, keeps it only under `deprecated` (stock code never writes it), or has it with a
            different type. Reading it raises AbsentField, an AttributeError: `getattr(x, name, default)` takes its
            default, a direct read fails loudly. It never reads as capnp's zero.
  unknown   not a fork field either: plain AttributeError, as capnp would.

What this cannot see: a field with the same name and type whose meaning changed between the fork and stock. The ones
the bridge reads are reviewed in fieldmap.py.
"""
from __future__ import annotations

import functools
from typing import Any

from openpilot.oniq.schema.table import FORK_TSV, STOCK_TSV, read_tsv

# Event members renamed in 1.0 (same ordinal, same meaning). Fork name -> stock name.
SERVICE_RENAMES = {
  "roadCameraState": "narrowRoadCameraState",
  "driverCameraState": "cabinCameraState",
  "roadEncodeIdx": "narrowRoadEncodeIdx",
  "driverEncodeIdx": "cabinEncodeIdx",
  "roadEncodeData": "narrowRoadEncodeData",
  "driverEncodeData": "cabinEncodeData",
  "qRoadEncodeData": "qNarrowRoadEncodeData",
  "qRoadEncodeIdx": "qNarrowRoadEncodeIdx",
  "livestreamRoadEncodeIdx": "livestreamNarrowRoadEncodeIdx",
  "livestreamDriverEncodeIdx": "livestreamCabinEncodeIdx",
  "livestreamRoadEncodeData": "livestreamNarrowRoadEncodeData",
  "livestreamDriverEncodeData": "livestreamCabinEncodeData",
  "liveCalibration": "extrinsicsCalibration",
  "androidLog": "operatingSystemLog",
  "liveParameters": "vehicleParameters",
  "liveTorqueParameters": "lateralTorqueParameters",
  "livePose": "deviceMotion",
  "liveTracks": "radarTracks",
  "liveDelay": "lateralDelay",
}
# Struct types renamed with them (nested types follow the prefix).
STRUCT_RENAMES = {
  "LiveCalibrationData": "ExtrinsicsCalibration",
  "AndroidLogEntry": "OperatingSystemLogEntry",
  "LiveParametersData": "VehicleParameters",
  "LiveTorqueParametersData": "LateralTorqueParameters",
  "LivePose": "DeviceMotion",
  "LiveDelayData": "LateralDelay",
}
# Fields renamed in 1.0 with the same ordinal, type and meaning. (fork struct, fork name) -> stock name.
FIELD_RENAMES = {
  ("Event", fork): stock for fork, stock in SERVICE_RENAMES.items()
} | {
  ("RadarState.LeadData", "status"): "present",
  ("LiveTorqueParametersData", "liveValid"): "valid",
}


class AbsentField(AttributeError):
  """A fork field stock v1.0 does not produce. An AttributeError, so getattr(x, name, default) still works."""


def stock_space(fork_space: str) -> str:
  head, _, rest = fork_space.partition(".")
  head = STRUCT_RENAMES.get(head, head)
  return f"{head}.{rest}" if rest else head


def _stock_type(fork_type: str) -> str:
  if fork_type.startswith("List(") and fork_type.endswith(")"):
    return f"List({_stock_type(fork_type[5:-1])})"
  return stock_space(fork_type)


@functools.cache
def _members() -> tuple[dict, dict]:
  def index(table):
    out: dict[str, dict[str, str]] = {}
    for (space, _), (name, typ) in table.items():
      out.setdefault(space, {})[name] = typ
    return out
  return index(read_tsv(FORK_TSV)), index(read_tsv(STOCK_TSV))


@functools.cache
def resolve(fork_space: str, name: str) -> tuple[str, str]:
  """("mapped", stock name) | ("absent", why) | ("unknown", why) for one field read by its fork name."""
  fork, stock = _members()
  fork_type = fork.get(fork_space, {}).get(name)
  if fork_type is None:
    return "unknown", f"{fork_space} has no field {name} in the fork schema"
  stock_name = FIELD_RENAMES.get((fork_space, name), name)
  space = stock_space(fork_space)
  stock_type = stock.get(space, {}).get(stock_name)
  if stock_type is None:
    if stock.get(space, {}).get(f"deprecated.{stock_name}") is not None:
      return "absent", f"stock keeps {space}.{stock_name} only under deprecated: never written"
    return "absent", f"stock {space} has no {stock_name}"
  if stock_name.endswith("DEPRECATED"):
    return "absent", f"stock {space}.{stock_name} is deprecated"
  if _stock_type(fork_type) != stock_type:
    return "absent", f"{space}.{stock_name} is {stock_type} in stock, {fork_type} in the fork"
  return "mapped", stock_name


def _wrap(value: Any, fork_type: str) -> Any:
  if fork_type.startswith("List(") and fork_type.endswith(")"):
    inner = fork_type[5:-1]
    if _is_struct(inner):
      return [StructView(v, inner) for v in value]
    return value
  if _is_struct(fork_type):
    return StructView(value, fork_type)
  return value


def _is_struct(fork_type: str) -> bool:
  fork, _ = _members()
  return fork_type in fork and not all(t == "enumerant" for t in fork[fork_type].values())


class StructView:
  """One stock struct reader, read by fork field names."""
  __slots__ = ("_reader", "_space")

  def __init__(self, reader: Any, fork_space: str):
    self._reader = reader
    self._space = fork_space

  def __getattr__(self, name: str) -> Any:
    status, detail = resolve(self._space, name)
    if status == "unknown":
      raise AttributeError(detail)
    if status == "absent":
      raise AbsentField(f"{self._space}.{name}: {detail}")
    return _wrap(getattr(self._reader, detail), _members()[0][self._space][name])

  def which(self) -> str:
    return self._reader.which()

  def __repr__(self) -> str:
    return f"<stock {stock_space(self._space)} as fork {self._space}>"


_STOCK_TO_FORK_SERVICE = {stock: fork for fork, stock in SERVICE_RENAMES.items()}


class EventView:
  """One stock Event read as a fork Event: which() gives the fork service name, the member reads by fork names."""
  __slots__ = ("_event", "_which")

  def __init__(self, event: Any):
    self._event = event
    stock_which = event.which()
    self._which = _STOCK_TO_FORK_SERVICE.get(stock_which, stock_which)

  def which(self) -> str:
    return self._which

  @property
  def logMonoTime(self) -> int:
    return self._event.logMonoTime

  @property
  def valid(self) -> bool:
    return self._event.valid

  @property
  def stock(self) -> Any:
    """The stock reader underneath, for code that already speaks stock."""
    return self._event

  def __getattr__(self, name: str) -> Any:
    if name != self._which:
      status, detail = resolve("Event", name)
      if status == "unknown":
        raise AttributeError(detail)
      raise AbsentField(f"Event.{name}: this event is {self._which}" + (f" ({detail})" if status == "absent" else ""))
    status, detail = resolve("Event", name)
    if status != "mapped":
      raise AbsentField(f"Event.{name}: {detail}")
    return _wrap(getattr(self._event, detail), _members()[0]["Event"][name])

  def __repr__(self) -> str:
    return f"<stock event {self._event.which()} as fork {self._which}>"


def fork_view(event: Any) -> EventView:
  return EventView(event)


def fork_named(source: Any, dialect: str = "auto") -> tuple[str, list[Any]]:
  """(dialect, events) of one log file, all readable by fork names: an old fork log's own readers, or a stock log's
  events through fork_view (absent fields raise AbsentField). For code written against the fork (tools/eval,
  tools/scarab_compare, the bridge's replay source) that must read both kinds of logs.

  A stock log's events whose service does not map to a fork one (stock-only chestnutState, DEPRECATED slots) are left
  out: fork code has no reader for them, and the bridge's FrameClock.feed reads getattr(event, event.which()) for every event it is given. Code that
  wants them reads logs.read_log instead. This is not a drop-in: fieldmap.to_fix() lists the reads that still fail."""
  from openpilot.oniq.compat.logs import FORK, read_log
  log = read_log(source, dialect)
  if log.dialect == FORK:
    return log.dialect, log.events
  views = (fork_view(e) for e in log.events)
  return log.dialect, [v for v in views if resolve("Event", v.which())[0] == "mapped"]
