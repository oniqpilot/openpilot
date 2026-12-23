"""oniq/body decoder: the 12.16 card body state rules on raw frames.

Frames marked "rlog" are bus-0 payloads copied from the 12.16 decoder's tests (release b5f3039c,
opendbc_repo/opendbc/car/hyundai/tests/test_body_state.py: route 0000000d--82604e0041, 2026-12-12, parked, the user
working locks, doors, tailgate and lamps); "log" ones are bus-0 frames from the mgroot logs named beside them
(scanned in .work/artifacts/hioniq-window-lamps/logscan); "synthesized" ones are a recorded frame with only the named
byte changed.
The comfort candidates are synthesized from the route 09 bit changes (2026-12-18, .work/artifacts/body-experiment-1218).
"""
import unittest
from types import SimpleNamespace

from openpilot.oniq.body.decode import (COMFORT, DOORS, FRAME_TIMEOUT_NS, HEADLAMP, SEAT, STOP_LAMP, TAILGATE, TCS,
                                        WHEEL_HEAT, WINDOWS, BodyDecoder, BodyReading)

T0 = 10_000_000_000

LOCKED_411 = "5c62100000200000"          # rlog seg 2 t=226.88
UNLOCKING_411 = "0b72101000200000"       # rlog seg 2 t=232.45: b3.4 set first, ~30 ms before the others
UNLOCKED_411 = "6d82505000200000"        # rlog seg 2 t=232.48
DRIVER_DOOR_411 = "68a2505100200000"     # rlog seg 13 t=858.05: b3 0x51
REAR_LEFT_DOOR_411 = "6092505000201000"  # rlog seg 17 t=1098.81: b6 0x10
REAR_RIGHT_DOOR_411 = "7082505000200001"  # rlog seg 11 t=728.39: b7 0x01
PASSENGER_DOOR_411 = "8202505004200000"  # log 2026-12-17 00000000--a9f709fbab--1 t=109.46: b4.2
TAILGATE_CLOSED = "725142000e300006"     # rlog seg 20 t=1289.97
TAILGATE_OPENED = "e50141010e500006"     # rlog seg 19 t=1218.49
TAILGATE_MOVING = "3f7140014e500006"     # rlog seg 19 t=1218.88
TAILGATE_LOW_NIBBLE = "54a142000e310006"  # rlog seg 2 t=226.46: b5 0x31 around a lock, still closed
TAILGATE_ODD = "725142000e700006"        # synthesized: upper nibble 7, never seen
LAMP_OFF = "c0a0120010400000"            # rlog seg 10 t=652.95: AUTO, off
LAMP_LOW = "c330120050410000"            # rlog seg 2 t=226.76: AUTO, low beam
LAMP_HIGH = "9f90120010450000"           # log 2026-12-12 0000000c--41cf34b87c--38 t=2334.80: AUTO, high beam
LAMP_MANUAL_LOW = "a330120050010000"     # log 2026-12-17 00000003--1e855c59bf--10 t=601.02: night, low beam, stalk not on AUTO
LAMP_STALK_OFF = "9520120050000000"      # log 2026-12-13 00000011--503cfbbecf--1 t=76.79: stalk not on AUTO, lamps off
LAMP_POSITION = "5690120050001000"       # log 2026-12-17 00000004--f538553177--0 t=48.00: b6 0x10 (position lamps?), b5 0x00
LAMP_B6_04 = "4fb0120050410400"          # log 2026-12-17 00000002--a6c937b61a--0 t=58.24: b6 0x04 beside AUTO + low (not high)
LAMP_ODD = "c330120050420000"            # synthesized: b5 0x42, never seen
LAMP_ODD_HIGH_BIT = "c330120050c10000"   # synthesized: b5 0xC1, bit 7 never seen
WINDOWS_CLOSED = "3170000100303000"      # live frame 2026-12-12
WINDOW_DRIVER_OPEN = "0580000101303000"  # log 2026-12-12 0000000c--41cf34b87c--10 t=601.24: b4 0x01
WINDOW_04 = "d680000104303000"           # log 2026-12-12 0000000c--41cf34b87c--32 t=1949.03: b4 0x04
WINDOW_10 = "6bb0000110303000"           # log 2026-12-12 0000000c--41cf34b87c--36 t=2206.06: b4 0x10
WINDOW_40 = "c220000140303000"           # log 2026-12-12 0000000c--41cf34b87c--40 t=2418.69: b4 0x40
WINDOWS_45 = "df80000145303000"          # log 2026-12-13 00000011--503cfbbecf--16 t=976.87: three at once
WINDOWS_ALL_BITS = "31700001ff303000"    # synthesized: b4 0xFF, only the four window bits are kept
SEAT_REAR = "1d01313230010000"           # rlog seg 10 t=652.88: b7 0x00
SEAT_MID = "1a01313230010020"            # rlog seg 3 t=279.76: b7 0x20
STOP_LAMP_OFF = "aa50140000000000"       # recorded, pedal up
STOP_LAMP_ON = "6ad01400140c0000"        # recorded, pedal down: bits 42 and 43
STOP_LAMP_BIT_50 = "aa50140000000400"    # synthesized: the 12.16 bit, never seen lit on the car
STOP_LAMP_ONE_BIT = "aa50140000040000"   # synthesized: bit 42 alone, never seen
TCS_IDLE = "00" * 24
TCS_BRAKE_LIGHT = "00" * 9 + "04" + "00" * 14  # synthesized: b9 bits 2-3 = 1 (BrakeLight 74|2)
TCS_BRAKE_LIGHT_2 = "00" * 9 + "08" + "00" * 14  # synthesized: value 2, not the 12.16 "== 1"
COMFORT_IDLE = "0000000000000000"        # synthesized
COMFORT_SET = "0000000c00070000"         # synthesized: b3 bits 2-3 = 3, b5 bits 0-1 = 3 and bits 2-3 = 1
WHEEL_IDLE = "00" * 32
WHEEL_SET = "000000" + "20" + "00" * 28  # synthesized: b3 bits 4-5 = 2


