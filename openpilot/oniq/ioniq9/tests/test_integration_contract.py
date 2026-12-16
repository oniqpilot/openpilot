"""Integration of slice 2 (Ioniq 9 platform, opendbc/car) with slice 3 (CAN-FD angle safety, opendbc/safety).

The two halves live in different languages and were written in different tabs: the panda reads constants and bit
positions written into hyundai_canfd.h by hand, the host computes the same things from CarParams and the DBC. These
tests read the C source and hold the host side to it, so a tune or DBC change on one side cannot drift from the other.
The controller slice (carcontroller output, enabling the safety flag) must not break them.
"""
import math
import re
import unittest
from pathlib import Path

import opendbc
from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, DBC, HyundaiFlags, HyundaiSafetyFlags
from opendbc.car import Bus
from opendbc.car.vehicle_model import VehicleModel, calc_slip_factor

MODES = Path(opendbc.__file__).parent / "safety" / "modes"
CANFD_H = (MODES / "hyundai_canfd.h").read_text()
COMMON_H = (MODES / "hyundai_common.h").read_text()
ANGLE_PARAM = 1024


def c_number(field: str) -> float:
  """The value of `.field = <number>` in hyundai_canfd.h (one definition expected)."""
  found = re.findall(rf"\.{field}\s*=\s*(-?[0-9.]+)[fU]?\s*,", CANFD_H)
  assert len(found) == 1, (field, found)
  return float(found[0])


def ioniq9_fingerprint():
  # as test_receive_only: E-CAN bus 0, front radar on A-CAN, camera (SCC, BSM, LFA_ALT) on bus 2
  fp = gen_empty_fingerprint()
  fp[0].update({0x1cf: 8, 0x130: 16, 0x40: 32})
  fp[1].update({0x3a5: 24, 0x3c4: 24})
  fp[2].update({0x1a0: 32, 0x1ba: 24, 0xcb: 24})
  return fp


def ioniq9_params(alpha_long: bool):
  return CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, ioniq9_fingerprint(), [], alpha_long=alpha_long, is_release=False, docs=False)


def le(dat: bytes, start: int, size: int) -> int:
  return int.from_bytes(dat[start:start + size], "little")


def to_signed(value: int, bits: int) -> int:
  return value - (1 << bits) if value & (1 << (bits - 1)) else value


class TestSafetyParam(unittest.TestCase):
  def test_angle_param_value(self):
    self.assertIn(f"HYUNDAI_PARAM_CANFD_ANGLE_STEERING = {ANGLE_PARAM};", CANFD_H)

  def test_angle_param_is_free(self):
    # no other Hyundai safety param, in C or in python, uses the bit
    c_params = [int(v) for v in re.findall(r"HYUNDAI_PARAM_\w+\s*=\s*(\d+)\s*;", CANFD_H + COMMON_H)]
    self.assertEqual(c_params.count(ANGLE_PARAM), 1)
    for flag in HyundaiSafetyFlags:
      if flag.value == ANGLE_PARAM:
        self.assertEqual(flag.name, "CANFD_ANGLE_STEERING")  # the controller slice adds it under this name
      else:
        self.assertFalse(flag.value & ANGLE_PARAM, flag.name)

  def test_platform_flag_is_its_own(self):
    others = [f for f in HyundaiFlags if f is not HyundaiFlags.ANGLE_CONTROL and f.value & HyundaiFlags.ANGLE_CONTROL]
    self.assertEqual(others, [])
    self.assertEqual([c for c in CAR if c.config.flags & HyundaiFlags.ANGLE_CONTROL], [CAR.HYUNDAI_IONIQ_9])

  def test_output_only_with_angle_safety(self):
    # The car hands the panda the angle mode, which hyundai_canfd_init honours only with camera SCC and without the LKA
    # steering message. (While dashcamOnly holds, card runs noOutput and the param is not used.)
    for alpha_long in (False, True):
      CP = ioniq9_params(alpha_long)
      self.assertTrue(CP.flags & HyundaiFlags.ANGLE_CONTROL)
      self.assertEqual(CP.steerControlType, structs.CarParams.SteerControlType.angle)
      cfg = CP.safetyConfigs[-1]
      self.assertEqual(cfg.safetyModel, structs.CarParams.SafetyModel.hyundaiCanfd)
      self.assertTrue(cfg.safetyParam & HyundaiSafetyFlags.CAMERA_SCC, "the angle mode needs the camera-SCC harness")
      self.assertFalse(cfg.safetyParam & (HyundaiSafetyFlags.CANFD_LKA_STEER_MSG | HyundaiSafetyFlags.CANFD_LKA_STEER_MSG_ALT))
      self.assertEqual(HyundaiSafetyFlags.CANFD_ANGLE_STEERING, ANGLE_PARAM)
      self.assertTrue(cfg.safetyParam & ANGLE_PARAM, "an angle car without the CAN-FD angle safety mode")


