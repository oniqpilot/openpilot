"""Display-only body state of the Ioniq 9 from raw ECAN frames: locks, doors, tailgate, lamps, windows, seat, brake lamp.

A port of the 12.16 decoder (release b5f3039c, opendbc_repo/opendbc/car/hyundai/body_state.py, which filled
card body state in card) to raw bytes, so stock v1.0's opendbc and carState stay untouched: same messages, same
values, same rules. Bit positions are the 12.16 DBC's (dbc/generator/hyundai/hyundai_canfd.dbc: DOORS_SEATBELTS,
SEAT_POSITION_388, TAILGATE_3A6, HEADLAMP_41A, WINDOWS_442, BRAKE_LIGHT_412, TCS.BrakeLight).

Rules kept from 12.16:
  - only bus 0 (ECAN) and only the expected length: 0x3A6 is also a 24-byte frame on bus 1 and 0x442 a 32-byte
    corner-radar frame; panda TX echoes (src >= 128) are never read;
  - a frame older than its timeout says nothing: every field it carries reads unknown (None);
  - only the values seen on the car map to a state; anything else reads unknown.
Changed from 12.16: the headlamp byte is read bit by bit (12.16 matched three whole values and lost the hand-switched
low beam 0x01 and the off 0x00), and the AUTO bit is passed on.
Added here: the brake lamp inputs of the 12.16 carState.brakeLights, and four comfort candidates from one parked session
(2026-12-18, route 09) whose level meaning is not verified: they are passed on as raw values, never interpreted.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

ECAN = 0
TX_SRC = 128

# A frame older than this (5 periods of the 200 ms frames) no longer says anything (12.16 BODY_FRAME_TIMEOUT_NS).
FRAME_TIMEOUT_NS = 1_000_000_000
# 0x3F0 comes once a second: three periods.
SLOW_FRAME_TIMEOUT_NS = 3_000_000_000
# 0x412 STOP_LAMP: 12.16 carstate.py update_canfd read it with a 300 ms limit (fresh_values(..., 300_000_000)).
STOP_LAMP_TIMEOUT_NS = 300_000_000
# TCS is a 50 Hz frame: five periods.
TCS_TIMEOUT_NS = 100_000_000

DOORS = 0x411      # DOORS_SEATBELTS
SEAT = 0x388       # SEAT_POSITION_388
TAILGATE = 0x3A6   # TAILGATE_3A6
HEADLAMP = 0x41A   # HEADLAMP_41A
WINDOWS = 0x442    # WINDOWS_442
STOP_LAMP = 0x412  # BRAKE_LIGHT_412 (the DBC's STOP_LAMP 50|1 is not the lamp, see STOP_LAMP_LIT)
TCS = 0x175        # TCS
COMFORT = 0x429    # candidate: seat heat / vent (route 09)
WHEEL_HEAT = 0x3F0  # candidate: steering wheel heat (route 09)

# address -> (payload length on ECAN, timeout)
WATCHED: dict[int, tuple[int, int]] = {
  DOORS: (8, FRAME_TIMEOUT_NS),
  SEAT: (8, FRAME_TIMEOUT_NS),
  TAILGATE: (8, FRAME_TIMEOUT_NS),
  HEADLAMP: (8, FRAME_TIMEOUT_NS),
  WINDOWS: (8, FRAME_TIMEOUT_NS),
  STOP_LAMP: (8, STOP_LAMP_TIMEOUT_NS),
  TCS: (24, TCS_TIMEOUT_NS),
  COMFORT: (8, FRAME_TIMEOUT_NS),
  WHEEL_HEAT: (32, SLOW_FRAME_TIMEOUT_NS),
}

# 0x3A6 byte 5's upper nibble: 3 closed, 5 open (the low nibble flips on its own, e.g. 0x31 while locking; byte 4 moves
# through 0x4E / 0x36 / 0x46 while the tailgate travels, with byte 5 already 0x50)
TAILGATE_CLOSED = 0x3
TAILGATE_OPEN = 0x5
# 0x412 bits 42 and 43: both 1 with the brake lamps lit, both 0 otherwise (28,758 frames of 7 days, 2026-12-13 to 12-23:
# they never differ, 99.6 % lit with the pedal down, 99.8 % with TCS.BrakeLight, 0.2 % with neither while speeding up).
# Bit 50, which 12.16 read, never came on in any of them.
STOP_LAMP_LIT = 0x3
STOP_LAMP_DARK = 0x0
# 0x41A byte 5 is a bit field (logs 2026-12-12/13/17/18 show 0x00, 0x01, 0x40, 0x41, 0x45): bit 0 low beam, bit 2 high
# beam, bit 6 the lamp stalk on AUTO. 0x01 is a low beam switched on by hand (12-17 night), 0x00 the stalk off or on the
# position lamps (12-13). 12.16 read only 0x40 / 0x41 / 0x45, so those two read unknown there. Any bit outside these
# three has never been seen: the whole field then reads unknown.
HEADLAMP_LOW_BIT = 0x01
HEADLAMP_HIGH_BIT = 0x04
HEADLAMP_AUTO_BIT = 0x40
HEADLAMP_KNOWN_BITS = HEADLAMP_LOW_BIT | HEADLAMP_HIGH_BIT | HEADLAMP_AUTO_BIT
# 0x01 driver (verified); 0x04 / 0x10 / 0x40 FR / RL / RR in the order the 2026-12-12 signal run
# opened them, not yet checked one window at a time. No other bit was ever set in byte 4.
WINDOW_FLAG_MASK = 0x55
SEAT_SLIDE_MAX = 127

FIELDS = ("locked", "doorFrontLeft", "doorFrontRight", "doorRearLeft", "doorRearRight", "tailgate",
          "headlampLow", "headlampHigh", "headlampAuto", "windowFlags", "driverSeatSlide", "brakeLamp",
          "driverSeatHeatRaw", "driverSeatVentRaw", "passengerSeatHeatRaw", "steeringWheelHeatRaw")


def _bit(data: bytes, start: int) -> bool:
  """A one-bit DBC signal at [start]: byte start // 8, bit start % 8 (the same for either byte order)."""
  return bool(data[start // 8] >> (start % 8) & 1)


def _bits2(data: bytes, byte: int, shift: int) -> int:
  return data[byte] >> shift & 0x3


@dataclass(frozen=True)
class BodyReading:
  """Every field None while unknown."""
  locked: bool | None = None
  doorFrontLeft: bool | None = None
  doorFrontRight: bool | None = None
  doorRearLeft: bool | None = None
  doorRearRight: bool | None = None
  tailgate: bool | None = None
  headlampLow: bool | None = None
  headlampHigh: bool | None = None
  headlampAuto: bool | None = None
  windowFlags: int | None = None
  driverSeatSlide: float | None = None
  brakeLamp: bool | None = None
  driverSeatHeatRaw: int | None = None
  driverSeatVentRaw: int | None = None
  passengerSeatHeatRaw: int | None = None
  steeringWheelHeatRaw: int | None = None


class BodyDecoder:
  """Keeps the newest ECAN frame of each watched address; state(now_ns) decodes the fresh ones."""

  def __init__(self) -> None:
    self.frames: dict[int, tuple[bytes, int]] = {}  # address -> (payload, log time ns)

  def feed(self, frames: Iterable[Any], log_ns: int) -> None:
    """One `can` event's frames (address, src, dat), logged at [log_ns]."""
    watched = WATCHED
    for frame in frames:
      spec = watched.get(frame.address)
      if spec is None or frame.src != ECAN:
        continue
      data = bytes(frame.dat)
      if len(data) == spec[0]:
        self.frames[frame.address] = (data, log_ns)

  def _fresh(self, address: int, now_ns: int) -> bytes | None:
    kept = self.frames.get(address)
    if kept is None:
      return None
    data, log_ns = kept
    return data if 0 <= now_ns - log_ns <= WATCHED[address][1] else None

  def state(self, now_ns: int) -> BodyReading:
    out: dict[str, Any] = {}

    doors = self._fresh(DOORS, now_ns)
    if doors is not None:
      # Locked only while all three read 0. Unlocking sets b3.4 about 30 ms before the other two, and a driver-only
      # unlock may leave them mixed: any 1 is "not locked".
      out["locked"] = not (_bit(doors, 22) or _bit(doors, 28) or _bit(doors, 30))  # UNLOCKED_1 / _2 / _3
      out["doorFrontLeft"] = _bit(doors, 24)    # DRIVER_DOOR
      out["doorFrontRight"] = _bit(doors, 34)   # PASSENGER_DOOR
      out["doorRearLeft"] = _bit(doors, 52)     # DRIVER_REAR_DOOR
      out["doorRearRight"] = _bit(doors, 56)    # PASSENGER_REAR_DOOR

    tailgate = self._fresh(TAILGATE, now_ns)
    if tailgate is not None:
      state = tailgate[5] >> 4  # TAILGATE_STATE: 44|4 little endian
      out["tailgate"] = True if state == TAILGATE_OPEN else False if state == TAILGATE_CLOSED else None

    lamp = self._fresh(HEADLAMP, now_ns)
    if lamp is not None and lamp[5] & ~HEADLAMP_KNOWN_BITS == 0:  # HEADLAMP_STATE: 40|8
      out["headlampLow"] = bool(lamp[5] & HEADLAMP_LOW_BIT)
      out["headlampHigh"] = bool(lamp[5] & HEADLAMP_HIGH_BIT)
      out["headlampAuto"] = bool(lamp[5] & HEADLAMP_AUTO_BIT)

    windows = self._fresh(WINDOWS, now_ns)
    if windows is not None:
      out["windowFlags"] = windows[4] & WINDOW_FLAG_MASK  # WINDOW_OPEN_FLAGS: 32|8

    seat = self._fresh(SEAT, now_ns)
    if seat is not None:
      out["driverSeatSlide"] = min(max((seat[7] & 0x7F) / SEAT_SLIDE_MAX, 0.0), 1.0)  # DRIVER_SEAT_SLIDE: 56|7

    # 12.16 carState.brakeLights = brakePressed or TCS.BrakeLight == 1 or 0x412 STOP_LAMP or aEgo < -0.5
    # (carstate.py update_canfd). The two lamp inputs are here; the bridge adapter adds the other two from carState.
    tcs, stop = self._fresh(TCS, now_ns), self._fresh(STOP_LAMP, now_ns)
    lamp_bits = _bits2(stop, 5, 2) if stop is not None else None
    lamps = [x for x in (_bits2(tcs, 9, 2) == 1 if tcs is not None else None,  # BrakeLight: 74|2
                         {STOP_LAMP_LIT: True, STOP_LAMP_DARK: False}.get(lamp_bits)) if x is not None]
    if lamps:
      out["brakeLamp"] = any(lamps)

    comfort = self._fresh(COMFORT, now_ns)
    if comfort is not None:
      out["driverSeatHeatRaw"] = _bits2(comfort, 5, 0)
      out["driverSeatVentRaw"] = _bits2(comfort, 5, 2)
      out["passengerSeatHeatRaw"] = _bits2(comfort, 3, 2)
    wheel = self._fresh(WHEEL_HEAT, now_ns)
    if wheel is not None:
      out["steeringWheelHeatRaw"] = _bits2(wheel, 3, 4)

    return BodyReading(**out)
