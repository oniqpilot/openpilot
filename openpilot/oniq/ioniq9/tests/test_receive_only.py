"""Slice 2 gate: the Ioniq 9 platform is selectable but card stays passive and never publishes sendcan.

Remove the dashcamOnly gate in opendbc's Hyundai interface and these tests fail.
"""
import os
import unittest
from unittest import mock

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.car.card import Car


def ioniq9_fingerprint():
  # the Ioniq 9 harness: E-CAN on bus 0 (cruise buttons 0x1CF, gears 0x130), front radar on A-CAN, camera on bus 2
  fp = gen_empty_fingerprint()
  fp[0].update({0x1cf: 8, 0x130: 16, 0x40: 32})
  fp[1].update({0x3a5: 24, 0x3c4: 24})
  fp[2].update({0x1a0: 32, 0x1ba: 24, 0xcb: 24})
  return fp


def read_store(path):
  """Every param file of a store, read as files: inside a prefix, Params can only open the prefix's own store."""
  if not os.path.isdir(path):
    return {}
  out = {}
  for name in sorted(os.listdir(path)):
    with open(os.path.join(path, name), 'rb') as f:
      out[name] = f.read()
  return out


class TestIoniq9ReceiveOnly(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not hasattr(CAR, "HYUNDAI_IONIQ_9"):
      raise RuntimeError("opendbc has no Ioniq 9 port: apply openpilot/oniq/patches/opendbc (see its README)")
    # Car writes CarParamsCache / CarParamsPersistent and we set OpenpilotEnabledToggle: do it in a throwaway store and
    # msgq namespace, never in the default one of the machine running the tests.
    cls.default_store = Params().get_param_path()
    cls.default_before = read_store(cls.default_store)
    cls.prefix = OpenpilotPrefix()
    cls.prefix.__enter__()
    try:
      Params().put_bool("OpenpilotEnabledToggle", True)
      # alpha longitudinal requested: the gate must hold anyway. One Car per process (it owns the publishers).
      CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, ioniq9_fingerprint(), [], alpha_long=True, is_release=False, docs=False)
      cls.car = Car(CarInterface(CP), CarInterface.RadarInterface(CP))
    except BaseException:
      cls.prefix.__exit__(None, None, None)
      raise

  @classmethod
  def tearDownClass(cls):
    cls.prefix.__exit__(None, None, None)

  def test_runs_in_its_own_store(self):
    assert Params().get_param_path() != self.default_store
    assert Params().get_bool("OpenpilotEnabledToggle")
    assert Params().get("CarParams") is not None  # Car wrote here (the one key it writes with block=True)...
    assert read_store(self.default_store) == self.default_before  # ...and not in the default store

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
