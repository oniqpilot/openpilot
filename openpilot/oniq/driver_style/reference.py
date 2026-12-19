"""Private, retrospective reference for parked review. Never consumed by driving controls."""
from dataclasses import asdict, dataclass, fields
import math
from typing import Any

KEY = "OniqDriverReference"
SCHEMA = 1


@dataclass(frozen=True)
class DriverReference:
  trip_count: int
  follow_count: int
  stop_count: int
  coast_count: int
  lane_seconds: int
  following_s: float | None
  stop_s: float | None
  stop_cm: float | None
  coast_s: float | None
  offset_cm: float | None

  def as_record(self) -> dict:
    return {"schema": SCHEMA, **asdict(self)}


def parse_reference(data: Any) -> DriverReference | None:
  """Only aggregate numbers. Reject unknown fields, booleans as numbers and mismatched support."""
  names = {f.name for f in fields(DriverReference)}
  if type(data) is not dict or set(data) != names | {"schema"} or type(data["schema"]) is not int or data["schema"] != SCHEMA:
    return None
  for name in ("trip_count", "follow_count", "stop_count", "coast_count", "lane_seconds"):
    if type(data[name]) is not int or not 0 <= data[name] <= 10_000_000:
      return None
  if data["trip_count"] < 2:
    return None
  # Guard only the display format. These are not driving limits.
  bounds = (("following_s", "follow_count", 0., 30.), ("stop_s", "stop_count", 0., 30.),
            ("stop_cm", "stop_count", 0., 1000.), ("coast_s", "coast_count", 0., 30.),
            ("offset_cm", "lane_seconds", -200., 200.))
  for name, count, low, high in bounds:
    value = data[name]
    if data[count] == 0:
      if value is not None:
        return None
    elif type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
      return None
  if not any(data[name] is not None for name, *_ in bounds):
    return None
  return DriverReference(**{name: data[name] for name in names})


def load_reference(params=None) -> DriverReference | None:
  from openpilot.common.params import Params, UnknownKeyName
  from openpilot.common.swaglog import cloudlog
  try:
    store = params if params is not None else Params()
    # BYTES avoids logging untrusted values when JSON decoding fails.
    raw = store.get(KEY)
    if not raw or not isinstance(raw, bytes) or len(raw) > 1024:
      return None
    return decode(raw)
  except (OSError, RuntimeError, UnknownKeyName) as exc:
    cloudlog.warning(f"Driver reference unavailable: {type(exc).__name__}")
    return None


def decode(raw: bytes) -> DriverReference | None:
  import json
  if len(raw) > 1024:
    return None
  try:
    return parse_reference(json.loads(raw.decode("utf-8")))
  except (UnicodeError, ValueError, RecursionError):
    return None
