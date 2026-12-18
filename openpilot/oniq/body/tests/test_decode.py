"""oniq/body decoder: the 12.16 card body state rules on raw frames.

Frames marked "rlog" are bus-0 payloads copied from the 12.16 decoder's tests (release b5f3039c,
opendbc_repo/opendbc/car/hyundai/tests/test_body_state.py: route 0000000d--82604e0041, 2026-12-12, parked, the user
working locks, doors, tailgate and lamps); "synthesized" ones are a recorded frame with only the named byte changed.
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
PASSENGER_DOOR_411 = "6d82505004200000"  # synthesized: UNLOCKED_411 with b4.2 set
TAILGATE_CLOSED = "725142000e300006"     # rlog seg 20 t=1289.97
TAILGATE_OPENED = "e50141010e500006"     # rlog seg 19 t=1218.49
TAILGATE_MOVING = "3f7140014e500006"     # rlog seg 19 t=1218.88
TAILGATE_LOW_NIBBLE = "54a142000e310006"  # rlog seg 2 t=226.46: b5 0x31 around a lock, still closed
TAILGATE_ODD = "725142000e700006"        # synthesized: upper nibble 7, never seen
LAMP_OFF = "c0a0120010400000"            # rlog seg 10 t=652.95
LAMP_LOW = "c330120050410000"            # rlog seg 2 t=226.76
LAMP_HIGH = "c330120050450000"           # synthesized: b5 0x45 (user-verified value)
LAMP_ODD = "c330120050420000"            # synthesized: b5 0x42, never seen
WINDOWS_CLOSED = "3170000100303000"      # live frame 2026-12-12
WINDOW_DRIVER_OPEN = "3170000101303000"  # synthesized: b4 0x01
WINDOWS_ALL_BITS = "31700001ff303000"    # synthesized: b4 0xFF, only the four window bits are kept
SEAT_REAR = "1d01313230010000"           # rlog seg 10 t=652.88: b7 0x00
SEAT_MID = "1a01313230010020"            # rlog seg 3 t=279.76: b7 0x20
STOP_LAMP_OFF = "0000000000000000"       # synthesized
STOP_LAMP_ON = "0000000000000400"        # synthesized: b6.2 (STOP_LAMP 50|1)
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

  def test_lamps(self):
    for payload, want in ((LAMP_OFF, (False, False)), (LAMP_LOW, (True, False)), (LAMP_HIGH, (True, True)),
                          (LAMP_ODD, (None, None))):
      state = decode((HEADLAMP, payload))
      self.assertEqual((state.headlampLow, state.headlampHigh), want, payload)

  def test_windows_keep_four_bits(self):
    self.assertEqual(decode((WINDOWS, WINDOWS_CLOSED)).windowFlags, 0)
    self.assertEqual(decode((WINDOWS, WINDOW_DRIVER_OPEN)).windowFlags, 0x01)
    self.assertEqual(decode((WINDOWS, WINDOWS_ALL_BITS)).windowFlags, 0x55)

  def test_seat(self):
    self.assertEqual(decode((SEAT, SEAT_REAR)).driverSeatSlide, 0.0)
    self.assertAlmostEqual(decode((SEAT, SEAT_MID)).driverSeatSlide, 0x20 / 127)

  def test_brake_lamp(self):
    self.assertIsNone(decode().brakeLamp)
    self.assertFalse(decode((TCS, TCS_IDLE)).brakeLamp)
    self.assertTrue(decode((TCS, TCS_BRAKE_LIGHT)).brakeLamp)
    self.assertFalse(decode((TCS, TCS_BRAKE_LIGHT_2)).brakeLamp)  # 12.16: BrakeLight == 1
    self.assertTrue(decode((TCS, TCS_IDLE), (STOP_LAMP, STOP_LAMP_ON)).brakeLamp)
    self.assertFalse(decode((STOP_LAMP, STOP_LAMP_OFF)).brakeLamp)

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
