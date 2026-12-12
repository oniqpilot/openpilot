"""carState.bodyState from Ioniq 9 body frames.

Frames marked "rlog" are bus-0 payloads copied from route 0000000d--82604e0041 (2026-12-12, parked, the user working
locks, doors, tailgate and lamps); "synthesized" ones are a recorded frame with only the named byte changed, for states
that route did not record.
"""
import math

import pytest

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.body_state import BODY_FRAME_TIMEOUT_NS, BODY_STATE_CARS, REGISTERED, decode_body_state
from opendbc.car.hyundai.carstate import CarState
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from openpilot.common.params import Params

T0 = 1_000_000_000

# rlog, bus 0
LOCKED_411 = "5c62100000200000"          # seg 2 t=226.88: b2 0x10, b3 0x00
UNLOCKING_411 = "0b72101000200000"       # seg 2 t=232.45: b3.4 set first, ~30 ms before the others
UNLOCKED_411 = "6d82505000200000"        # seg 2 t=232.48
DRIVER_DOOR_411 = "68a2505100200000"     # seg 13 t=858.05: b3 0x51
REAR_LEFT_DOOR_411 = "6092505000201000"  # seg 17 t=1098.81: b6 0x10
REAR_RIGHT_DOOR_411 = "7082505000200001"  # seg 11 t=728.39: b7 0x01
PASSENGER_DOOR_411 = "6d82505004200000"  # synthesized: UNLOCKED_411 with b4.2 (PASSENGER_DOOR) set; the route has none
OPENING_170 = "9b553300000004004d0a000000000004"     # seg 10 t=712.70: b15 0x04 = a door or the tailgate open; not decoded
TAILGATE_CLOSED = "725142000e300006"     # seg 20 t=1289.97
TAILGATE_OPENED = "e50141010e500006"     # seg 19 t=1218.49
TAILGATE_MOVING = "3f7140014e500006"     # seg 19 t=1218.88: b4 0x4E while it travels, b5 already 0x50
TAILGATE_LOW_NIBBLE = "54a142000e310006"  # seg 2 t=226.46: b5 0x31 around a lock, still closed
LAMP_OFF = "c0a0120010400000"            # seg 10 t=652.95
LAMP_LOW = "c330120050410000"            # seg 2 t=226.76
LAMP_HIGH = "c330120050450000"           # synthesized: LAMP_LOW with b5 0x45 (user-verified value, not in the route)
WINDOWS_CLOSED = "3170000100303000"      # live frame read 2026-12-12 ~03:50 UTC
WINDOW_DRIVER_OPEN = "3170000101303000"  # synthesized: b4 0x01
WINDOWS_OTHER_THREE_OPEN = "3170000154303000"  # synthesized: b4 0x54, the three unmapped window bits
WINDOWS_ALL_BITS = "31700001ff303000"        # synthesized: b4 0xFF, only the four window bits are kept
SEAT_REAR = "1d01313230010000"           # seg 10 t=652.88: b7 0x00
SEAT_MID = "1a01313230010020"            # seg 3 t=279.76: b7 0x20 while the seat slid back from 0x28 to 0x0D


def ioniq9_params(candidate=CAR.HYUNDAI_IONIQ_9):
  Params().put_int("HyundaiCameraSCC", 1)
  Params().put_int("CanfdHDA2", 1)
  return CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, False)


@pytest.fixture
def parser():
  cp = CarState.get_can_parsers_canfd(None, ioniq9_params())[Bus.pt]
  # 0x411 is registered by carstate once seen (add_and_cache, unchanged); do the same here.
  cp._add_message("DOORS_SEATBELTS")
  return cp


def decode(cp) -> structs.CarState.BodyState:
  state = structs.CarState()
  decode_body_state(cp, state.bodyState)
  return state.bodyState


def feed(cp, t, *frames):
  cp.update([t, [(addr, bytes.fromhex(payload), cp.bus) for addr, payload in frames]])


def test_body_state_defaults_to_unknown():
  body = structs.CarState().bodyState
  assert body.locked == "unknown" and body.trunkOpen == "unknown" and body.frontLeftDoorOpen == "unknown"
  assert not body.windowsKnown and body.seatPosition == -1


