"""Slice 4 gate: on the camera-SCC harness the Ioniq 9 is an active car (the panda's CAN-FD angle mode), on any other
harness it stays receive-only.

Lift the gate for every harness, or leave it on for the camera-SCC one, and these tests fail.
"""
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
from openpilot.common.params import Params
from openpilot.common.hardware.hw import Paths
from openpilot.selfdrive.car.card import Car


def ioniq9_fingerprint(lka_steering=False):
  # the Ioniq 9 harness: E-CAN on bus 0 (cruise buttons 0x1CF, gears 0x130), front radar on A-CAN, camera on bus 2
  fp = gen_empty_fingerprint()
  fp[0].update({0x1cf: 8, 0x130: 16, 0x40: 32})
  fp[1].update({0x3a5: 24, 0x3c4: 24})
  fp[2].update({0x1a0: 32, 0x1ba: 24, 0xcb: 24})
  if lka_steering:
    fp[2][0x50] = 16  # LKAS from the camera: an LKA steering harness, no camera SCC, so no panda angle mode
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


class CarInStore:
  """A card Car for a fingerprint, in a throwaway params store and msgq namespace (Car writes CarParams*, we set
  OpenpilotEnabledToggle: never in the default store of the machine running the tests)."""

  def __init__(self, fp):
    if not hasattr(CAR, "HYUNDAI_IONIQ_9"):
      raise RuntimeError("opendbc has no Ioniq 9 port: opendbc_repo is not at its pin (git submodule update --init opendbc_repo; guard.py pins)")
    self.fp = fp

  def __enter__(self):
    self.default_store = Params().get_param_path()
    self.default_before = store_digest(self.default_store)
    self.store = IsolatedStore().__enter__()
    try:
      Params().put_bool("OpenpilotEnabledToggle", True)
      CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, self.fp, [], alpha_long=False, is_release=False, docs=False)
      self.car = Car(CarInterface(CP), CarInterface.RadarInterface(CP))
    except BaseException:
      self.store.__exit__(None, None, None)
      raise
    return self

  def __exit__(self, *exc):
    self.store.__exit__(None, None, None)
    return False

  def steps(self, n):
    """n card steps with selfdrived initialized and carControl alive (default: disengaged). Returns (sent services,
    the CAN frames CI.apply produced)."""
    car = self.car
    car.sm.seen['onroadEvents'] = True
    car.sm.data['onroadEvents'] = []
    frames = []

    def apply(CC, now_nanos):
      actuators, sends = apply.original(CC, now_nanos)
      frames.extend(sends)
      return actuators, sends
    apply.original = car.CI.apply

    with mock.patch.object(car.sm, 'all_alive', return_value=True), \
         mock.patch.object(car.CI, 'apply', side_effect=apply), \
         mock.patch.object(car.pm, 'send', wraps=car.pm.send) as send:
      for _ in range(n):
        car.step()
    return [c.args[0] for c in send.call_args_list], frames


class TestIoniq9Output(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.ctx = CarInStore(ioniq9_fingerprint()).__enter__()
    cls.car = cls.ctx.car

  @classmethod
  def tearDownClass(cls):
    cls.ctx.__exit__(None, None, None)

  def test_runs_in_its_own_store(self):
    assert Params().get_param_path() != self.ctx.default_store
    assert Params().get_bool("OpenpilotEnabledToggle")
    assert Params().get("CarParams") is not None  # Car wrote here (the one key it writes with block=True)...
    assert changed_keys(self.ctx.default_before, store_digest(self.ctx.default_store)) == []  # ...and not in the default store

  def test_active_with_the_angle_mode(self):
    CP = self.car.CP
    assert not CP.dashcamOnly and not CP.passive
    assert [c.safetyModel for c in CP.safetyConfigs] == [structs.CarParams.SafetyModel.hyundaiCanfd]
    assert CP.safetyConfigs[0].safetyParam & HyundaiSafetyFlags.CANFD_ANGLE_STEERING

  def test_step_sends_the_angle_messages(self):
    # disengaged: LFA_ALT (not steering), LFA, LFAHDA_CLUSTER on E-CAN; CI.init sends nothing on this harness
    with mock.patch.object(self.car.CI, 'init', wraps=self.car.CI.init) as init:
      sent, frames = self.ctx.steps(3)
    assert init.call_count == 1
    assert sent.count('sendcan') == 3
    assert {(addr, bus) for addr, _, bus in frames} == {(0xCB, 0), (0x12A, 0), (0x1E0, 0)}
    assert all(dat[3] >> 4 == 1 for addr, dat, _ in frames if addr == 0xCB)


class TestIoniq9ReceiveOnlyWithoutAngleMode(unittest.TestCase):
  def test_lka_harness_stays_passive(self):
    # card publishes from one Car per process: run it in a child so it does not share the publishers above
    code = "from openpilot.oniq.ioniq9.tests.test_output_gate import check_lka_harness_passive; check_lka_harness_passive()"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


def check_lka_harness_passive():
  with CarInStore(ioniq9_fingerprint(lka_steering=True)) as ctx:
    CP = ctx.car.CP
    assert CP.dashcamOnly and CP.passive
    assert [c.safetyModel for c in CP.safetyConfigs] == [structs.CarParams.SafetyModel.noOutput]
    car = ctx.car
    with mock.patch.object(car, 'controls_update', side_effect=AssertionError('controls_update on a receive-only car')), \
         mock.patch.object(car.CI, 'init', side_effect=AssertionError('CI.init (ECU disable) on a receive-only car')):
      sent, frames = ctx.steps(3)
    assert 'carState' in sent and 'sendcan' not in sent and frames == []


if __name__ == "__main__":
  unittest.main()