def frame(address, payload, src=0):
  return SimpleNamespace(address=address, src=src, dat=bytes.fromhex(payload))


def decode(*frames, at=T0, now=None):
  d = BodyDecoder()
  d.feed([frame(*f) for f in frames], at)
  return d.state(at if now is None else now)


class TestBodyDecoder(unittest.TestCase):
  def test_nothing_seen_is_all_unknown(self):
    self.assertEqual(BodyDecoder().state(T0), BodyReading())

  def test_lock_states(self):
    self.assertTrue(decode((DOORS, LOCKED_411)).locked)
    self.assertFalse(decode((DOORS, UNLOCKING_411)).locked)  # one bit is enough: "not locked"
    self.assertFalse(decode((DOORS, UNLOCKED_411)).locked)

  def test_each_door(self):
    cases = {DRIVER_DOOR_411: "doorFrontLeft", PASSENGER_DOOR_411: "doorFrontRight",
             REAR_LEFT_DOOR_411: "doorRearLeft", REAR_RIGHT_DOOR_411: "doorRearRight"}
    doors = ("doorFrontLeft", "doorFrontRight", "doorRearLeft", "doorRearRight")
    for payload, which in cases.items():
      with self.subTest(which):
        state = decode((DOORS, payload))
        for door in doors:
          self.assertEqual(getattr(state, door), door == which)

  def test_tailgate(self):
    self.assertFalse(decode((TAILGATE, TAILGATE_CLOSED)).tailgate)
    self.assertTrue(decode((TAILGATE, TAILGATE_OPENED)).tailgate)
    self.assertTrue(decode((TAILGATE, TAILGATE_MOVING)).tailgate)
    self.assertFalse(decode((TAILGATE, TAILGATE_LOW_NIBBLE)).tailgate)
    self.assertIsNone(decode((TAILGATE, TAILGATE_ODD)).tailgate)

  def test_lamps_are_bits(self):
    # (low, high, AUTO); 12.16 read LAMP_MANUAL_LOW, LAMP_STALK_OFF and LAMP_POSITION as unknown
    for payload, want in ((LAMP_OFF, (False, False, True)), (LAMP_LOW, (True, False, True)),
                          (LAMP_HIGH, (True, True, True)), (LAMP_MANUAL_LOW, (True, False, False)),
                          (LAMP_STALK_OFF, (False, False, False)), (LAMP_POSITION, (False, False, False)),
                          (LAMP_B6_04, (True, False, True)),
                          (LAMP_ODD, (None, None, None)), (LAMP_ODD_HIGH_BIT, (None, None, None))):
      with self.subTest(payload):
        state = decode((HEADLAMP, payload))
        self.assertEqual((state.headlampLow, state.headlampHigh, state.headlampAuto), want)

  def test_windows_keep_four_bits(self):
    for payload, want in ((WINDOWS_CLOSED, 0), (WINDOW_DRIVER_OPEN, 0x01), (WINDOW_04, 0x04), (WINDOW_10, 0x10),
                          (WINDOW_40, 0x40), (WINDOWS_45, 0x45), (WINDOWS_ALL_BITS, 0x55)):
      with self.subTest(payload):
        self.assertEqual(decode((WINDOWS, payload)).windowFlags, want)

  def test_seat(self):
    self.assertEqual(decode((SEAT, SEAT_REAR)).driverSeatSlide, 0.0)
    self.assertAlmostEqual(decode((SEAT, SEAT_MID)).driverSeatSlide, 0x20 / 127)

  def test_brake_lamp(self):
    self.assertIsNone(decode().brakeLamp)
    self.assertFalse(decode((TCS, TCS_IDLE)).brakeLamp)
    self.assertTrue(decode((TCS, TCS_BRAKE_LIGHT)).brakeLamp)
    self.assertFalse(decode((TCS, TCS_BRAKE_LIGHT_2)).brakeLamp)  # 12.16: BrakeLight == 1
    self.assertTrue(decode((TCS, TCS_IDLE), (STOP_LAMP, STOP_LAMP_ON)).brakeLamp)
    self.assertTrue(decode((STOP_LAMP, STOP_LAMP_ON)).brakeLamp)
    self.assertIs(decode((STOP_LAMP, STOP_LAMP_OFF)).brakeLamp, False)
    self.assertIs(decode((STOP_LAMP, STOP_LAMP_BIT_50)).brakeLamp, False)
    self.assertIsNone(decode((STOP_LAMP, STOP_LAMP_ONE_BIT)).brakeLamp)
    self.assertFalse(decode((TCS, TCS_IDLE), (STOP_LAMP, STOP_LAMP_ONE_BIT)).brakeLamp)

  def test_comfort_candidates_are_raw(self):
    state = decode((COMFORT, COMFORT_SET), (WHEEL_HEAT, WHEEL_SET))
    self.assertEqual((state.driverSeatHeatRaw, state.driverSeatVentRaw, state.passengerSeatHeatRaw,
                      state.steeringWheelHeatRaw), (3, 1, 3, 2))
    state = decode((COMFORT, COMFORT_IDLE), (WHEEL_HEAT, WHEEL_IDLE))
    self.assertEqual((state.driverSeatHeatRaw, state.steeringWheelHeatRaw), (0, 0))

  def test_only_bus0_and_exact_length(self):
    self.assertIsNone(decode((DOORS, LOCKED_411, 1)).locked)
    self.assertIsNone(decode((DOORS, LOCKED_411, 128)).locked)  # a panda TX echo
    self.assertIsNone(decode((TAILGATE, TAILGATE_OPENED + "00" * 16)).tailgate)  # the 24-byte 0x3A6 of another bus
    self.assertIsNone(decode((WINDOWS, WINDOW_DRIVER_OPEN + "00" * 24)).windowFlags)  # 32-byte corner radar
    self.assertIsNone(decode((WHEEL_HEAT, "00" * 8)).steeringWheelHeatRaw)

  def test_a_lower_bus_copy_never_overrides(self):
    d = BodyDecoder()
    d.feed([frame(DOORS, LOCKED_411, 0), frame(DOORS, UNLOCKED_411, 2)], T0)
    self.assertTrue(d.state(T0).locked)

  def test_stale_frames_read_unknown(self):
    self.assertTrue(decode((DOORS, LOCKED_411), now=T0 + FRAME_TIMEOUT_NS).locked)
    self.assertIsNone(decode((DOORS, LOCKED_411), now=T0 + FRAME_TIMEOUT_NS + 1).locked)
    self.assertIsNone(decode((DOORS, LOCKED_411), now=T0 - 1).locked)  # a frame from the future is not trusted
    self.assertEqual(decode((WHEEL_HEAT, WHEEL_SET), now=T0 + 2_500_000_000).steeringWheelHeatRaw, 2)  # 1 Hz frame
    self.assertIsNone(decode((STOP_LAMP, STOP_LAMP_ON), now=T0 + 400_000_000).brakeLamp)  # 12.16: 300 ms

  def test_newest_frame_wins(self):
    d = BodyDecoder()
    d.feed([frame(DOORS, LOCKED_411)], T0)
    d.feed([frame(DOORS, UNLOCKED_411)], T0 + 200_000_000)
    self.assertFalse(d.state(T0 + 200_000_000).locked)


if __name__ == "__main__":
  unittest.main()