def test_registration_is_ioniq9_only_and_never_part_of_can_validity():
  assert BODY_STATE_CARS == {CAR.HYUNDAI_IONIQ_9}
  cp = CarState.get_can_parsers_canfd(None, ioniq9_params())[Bus.pt]
  for name in REGISTERED:
    state = cp.message_states[cp.dbc.name_to_msg[name].address]
    assert state.ignore_alive and state.ignore_counter, name
  assert 0x170 not in cp.addresses  # any door OR tailgate, and later than 0x411 / 0x3A6: not read
  other = CarState.get_can_parsers_canfd(None, ioniq9_params(CAR.HYUNDAI_IONIQ_5))[Bus.pt]
  assert not any(other.dbc.name_to_msg[name].address in other.addresses for name in REGISTERED)


def test_carstate_decodes_only_for_the_ioniq9():
  Params().put("FingerPrints", repr(gen_empty_fingerprint()))
  assert CarState(ioniq9_params()).body_state_supported
  assert not CarState(ioniq9_params(CAR.HYUNDAI_IONIQ_5)).body_state_supported


def test_before_carstate_registers_0x411_the_lock_and_doors_read_unknown():
  # card registers DOORS_SEATBELTS only after controls_ready_count reaches 125; until then (or if it never does) the
  # decode must not raise on the missing name, and the other body messages still read.
  cp = CarState.get_can_parsers_canfd(None, ioniq9_params())[Bus.pt]
  assert 0x411 not in cp.addresses
  feed(cp, T0, (0x411, UNLOCKED_411), (0x3A6, TAILGATE_OPENED), (0x41A, LAMP_LOW))
  body = decode(cp)
  assert body.locked == "unknown" and body.frontLeftDoorOpen == "unknown" and body.rearRightDoorOpen == "unknown"
  assert body.trunkOpen == "yes" and body.lowBeam == "yes"


def test_a_parser_without_frames_leaves_everything_unknown(parser):
  feed(parser, T0)
  body = decode(parser)
  assert (body.locked, body.frontLeftDoorOpen, body.trunkOpen, body.lowBeam) == ("unknown",) * 4
  assert not body.windowsKnown and body.seatPosition == -1


@pytest.mark.parametrize(("payload", "locked"), [(LOCKED_411, "yes"), (UNLOCKING_411, "no"), (UNLOCKED_411, "no")])
def test_lock_state(parser, payload, locked):
  feed(parser, T0, (0x411, payload))
  assert decode(parser).locked == locked


@pytest.mark.parametrize(("payload", "doors"), [
  (UNLOCKED_411, ("no", "no", "no", "no")),
  (DRIVER_DOOR_411, ("yes", "no", "no", "no")),
  (PASSENGER_DOOR_411, ("no", "yes", "no", "no")),
  (REAR_LEFT_DOOR_411, ("no", "no", "yes", "no")),
  (REAR_RIGHT_DOOR_411, ("no", "no", "no", "yes")),
])
def test_per_door_state(parser, payload, doors):
  feed(parser, T0, (0x411, payload))
  body = decode(parser)
  assert (body.frontLeftDoorOpen, body.frontRightDoorOpen, body.rearLeftDoorOpen, body.rearRightDoorOpen) == doors


@pytest.mark.parametrize(("payload", "open_"), [
  (TAILGATE_CLOSED, "no"), (TAILGATE_OPENED, "yes"), (TAILGATE_MOVING, "yes"), (TAILGATE_LOW_NIBBLE, "no"),
  ("725142000e400006", "unknown"),  # an upper nibble never seen
])
def test_tailgate(parser, payload, open_):
  feed(parser, T0, (0x3A6, payload))
  assert decode(parser).trunkOpen == open_


@pytest.mark.parametrize(("payload", "low", "high"), [
  (LAMP_OFF, "no", "no"), (LAMP_LOW, "yes", "no"), (LAMP_HIGH, "yes", "yes"),
  ("c330120050420000", "unknown", "unknown"),  # a value never seen
])
def test_headlamps(parser, payload, low, high):
  feed(parser, T0, (0x41A, payload))
  body = decode(parser)
  assert (body.lowBeam, body.highBeam) == (low, high)


