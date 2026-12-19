"""Aggregate manually reviewed trip measurements. No bus access, vehicle commands, GPS, or raw frames."""
from dataclasses import dataclass
import math
from statistics import median

from openpilot.oniq.driver_style.reference import DriverReference, parse_reference


@dataclass(frozen=True)
class Observation:
  trip: str
  event: str
  manual: bool
  reviewed_road: bool
  continuous: bool
  kind: str
  seconds: float
  distance_m: float | None = None
  speed_kph: float | None = None
  offset_m: float | None = None

  def usable(self) -> bool:
    if not all(isinstance(s, str) and s.strip() for s in (self.trip, self.event, self.kind)):
      return False
    if not all(flag is True for flag in (self.manual, self.reviewed_road, self.continuous)):
      return False
    for value in (self.seconds, self.distance_m, self.speed_kph, self.offset_m):
      if value is not None and (type(value) not in (float, int) or not -1e7 < value < 1e7 or not math.isfinite(value)):
        return False
    if self.seconds is None or self.seconds <= 0:
      return False
    if self.kind == "follow":
      return (self.seconds >= 5 and self.speed_kph is not None and 18 <= self.speed_kph <= 180 and
              self.distance_m is not None and 0 < self.distance_m < 80)
    if self.kind == "coast":
      return 0.4 <= self.seconds <= 10
    if self.kind == "stop":
      return self.seconds <= 30 and self.distance_m is not None and 0 <= self.distance_m <= 10
    if self.kind == "straight":
      return self.seconds >= 3 and self.offset_m is not None and abs(self.offset_m) <= 1.
    return False


def reviewed(records: list[Observation]) -> list[Observation]:
  unique: dict[tuple[str, str], Observation] = {}
  for row in records:
    if not isinstance(row.trip, str) or not isinstance(row.event, str):
      raise ValueError("invalid observation identity")
    key = (row.trip, row.event)
    if key in unique and unique[key] != row:
      raise ValueError("conflicting observations for the same event")
    unique[key] = row
  return [r for r in unique.values() if r.usable()]


def fit(records: list[Observation]) -> DriverReference:
  """Independent events are equally weighted. No estimate from just one trip."""
  data = reviewed(records)

  def group(kind: str) -> list[Observation]:
    rows = [r for r in data if r.kind == kind]
    return rows if len({r.trip for r in rows}) >= 2 else []

  def typical(values: list[float]) -> float | None:
    return round(median(values), 3) if values else None

  follow, stops, coast, lanes = map(group, ("follow", "stop", "coast", "straight"))
  ref = DriverReference(
    trip_count=len({r.trip for r in follow + stops + coast + lanes}),
    follow_count=len(follow), stop_count=len(stops), coast_count=len(coast),
    lane_seconds=round(sum(r.seconds for r in lanes)),
    following_s=typical([r.distance_m * 3.6 / r.speed_kph for r in follow if r.distance_m is not None and r.speed_kph]),
    stop_s=typical([r.seconds for r in stops]),
    stop_cm=typical([100 * r.distance_m for r in stops if r.distance_m is not None]),
    coast_s=typical([r.seconds for r in coast]),
    offset_cm=typical([100 * r.offset_m for r in lanes if r.offset_m is not None]),
  )
  if parse_reference(ref.as_record()) is None:
    raise ValueError("insufficient independent manual road observations")
  return ref


def compare(ref: DriverReference, records: list[Observation]) -> dict[str, dict]:
  """Retrospective deviations, never a target for vehicle actuation. Positive = longer, farther or right of reference."""
  errors: dict[str, list[float]] = {}
  for r in reviewed(records):
    if r.kind == "follow" and r.distance_m is not None and r.speed_kph and ref.following_s is not None:
      errors.setdefault("headway_s", []).append(r.distance_m * 3.6 / r.speed_kph - ref.following_s)
    elif r.kind == "stop" and r.distance_m is not None and ref.stop_s is not None and ref.stop_cm is not None:
      errors.setdefault("stop_s", []).append(r.seconds - ref.stop_s)
      errors.setdefault("stop_cm", []).append(100 * r.distance_m - ref.stop_cm)
    elif r.kind == "coast" and ref.coast_s is not None:
      errors.setdefault("coast_s", []).append(r.seconds - ref.coast_s)
    elif r.kind == "straight" and r.offset_m is not None and ref.offset_cm is not None:
      errors.setdefault("offset_cm", []).append(100 * r.offset_m - ref.offset_cm)
  return {name: {"n": len(values), "median_delta": round(median(values), 3),
                 "median_abs_delta": round(median(map(abs, values)), 3)}
          for name, values in sorted(errors.items())}
