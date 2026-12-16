"""Slice 2 gate: the Ioniq 9 platform is selectable but card stays passive and never publishes sendcan.

Remove the dashcamOnly gate in opendbc's Hyundai interface and these tests fail.
"""
import hashlib
import os
import platform
import shutil
import tempfile
import unittest
import uuid
from unittest import mock

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from openpilot.common.params import Params
from openpilot.common.hardware.hw import Paths
from openpilot.selfdrive.car.card import Car


def ioniq9_fingerprint():
  # the Ioniq 9 harness: E-CAN on bus 0 (cruise buttons 0x1CF, gears 0x130), front radar on A-CAN, camera on bus 2
  fp = gen_empty_fingerprint()
  fp[0].update({0x1cf: 8, 0x130: 16, 0x40: 32})
  fp[1].update({0x3a5: 24, 0x3c4: 24})
  fp[2].update({0x1a0: 32, 0x1ba: 24, 0xcb: 24})
  return fp


def store_digest(path):
  """{param name: sha256} of a store, read as files (inside a prefix, Params opens only the prefix's own store).
  Digests, not values: a failing comparison must not print a secret such as SecOCKey."""
  if not os.path.isdir(path):
    return {}
  out = {}
  for name in sorted(os.listdir(path)):
    with open(os.path.join(path, name), 'rb') as f:
      out[name] = hashlib.sha256(f.read()).hexdigest()
  return out


def changed_keys(before, after):
  return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


class IsolatedStore:
  """OPENPILOT_PREFIX for a test: its own params store and msgq namespace.

  Not OpenpilotPrefix: its cleanup removes Paths.log_root(), which is LOG_ROOT when that is set, prefix or not, so a
  test run could delete real route logs. This removes only directories whose path carries the prefix.
  """

  def __init__(self):
    self.prefix = 'oniqtest' + uuid.uuid4().hex[:12]
    self.msgq_path = os.path.join('/tmp' if platform.system() == 'Darwin' else '/dev/shm', 'msgq_' + self.prefix)

  def __enter__(self):
    self.original = os.environ.get('OPENPILOT_PREFIX')
    os.environ['OPENPILOT_PREFIX'] = self.prefix
    os.makedirs(self.msgq_path, exist_ok=True)
    return self

  def __exit__(self, *exc):
    try:
      owned = [Paths.comma_home(), self.msgq_path]  # the params store lives under comma_home
      if not os.environ.get('COMMA_CACHE'):
        owned.append(Paths.download_cache_root())
      for path in owned:
        assert self.prefix in path, path
        shutil.rmtree(path, ignore_errors=True)
    finally:
      del os.environ['OPENPILOT_PREFIX']
      if self.original is not None:
        os.environ['OPENPILOT_PREFIX'] = self.original
    return False


class TestIsolatedStore(unittest.TestCase):
  def test_keeps_log_root_and_cache(self):
    with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as cache:
      for d in (logs, cache):
        with open(os.path.join(d, 'keep'), 'w') as f:
          f.write('route')
      with mock.patch.dict(os.environ, {'LOG_ROOT': logs, 'COMMA_CACHE': cache}):
        with IsolatedStore() as store:
          Params().put_bool("OpenpilotEnabledToggle", True)
          params_path = Params().get_param_path()
          assert store.prefix in params_path
        assert os.path.exists(os.path.join(logs, 'keep')) and os.path.exists(os.path.join(cache, 'keep'))
        assert not os.path.exists(params_path) and not os.path.exists(store.msgq_path)

  def test_restores_the_previous_prefix(self):
    with mock.patch.dict(os.environ, {'OPENPILOT_PREFIX': 'outer'}):
      with IsolatedStore():
        assert os.environ['OPENPILOT_PREFIX'] != 'outer'
      assert os.environ['OPENPILOT_PREFIX'] == 'outer'

  def test_snapshot_holds_no_values(self):
    with tempfile.TemporaryDirectory() as store:
      def put(name, value):
        with open(os.path.join(store, name), 'wb') as f:
          f.write(value)
      put('SecOCKey', b'dummy-secret-0123456789')
      put('OpenpilotEnabledToggle', b'0')
      before = store_digest(store)
      put('OpenpilotEnabledToggle', b'1')
      assert changed_keys(before, store_digest(store)) == ['OpenpilotEnabledToggle']
      assert 'dummy-secret' not in repr(before)


class TestIoniq9ReceiveOnly(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not hasattr(CAR, "HYUNDAI_IONIQ_9"):
      raise RuntimeError("opendbc has no Ioniq 9 port: opendbc_repo is not at its pin (git submodule update --init opendbc_repo; guard.py pins)")
    # Car writes CarParams* and we set OpenpilotEnabledToggle: do it in a throwaway store and msgq namespace, never in
    # the default one of the machine running the tests.
    cls.default_store = Params().get_param_path()
    cls.default_before = store_digest(cls.default_store)
    cls.store = IsolatedStore().__enter__()
    try:
      Params().put_bool("OpenpilotEnabledToggle", True)
      # alpha longitudinal requested: the gate must hold anyway. One Car per process (it owns the publishers).
      CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, ioniq9_fingerprint(), [], alpha_long=True, is_release=False, docs=False)
      cls.car = Car(CarInterface(CP), CarInterface.RadarInterface(CP))
    except BaseException:
      cls.store.__exit__(None, None, None)
      raise

  @classmethod
  def tearDownClass(cls):
    cls.store.__exit__(None, None, None)

  def test_runs_in_its_own_store(self):
    assert Params().get_param_path() != self.default_store
    assert Params().get_bool("OpenpilotEnabledToggle")
    assert Params().get("CarParams") is not None  # Car wrote here (the one key it writes with block=True)...
    assert changed_keys(self.default_before, store_digest(self.default_store)) == []  # ...and not in the default store

  def test_passive_with_no_output_safety(self):
    CP = self.car.CP
    assert CP.dashcamOnly and CP.passive
    # openpilotLongitudinalControl may be set (alpha long requested): noOutput sends nothing either way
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