@pytest.mark.parametrize(("payload", "flags"), [
  (WINDOWS_CLOSED, 0), (WINDOW_DRIVER_OPEN, 0x01), (WINDOWS_OTHER_THREE_OPEN, 0x54), (WINDOWS_ALL_BITS, 0x55),
])
def test_windows(parser, payload, flags):
  feed(parser, T0, (0x442, payload))
  body = decode(parser)
  assert body.windowsKnown and body.windowOpenFlags == flags


@pytest.mark.parametrize(("payload", "position"), [(SEAT_REAR, 0.0), (SEAT_MID, 0x20 / 127)])
def test_seat(parser, payload, position):
  feed(parser, T0, (0x388, payload))
  assert math.isclose(decode(parser).seatPosition, position, rel_tol=1e-6)


def test_update_canfd_publishes_the_body_state():
  """The production path: card's parsers fed body frames, then CarState.update_canfd (not decode_body_state directly)."""
  Params().put("FingerPrints", repr(gen_empty_fingerprint()))
  CP = ioniq9_params()
  car_state = CarState(CP)
  parsers = CarState.get_can_parsers_canfd(None, CP)
  parsers[Bus.pt]._add_message("DOORS_SEATBELTS")  # carstate registers it once seen
  frames = [(0x411, PASSENGER_DOOR_411), (0x3A6, TAILGATE_OPENED), (0x41A, LAMP_HIGH), (0x442, WINDOWS_OTHER_THREE_OPEN),
            (0x388, SEAT_MID)]
  for cp in parsers.values():
    feed(cp, T0, *frames)
  body = car_state.update_canfd(parsers).bodyState
  assert (body.locked, body.frontLeftDoorOpen, body.frontRightDoorOpen, body.rearLeftDoorOpen, body.rearRightDoorOpen) == \
    ("no", "no", "yes", "no", "no")
  assert (body.trunkOpen, body.lowBeam, body.highBeam) == ("yes", "yes", "yes")
  assert body.windowsKnown and body.windowOpenFlags == 0x54
  assert math.isclose(body.seatPosition, 0x20 / 127, rel_tol=1e-6)

  other = ioniq9_params(CAR.HYUNDAI_IONIQ_5)
  other_parsers = CarState.get_can_parsers_canfd(None, other)
  for cp in other_parsers.values():
    feed(cp, T0, *frames)
  quiet = CarState(other).update_canfd(other_parsers).bodyState
  assert (quiet.locked, quiet.trunkOpen, quiet.lowBeam) == ("unknown",) * 3 and not quiet.windowsKnown


def test_a_stale_frame_reads_unknown(parser):
  feed(parser, T0, (0x411, LOCKED_411), (0x3A6, TAILGATE_OPENED), (0x41A, LAMP_LOW))
  # other traffic (0x170, not read) keeps the bus alive while the body frames stop
  feed(parser, T0 + BODY_FRAME_TIMEOUT_NS, (0x170, OPENING_170))
  body = decode(parser)
  assert (body.locked, body.trunkOpen, body.lowBeam) == ("yes", "yes", "yes")
  feed(parser, T0 + BODY_FRAME_TIMEOUT_NS + 1, (0x170, OPENING_170))
  body = decode(parser)
  assert (body.locked, body.trunkOpen, body.lowBeam) == ("unknown",) * 3


def test_a_silent_bus_reads_unknown(parser):
  feed(parser, T0, (0x411, LOCKED_411), (0x3A6, TAILGATE_OPENED))
  feed(parser, T0 + 600_000_000)  # nothing on the bus for longer than its timeout
  assert parser.bus_timeout
  body = decode(parser)
  assert (body.locked, body.trunkOpen) == ("unknown", "unknown")


def test_a_frame_of_another_length_is_not_read(parser):
  feed(parser, T0, (0x3A6, "1add750006000080ff0f00000000000000000000d0020000"))  # the 24-byte 0x3A6 seen on bus 1
  assert decode(parser).trunkOpen == "unknown"
