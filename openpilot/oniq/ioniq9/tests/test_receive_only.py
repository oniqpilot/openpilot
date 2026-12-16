"""Slice 2 gate: the Ioniq 9 platform is selectable but card stays passive and never publishes sendcan.

Remove the dashcamOnly gate in opendbc's Hyundai interface and these tests fail.
"""
import unittest
from unittest import mock

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from openpilot.common.params import Params
from openpilot.selfdrive.car.card import Car


def ioniq9_fingerprint():
  # the Ioniq 9 harness: E-CAN on bus 0 (cruise buttons 0x1CF, gears 0x130), front radar on A-CAN, camera on bus 2
  fp = gen_empty_fingerprint()
  fp[0].update({0x1cf: 8, 0x130: 16, 0x40: 32})
  fp[1].update({0x3a5: 24, 0x3c4: 24})
  fp[2].update({0x1a0: 32, 0x1ba: 24, 0xcb: 24})
  return fp


class TestIoniq9ReceiveOnly(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not hasattr(CAR, "HYUNDAI_IONIQ_9"):
      raise RuntimeError("opendbc has no Ioniq 9 port: apply openpilot/oniq/patches/opendbc (see its README)")
    Params().put_bool("OpenpilotEnabledToggle", True)
    # alpha longitudinal requested: the gate must hold anyway. One Car per process (it owns the publishers).
    CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, ioniq9_fingerprint(), [], alpha_long=True, is_release=False, docs=False)
    cls.car = Car(CarInterface(CP), CarInterface.RadarInterface(CP))

  def test_passive_with_no_output_safety(self):
    CP = self.car.CP
    assert CP.dashcamOnly and CP.passive
    assert not CP.openpilotLongitudinalControl
    assert [c.safetyModel for c in CP.safetyConfigs] == [structs.CarParams.SafetyModel.noOutput]

  def test_step_never_reaches_controls(self):
    car = self.car
    # selfdrived initialized: an active car would now run CI.init, CI.apply and publish sendcan
    car.sm.seen['onroadEvents'] = True
    car.sm.data['onroadEvents'] = []
    with mock.patch.object(car, 'controls_update', side_effect=AssertionError('controls_update on a receive-only car')), \
         mock.patch.object(car.CI, 'apply', side_effect=AssertionError('CI.apply on a receive-only car')), \
         mock.patch.object(car.CI, 'init', side_effect=AssertionError('CI.init (ECU disable) on a receive-only car')), \
         mock.patch.object(car.pm, 'send', wraps=car.pm.send) as send:
      for _ in range(3):
        car.step()
    sent = [c.args[0] for c in send.call_args_list]
    assert 'carState' in sent and 'sendcan' not in sent


if __name__ == "__main__":
  unittest.main()
