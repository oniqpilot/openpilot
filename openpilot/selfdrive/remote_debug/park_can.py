"""Passive Hyundai CAN-FD Park candidate for exact harness/ECAN bench qualification."""
from collections.abc import Iterable
from dataclasses import dataclass

from openpilot.common.vehicle_parked import CAR_STATE_MAX_AGE_NS, parked
from openpilot.selfdrive.remote_debug.vehicle_gate import Signal

WHEEL_SIGNALS = tuple(f"WHEEL_SPEED_{wheel}" for wheel in range(1, 5))
DIRECTION_SIGNALS = ("MOVING_FORWARD", "MOVING_BACKWARD", "MOVING_FORWARD2", "MOVING_BACKWARD2")
MAX_FRAMES_PER_BATCH = 256


@dataclass(frozen=True, slots=True)
class ParkCanProfile:
  """Bench-selected bus and gear message. Select out of band on the local device."""
  bus: int
  gear_message: str


class ParkCanDecoder:
  """Require independent checked gear and wheel frames, including rolling counters."""

  def __init__(self, profile: ParkCanProfile):
    from opendbc.can.parser import CANDefine, CANParser

    if profile.bus not in (0, 1, 2, 4, 5, 6) or profile.gear_message not in ("ACCELERATOR", "GEAR"):
      raise ValueError("unsupported Park CAN profile")
    self._bus = profile.bus
    self._parser = CANParser("hyundai_canfd_generated", [(profile.gear_message, 0), ("WHEEL_SPEEDS", 0)], profile.bus)
    self._gear_addr = self._parser.dbc.name_to_msg[profile.gear_message].address
    self._park_values = CANDefine("hyundai_canfd_generated").dv[profile.gear_message]["GEAR"]
    self._sizes = {address: self._parser.dbc.addr_to_msg[address].size for address in self._parser.addresses}
    self.reset()

  def reset(self) -> None:
    self._counters: dict[int, tuple[int, int]] = {}
    self._signals: dict[int, Signal] = {}

  def decode(self, stamp_ns: int, frames: Iterable[tuple[int, bytes, int]]) -> Signal | None:
    unsafe = False
    for count, (address, data, bus) in enumerate(frames, 1):
      if count > MAX_FRAMES_PER_BATCH:
        self.reset()
        return None
      if bus != self._bus or address not in self._sizes:
        continue
      if len(data) != self._sizes[address] or address not in self._parser.update([(stamp_ns, [(address, data, bus)])]):
        self.reset()
        return None

      values = self._parser.vl[address]
      counter = int(values["COUNTER"])
      previous = self._counters.get(address)
      self._counters[address] = (counter, stamp_ns)
      if previous is None or not 0 <= stamp_ns - previous[1] < CAR_STATE_MAX_AGE_NS or counter != (previous[0] + 1) % 256:
        # Restart qualification for both streams after a gap or duplicate.
        self._signals.pop(address, None)
        if previous is not None:
          self._signals.clear()
        unsafe = True
        continue

      if address == self._gear_addr:
        in_park = parked(True, 0., "park" if self._park_values.get(int(values["GEAR"])) == "P" else None)
      else:
        in_park = all(values[name] == 0 for name in (*WHEEL_SIGNALS, *DIRECTION_SIGNALS))
      unsafe |= not in_park
      self._signals[address] = Signal(in_park, stamp_ns, CAR_STATE_MAX_AGE_NS)

    if unsafe:
      return Signal(False, stamp_ns, CAR_STATE_MAX_AGE_NS)
    if len(self._signals) != len(self._sizes):
      return None
    oldest = min(signal.stamp_ns for signal in self._signals.values())
    return Signal(all(signal.value for signal in self._signals.values()), oldest, CAR_STATE_MAX_AGE_NS)
