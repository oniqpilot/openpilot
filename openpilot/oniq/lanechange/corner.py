"""Ioniq 9 corner-radar objects from raw CAN for the lane-change gate (side.py). Read only: nothing is asked of the radar.

The car sends 20 object slots, 0x235-0x248 on bus 1, every 30 ms whether or not they hold an object. Bit positions were read from
our logs of 2026-12-19..23. x = 0 means alongside or behind: there is no distance behind us.
"""
from openpilot.cereal import custom

CORNER_BUS = 1
FIRST, SLOTS = 0x235, 20
LAST = FIRST + SLOTS - 1
MAX_X, MAX_Y = 100., 12.  # m; further away than any lane change needs


def parse_corner(dat: bytes) -> tuple[float, float, float] | None:
  """(x ahead, y to the left, speed relative to us), None for an empty slot"""
  word = int.from_bytes(dat, "little")
  if not (word >> 24) & 0x7F:
    return None
  x = ((word >> 64) & 0x1FFF) * 0.05
  y = ((word >> 78) & 0xFFF) * 0.05 - 102.4
  v_rel = ((word >> 91) & 0xFFF) * 0.05 - 100.
  return (x, y, v_rel) if x < MAX_X and abs(y) < MAX_Y else None


class CornerReader:
  def __init__(self):
    self.state = custom.OniqSide.new_message()
    self._slots: dict[int, tuple[int, tuple[float, float, float] | None]] = {}

  def observe(self, can_list) -> bool:
    """True when a new list is complete. sampleNs is its oldest slot, so a single silent slot makes the list old."""
    complete = False
    for ns, frames in can_list:
      for addr, dat, src in frames:
        if src == CORNER_BUS and FIRST <= addr <= LAST and len(dat) == 32:
          self._slots[addr] = (ns, parse_corner(dat))
          complete |= addr == LAST
    if not complete or len(self._slots) < SLOTS:
      return False
    self.state = custom.OniqSide.new_message()
    self.state.sampleNs = min(ns for ns, _ in self._slots.values())
    self.state.objects = [{"x": o[0], "y": o[1], "vRel": o[2]} for _, o in self._slots.values() if o is not None]
    return True
