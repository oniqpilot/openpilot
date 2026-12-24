"""The next left/right turn of the guided route, for the driver's eyes only (oniqNavi.turnPreview, setting OniqNextTurn).

The same 0x4BF branch points as navi_turn.py, read by the same rules, with two differences. Both come from drives, see
"Turn preview" in README.md:
  - 30 degrees and more count as a turn (navi_turn.py: 45);
  - the distance is corrected. A point's place is fixed when it is announced, up to 2 km ahead, and lies further out than
    the navigation's own zero, the more so the earlier it came.

navi_turn.py stays as it is: the lane-change lever, the turn lamp and the blinker yield act on its nextTurn. Nothing that
controls the car may read turnPreview (tests/test_turn_preview.py).
"""
import math
from dataclasses import dataclass

from openpilot.oniq.navi.navi_turn import accepted_navigation_batch

SEGMENT, STUB, POSITION = 0x4B9, 0x4BF, 0x4B4
ROUTE_GUIDED = 1
BRANCH, ON_ROUTE = 0xA9, 8  # STUB_BRANCH_TYPE, STUB_ROAD_ATTR bit
LEFT, RIGHT = 1, 2  # as navi_turn.py
MIN_ANGLE, MAX_ANGLE = 30.0, 135.0  # degrees; beyond it is a U-turn
MAX_OFFSET = 2000
ORDINARY_ROADS = (0, 5)  # 0x4A3 LinkClass
SAME_POINT = 25.0  # m; a crossing of a divided road sends two points about 20 m apart
CONTRADICTION = 15.0  # m, as navi_turn.py
U_TURN_GAP = 60.0  # m, as navi_turn.py
PASSED = -20.0  # m; the turn is behind us
SETTLE_NS = 1_000_000_000  # neighbouring points come about 0.5 s apart
POSITION_TIMEOUT_NS = 1_000_000_000
ROUTE_TIMEOUT_NS = 600_000_000_000

# How far the announced place lies behind the navigation's zero: ZERO_M + PER_M x the distance it was announced at.
ZERO_M = 20.0
PER_M = 0.005


@dataclass(frozen=True)
class TurnPreview:
  side: int  # LEFT or RIGHT
  distance: float  # m to the navigation's zero, corrected
  raw_distance: float  # m to the place as announced
  angle: float  # degrees, + right
  announced_at: float  # m ahead when the point first came


@dataclass
class _Point:
  target: float
  side: int  # 0: neighbours contradict each other
  angle: float
  announced_at: float
  created: int


def corrected(raw_distance: float, announced_at: float) -> float:
  return raw_distance - ZERO_M - PER_M * announced_at


class TurnPreviewer:
  def __init__(self):
    self.seen = {SEGMENT: 0, STUB: 0}
    self.path: int | None = None
    self.route_time = self.reset_time = 0
    self.points: list[_Point] = []

  def _reset(self, timestamp: int, path: int | None = None) -> None:
    self.path, self.points, self.reset_time = path, [], timestamp

  def _packets(self, cp, now: int) -> list | None:
    """The new samples in receipt order, a segment before a stub of the same time; None when a burst cannot be aligned."""
    packets = []
    for address, key in ((SEGMENT, "BYTE_1"), (STUB, "STUB_OFFSET")):
      count = len(cp.vl_all.get(address, {}).get(key, ()))
      batch = list(accepted_navigation_batch(cp, address, key))
      if count and not batch:
        return None  # a route reset may be among them
      packets += [(t, address, values) for t, values in batch if t > self.seen[address]]
    packets.sort(key=lambda p: (p[0], p[1] != SEGMENT))
    for t, address, _ in packets:
      self.seen[address] = t
    return packets

  def _segment(self, timestamp: int, values: dict) -> None:
    raw = int.from_bytes(bytes(int(values[f"BYTE_{i + 1}"]) for i in range(8)), "little")
    if raw == 2 ** 64 - 1:
      return  # padding
    route, path = raw >> 22 & 3, raw >> 13 & 63
    guided = route == ROUTE_GUIDED and path not in (0, 63) and raw & 8191 != 8191
    if not guided or path != self.path:
      self._reset(timestamp, path if guided else None)
    self.route_time = timestamp

  def _stub(self, timestamp: int, values: dict, odometer: float) -> None:
    if timestamp <= self.reset_time or self.path is None or int(values["STUB_BRANCH_TYPE"]) != BRANCH or \
       int(values["STUB_SUB_PATH_FLAGS"]) != 0 or int(values["STUB_PATH_INDEX"]) != self.path:
      return
    if not int(values["STUB_ROAD_ATTR"]) & ON_ROUTE:
      self._reset(timestamp)
      return
    offset, angle = float(values["STUB_OFFSET"]), float(values["STUB_TURN_ANGLE"])
    if not (0 < offset <= MAX_OFFSET and MIN_ANGLE <= abs(angle) <= MAX_ANGLE):
      return
    point = _Point(odometer + offset, LEFT if angle < 0 else RIGHT, angle, offset, timestamp)
    for other in self.points:
      gap = abs(other.target - point.target)
      if gap < SAME_POINT and math.copysign(1, other.angle) == math.copysign(1, angle):
        return  # the first of the pair is where the turn starts
      if gap < CONTRADICTION or (gap < U_TURN_GAP and abs(other.angle + angle) > MAX_ANGLE):
        other.side = point.side = 0  # both sides at one place, or two sharp turns to one side: a U-turn
    self.points.append(point)
    self.points.sort(key=lambda p: p.target)
    del self.points[32:]

  def update(self, cp, odometer: float, *, hda_fresh: bool, link_class: int) -> TurnPreview | None:
    now = cp._last_update_nanos
    packets = self._packets(cp, now)
    if packets is None or not math.isfinite(odometer):
      self._reset(now)
      return None
    for timestamp, address, values in packets:
      if address == SEGMENT:
        self._segment(timestamp, values)
      else:
        self._stub(timestamp, values, odometer)
    if self.path is None or not 0 <= now - self.route_time <= ROUTE_TIMEOUT_NS:
      self._reset(now)
      return None
    self.points = [p for p in self.points if corrected(p.target - odometer, p.announced_at) > PASSED]

    position = cp.message_states[POSITION]
    stamp = position.timestamps[-1] if position.timestamps else 0
    live = hda_fresh and stamp > 0 and 0 <= now - stamp <= POSITION_TIMEOUT_NS and int(cp.vl[POSITION]["POS_OFFSET"]) != 8191
    if not live or link_class not in ORDINARY_ROADS or not self.points:
      return None
    point = self.points[0]
    if not point.side or now - point.created < SETTLE_NS:
      return None
    raw = point.target - odometer
    return TurnPreview(point.side, corrected(raw, point.announced_at), raw, point.angle, point.announced_at)
