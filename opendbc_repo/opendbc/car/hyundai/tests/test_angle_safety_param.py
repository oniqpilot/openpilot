"""The panda's LFA_ALT angle checks (HyundaiSafetyFlags.CANFD_ANGLE_STEERING) apply only where the car controller
steers on LFA_ALT: angle control on the camera-SCC harness. Elsewhere the angle request rides on LFA."""
import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint
from opendbc.car.hyundai import hyundaicanfd
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, DBC, HyundaiFlags, HyundaiSafetyFlags
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.common.params import Params


def ioniq9_params(camera_scc):
  Params().put_int("HyundaiCameraSCC", camera_scc)
  Params().put_int("CanfdHDA2", 0)
  return CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, gen_empty_fingerprint(), [], False, False, False)


@pytest.mark.parametrize("camera_scc", (0, 1))
def test_angle_flag_only_on_the_lfa_alt_path(camera_scc):
  CP = ioniq9_params(camera_scc)
  assert CP.flags & HyundaiFlags.ANGLE_CONTROL
  assert bool(CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_ANGLE_STEERING) == bool(camera_scc)


def test_non_camera_scc_angle_command_on_lfa_passes_the_panda():
  CP = ioniq9_params(0)
  packer = CANPacker(DBC[CP.carFingerprint][Bus.pt])
  msgs = hyundaicanfd.create_steering_messages(packer, CP, CanBus(CP), True, True, 0, 5.0, 200, True)
  safety = libsafety_py.libsafety
  safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, CP.safetyConfigs[-1].safetyParam)
  safety.init_tests()
  safety.set_controls_allowed(True)
  lfa = [m for m in msgs if m[0] == 0x12A]
  assert lfa
  for addr, dat, bus in lfa:
    assert safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, dat))
