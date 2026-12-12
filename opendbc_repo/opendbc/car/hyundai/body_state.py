"""Display-only body state from Hyundai CAN-FD body frames: locks, doors, tailgate, headlamps, windows, driver seat.

The bytes were mapped on one Ioniq 9 (2026-12-12, user-verified live, bus 0 = ECAN), so only the cars in BODY_STATE_CARS
decode them; every other car leaves carState.bodyState at its capnp default (all unknown). The messages are registered
with an unknown rate (math.nan: ignore_alive) and no counter or checksum check, so a missing or odd frame can never
affect canValid. Only the values seen on the car map to a state; anything else reads as unknown.
"""
import math

from opendbc.can import CANParser
from opendbc.car import structs
from opendbc.car.hyundai.values import CAR

BodyState = structs.CarState.BodyState

BODY_STATE_CARS = frozenset({CAR.HYUNDAI_IONIQ_9})

# A frame older than this (5 periods of the 200 ms frames) no longer says anything.
BODY_FRAME_TIMEOUT_NS = 1_000_000_000

DOORS_MSG = "DOORS_SEATBELTS"  # 0x411, already registered by carstate once seen (add_and_cache); read here when it is
# 0x170 (BODY_OPENINGS_170 in the DBC) is not read: its flag is any door OR the tailgate, and on the Ioniq 9 it changed
# 30-90 ms after 0x411 / 0x3A6 every time (rlog 2026-12-12), so it adds nothing but 50 parses a second.
SEAT_MSG = "SEAT_POSITION_388"
TAILGATE_MSG = "TAILGATE_3A6"
HEADLAMP_MSG = "HEADLAMP_41A"
WINDOWS_MSG = "WINDOWS_442"
# name -> payload length on the ECAN bus (0x3A6 is a 24-byte frame on another bus, 0x442 a 32-byte corner-radar frame
# in another DBC: the length check keeps them apart)
REGISTERED = {SEAT_MSG: 8, TAILGATE_MSG: 8, HEADLAMP_MSG: 8, WINDOWS_MSG: 8}
DOORS_LEN = 8

# 0x3A6 byte 5's upper nibble: 3 closed, 5 open (the low nibble flips on its own, e.g. 0x31 while locking; byte 4 moves
# through 0x4E / 0x36 / 0x46 while the tailgate travels, with byte 5 already 0x50)
TAILGATE_CLOSED = 0x3
TAILGATE_OPEN = 0x5
HEADLAMP_OFF = 0x40
HEADLAMP_LOW = 0x41
HEADLAMP_HIGH = 0x45
WINDOW_FLAG_MASK = 0x55  # 0x01 driver; 0x04 / 0x10 / 0x40 the other three, unmapped
SEAT_SLIDE_MAX = 127


def body_state_supported(CP) -> bool:
  return CP.carFingerprint in BODY_STATE_CARS


def register_body_messages(parser: CANParser) -> None:
  for name in REGISTERED:
    if name not in parser.vl:
      parser._add_message(name, math.nan, ignore_counter=True)


def _fresh(cp: CANParser, name: str, length: int) -> dict | None:
  """The message's values while its newest frame is fresh and the expected length, else None."""
  timestamps = cp.ts_nanos.get(name)
  if not timestamps:
    return None
  msg = cp.dbc.name_to_msg.get(name)
  if msg is None or len(cp.dat.get(msg.address, b"")) != length:
    return None
  timestamp = max(timestamps.values())
  # _last_update_nanos advances even while the bus is silent, so a stopped message goes stale here.
  if timestamp <= 0 or not 0 <= cp._last_update_nanos - timestamp <= BODY_FRAME_TIMEOUT_NS:
    return None
  return cp.vl[name]


def _flag(value: bool | None):
  return "unknown" if value is None else ("yes" if value else "no")


def decode_body_state(cp: CANParser, out) -> None:
  """Fill carState.bodyState ([out]) from the ECAN parser [cp]; fields without a fresh frame stay unknown."""
  if cp.bus_timeout:  # read once: it walks every message state of the parser
    return
  doors = _fresh(cp, DOORS_MSG, DOORS_LEN)
  if doors is not None:
    # Locked only while all three read 0. Unlocking sets b3.4 about 30 ms before the other two, and a driver-only unlock
    # may leave them mixed: any 1 is "not locked".
    out.locked = _flag(not (doors["UNLOCKED_1"] or doors["UNLOCKED_2"] or doors["UNLOCKED_3"]))
    out.frontLeftDoorOpen = _flag(bool(doors["DRIVER_DOOR"]))
    out.frontRightDoorOpen = _flag(bool(doors["PASSENGER_DOOR"]))
    out.rearLeftDoorOpen = _flag(bool(doors["DRIVER_REAR_DOOR"]))
    out.rearRightDoorOpen = _flag(bool(doors["PASSENGER_REAR_DOOR"]))

  tailgate = _fresh(cp, TAILGATE_MSG, REGISTERED[TAILGATE_MSG])
  if tailgate is not None:
    state = int(tailgate["TAILGATE_STATE"])
    out.trunkOpen = _flag(True if state == TAILGATE_OPEN else False if state == TAILGATE_CLOSED else None)

  lamp = _fresh(cp, HEADLAMP_MSG, REGISTERED[HEADLAMP_MSG])
  if lamp is not None:
    state = int(lamp["HEADLAMP_STATE"])
    if state in (HEADLAMP_OFF, HEADLAMP_LOW, HEADLAMP_HIGH):
      out.lowBeam = _flag(state != HEADLAMP_OFF)  # the high beam (0x45) keeps the low-beam bit set
      out.highBeam = _flag(state == HEADLAMP_HIGH)

  windows = _fresh(cp, WINDOWS_MSG, REGISTERED[WINDOWS_MSG])
  if windows is not None:
    out.windowsKnown = True
    out.windowOpenFlags = int(windows["WINDOW_OPEN_FLAGS"]) & WINDOW_FLAG_MASK

  seat = _fresh(cp, SEAT_MSG, REGISTERED[SEAT_MSG])
  if seat is not None:
    out.seatPosition = min(max(int(seat["DRIVER_SEAT_SLIDE"]) / SEAT_SLIDE_MAX, 0.0), 1.0)
