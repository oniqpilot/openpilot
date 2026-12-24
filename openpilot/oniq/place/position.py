"""The car's own position, CAN 0x374 on bus 0: latitude and longitude in 1e-6 degrees, once a second. Receive only.

Ported from the 12.16 fork (opendbc hyundai/vehicle_gps.py), whose checks it keeps: three consistent samples before a
fix is valid, a fresh sample within 2.5 s, no jump the wheels cannot explain, no repeated point while the car drives.

What the value is (crossing study 2026-12-24, 547 log segments): it is snapped to the map's road. Two passes of the same
road agree within 0.25 m, one lane further over reads the same, so it names a place and never a lane. It is late by
0.85 s (median over 19 drives, 0.5 to 1.1 s): `ahead()` moves it forward by that and by what the car drove since.
"""
import math
from typing import NamedTuple

ADDRESS = 0x374
BUS = 0
TIMEOUT_S = 2.5
EARLY_S = 0.25          # a sample may be stamped this much after the model frame it is read with
LAG_S = 0.85
SAMPLES = 3            # consistent samples before a fix is valid
FROZEN_M = 15.0        # driven while the point stays the same
HEADING_MIN_MPS = 2.0
HEADING_MIN_M = 5.0
EARTH_M = 6371000.0


class Point(NamedTuple):
  latitude: float
  longitude: float


class Fix(NamedTuple):
  available: bool = False    # a frame has been seen
  valid: bool = False        # the checks passed; not a satellite fix flag
  point: Point | None = None
  sample_ns: int = 0
  heading: float | None = None  # rad, clockwise from north, from the last two points
  since_m: float = 0.0       # driven since the sample


def decode(dat: bytes) -> Point | None:
  """Only northern and eastern positions have been seen in logs; any other encoding is refused, not guessed."""
  if len(dat) != 8:
    return None
  p = Point(int.from_bytes(dat[:4], "little") * 1e-6, int.from_bytes(dat[4:], "little") * 1e-6)
  return p if 0 < p.latitude <= 85.05 and 0 < p.longitude <= 180 else None


def offset(a: Point, b: Point) -> tuple[float, float]:
  """b from a in metres: (north, east)."""
  north = math.radians(b.latitude - a.latitude) * EARTH_M
  return north, math.radians(b.longitude - a.longitude) * EARTH_M * math.cos(math.radians((a.latitude + b.latitude) / 2))


def moved(p: Point, heading: float, metres: float) -> Point:
  north, east = metres * math.cos(heading), metres * math.sin(heading)
  return Point(p.latitude + math.degrees(north / EARTH_M),
               p.longitude + math.degrees(east / (EARTH_M * math.cos(math.radians(p.latitude)))))


def turned(a: float, b: float) -> float:
  """Smallest angle between two headings, rad."""
  return abs((a - b + math.pi) % (2 * math.pi) - math.pi)


class VehiclePosition:
  def __init__(self) -> None:
    self.available = False
    self.last_ns: int | None = None
    self._lose()

  def _lose(self) -> None:
    self.point: Point | None = None
    self.sample_ns = 0
    self.runs = 0
    self.since_m = 0.0       # since the last sample
    self.same_m = 0.0        # since the point last changed
    self.heading: float | None = None

  def drive(self, now_ns: int, speed: float) -> None:
    """Forward speed (m/s) at now_ns. Call it for every motion sample, before the frames of that moment."""
    dt = (now_ns - self.last_ns) * 1e-9 if self.last_ns is not None else 0.0
    self.last_ns = now_ns
    if not math.isfinite(speed) or not 0 <= dt <= TIMEOUT_S:
      self._lose()
      return
    if speed < -0.5:
      self.heading = None    # backing up: the direction of travel is not where the car points
    self.since_m += abs(speed) * dt
    self.same_m += abs(speed) * dt

  def feed(self, dat: bytes, now_ns: int, speed: float) -> bool:
    """One frame. True when it was accepted as a sample."""
    self.available = True
    new = decode(dat)
    if new is None or not math.isfinite(speed):
      self._lose()
      return False
    dt = (now_ns - self.sample_ns) * 1e-9
    consistent, metres = False, 0.0
    if self.point is not None:
      north, east = offset(self.point, new)
      metres = math.hypot(north, east)
      consistent = 0.5 <= dt <= TIMEOUT_S and metres <= min(90 * dt, 15 + 2 * self.since_m)
      if not consistent:
        self.heading = None
      elif metres >= HEADING_MIN_M and speed >= HEADING_MIN_MPS:
        self.heading = math.atan2(east, north)
    self.runs = min(SAMPLES, self.runs + 1) if consistent else 1
    if self.point != new:
      self.same_m = 0.0
    self.point, self.sample_ns, self.since_m = new, now_ns, 0.0
    return True

  def fix(self, now_ns: int) -> Fix:
    fresh = self.point is not None and -EARLY_S <= (now_ns - self.sample_ns) * 1e-9 <= TIMEOUT_S
    valid = fresh and self.runs >= SAMPLES and self.same_m <= FROZEN_M
    return Fix(self.available, valid, self.point, self.sample_ns, self.heading if valid else None, self.since_m)

  def ahead(self, now_ns: int, speed: float) -> tuple[Point, float] | None:
    """Where the car is now, and its heading: the last point, moved on by the distance driven since and by the lag."""
    f = self.fix(now_ns)
    if not f.valid or f.point is None or f.heading is None:
      return None
    return moved(f.point, f.heading, f.since_m + LAG_S * max(speed, 0.0)), f.heading