class TestVehicleModel(unittest.TestCase):
  """The panda limits lateral accel and jerk with its own copy of the vehicle model (steer_angle_cmd_checks_vm)."""

  def test_panda_constants_match_carparams(self):
    CP = ioniq9_params(False)
    rel = 1e-6  # float32 CarParams vs the float literal: about 1 ulp apart
    self.assertTrue(math.isclose(CP.wheelbase, c_number("wheelbase"), rel_tol=rel))
    self.assertTrue(math.isclose(CP.steerRatio, c_number("steer_ratio"), rel_tol=rel))
    self.assertTrue(math.isclose(calc_slip_factor(VehicleModel(CP)), c_number("slip_factor"), rel_tol=rel))

  def test_controller_uses_the_panda_model(self):
    # the controller limits its command with get_safety_CP's vehicle model; it must be the panda's
    from opendbc.car.hyundai.carcontroller import get_safety_CP
    VM = VehicleModel(get_safety_CP())
    self.assertTrue(math.isclose(calc_slip_factor(VM), c_number("slip_factor"), rel_tol=1e-6))
    self.assertTrue(math.isclose(VM.sR, c_number("steer_ratio"), rel_tol=1e-6))
    self.assertTrue(math.isclose(VM.l, c_number("wheelbase"), rel_tol=1e-6))

  def test_controller_angle_limit(self):
    from opendbc.car.hyundai.values import CarControllerParams
    self.assertEqual(CarControllerParams.ANGLE_LIMITS.STEER_ANGLE_MAX * c_number("angle_deg_to_can"), c_number("max_angle"))

  def test_limits(self):
    self.assertEqual(c_number("max_angle"), 1750)  # 175 deg in the 0.1 deg unit of LFA_ALT
    self.assertEqual(c_number("angle_deg_to_can"), 10)
    self.assertEqual(c_number("frequency"), 100)


class TestMessageLayout(unittest.TestCase):
  """The panda decodes with byte offsets; the controller will pack with the DBC. Both must name the same bits."""

  @classmethod
  def setUpClass(cls):
    cls.packer = CANPacker(DBC[CAR.HYUNDAI_IONIQ_9][Bus.pt])

  def pack(self, name, values):
    addr, dat, _ = self.packer.make_can_msg(name, 0, values)
    self.assertNotEqual(addr, 0, name)
    return dat

  def test_lfa_alt_tx_entry(self):
    self.assertIn("{0xCB, 0, 24, .check_relay = true}", CANFD_H)
    self.assertEqual(self.packer.dbc.name_to_msg["LFA_ALT"].address, 0xCB)
    self.assertEqual(self.packer.dbc.name_to_msg["LFA_ALT"].size, 24)

  def test_lfa_alt_fields(self):
    dat = self.pack("LFA_ALT", {"ADAS_ActvACILvl2Sta": 2, "ADAS_StrAnglReqVal": -123.4, "ADAS_ACIAnglTqRedcGainVal": 0.8})
    self.assertEqual(dat[3] >> 4, 2)                               # steer_req
    self.assertEqual(to_signed(le(dat, 4, 2) & 0x3FFF, 14), -1234)  # desired_angle, 0.1 deg
    self.assertEqual(dat[6], 200)                                  # gain, 0.004 per bit
    self.assertEqual((dat[3] & 0xF, dat[7] & 0x3, dat[8]), (0, 0, 0))
    # the fields the panda refuses when set: ADAS_ActvACISta, FCA_ESA_ActvSta, FCA_ESA_TqBstGainVal
    self.assertEqual(self.pack("LFA_ALT", {"ADAS_ActvACISta": 1})[3] & 0xF, 1)
    self.assertEqual(self.pack("LFA_ALT", {"FCA_ESA_ActvSta": 1})[7] & 0x3, 1)
    self.assertEqual(self.pack("LFA_ALT", {"FCA_ESA_TqBstGainVal": 0.004})[8], 1)

  def test_mdps_angle(self):
    # angle_meas: MDPS_EstStrAnglVal, signed 16 bits at byte 16, the same 0.1 deg and sign as the command
    self.assertIn("to_signed(GET_BYTES_LE(msg, 16, 2), 16)", CANFD_H)
    for angle in (-12.3, 0.0, 45.6):
      dat = self.pack("MDPS", {"MDPS_EstStrAnglVal": angle})
      self.assertEqual(to_signed(le(dat, 16, 2), 16), round(angle * 10))

  def test_lfa_on_an_angle_car(self):
    # 0x12A from the host must request nothing: the panda refuses any nonzero ActToiSta (bits 52-53: 1 activate TOI,
    # 2 reserved, 3 error), bits 76-77 = 2 and any bit of byte 12 (FCA_ESA_CtrlSta lives there)
    self.assertIn("const uint8_t act_toi_sta = (msg->data[6] >> 4) & 0x3U;", CANFD_H)
    self.assertIn("(act_toi_sta != 0U)", CANFD_H)
    for value in range(4):
      self.assertEqual((self.pack("LFA", {"ActToiSta": value})[6] >> 4) & 0x3, value)
    self.assertNotEqual(self.pack("LFA", {"FCA_ESA_CtrlSta": 1})[12], 0)
    lfa = self.packer.dbc.name_to_msg["LFA"]
    self.assertEqual([s.name for s in lfa.sigs.values() if s.start_bit in (76, 77)], [])  # no DBC signal there


if __name__ == "__main__":
  unittest.main()
