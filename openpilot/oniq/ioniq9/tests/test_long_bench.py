"""The alpha-long bench's own logic (no logs): DBC decode, the conservative camera SCC model, run accounting and the
envelope comparison."""
import unittest

from opendbc.can.dbc import DBC
from opendbc.can.packer import CANPacker
from openpilot.oniq.ioniq9.long_bench import CameraModel, Runs, Values, decode, unseen


def step(m, logged=1, logged_main=True, main_press=False, brake_edge=False, set_release=False, v=10.):
  return m.step(logged, logged_main, main_press, brake_edge, set_release, v)


class TestDecode(unittest.TestCase):
  def test_scc_control_round_trip(self):
    values = {'ACCMode': 2, 'MainMode_ACC': 1, 'aReqValue': -1.25, 'aReqRaw': 0.5, 'JerkLowerLimit': 5.0, 'JerkUpperLimit': 3.0,
              'SET_ME_3': 3, 'OBJ_STATUS': 2, 'DISTANCE_SETTING': 4, 'StopReq': 1}
    _, dat, _ = CANPacker('hyundai_canfd_generated').make_can_msg('SCC_CONTROL', 0, values)
    sigs = decode(DBC('hyundai_canfd_generated').name_to_msg['SCC_CONTROL'], dat)
    for k, v in values.items():
      self.assertAlmostEqual(sigs[k], v, places=6, msg=k)


class TestCameraModel(unittest.TestCase):
  def test_brake_takes_the_camera_to_4_until_a_set_release(self):
    m = CameraModel(v_engage_min=1.5)
    self.assertEqual(step(m), 1)
    self.assertEqual(step(m, brake_edge=True), 4)
    self.assertEqual(m.cause, 'brake')
    self.assertEqual(step(m, logged=1), 4)                # 12.16 kept the logged camera engaged (brake hidden): ignored
    self.assertEqual(step(m, set_release=True, v=1.0), 4)  # below the lowest engage speed of the stock drive
    self.assertEqual(step(m, set_release=True, v=1.5), 1)
    self.assertEqual(m.cause, 'set')

  def test_main_follows_the_drivers_presses_only(self):
    m = CameraModel(v_engage_min=0.)
    self.assertEqual(step(m, logged=0, logged_main=False), 0)    # booted with MAIN off
    self.assertEqual(step(m, logged=1, logged_main=True), 0)     # 12.16 pressed MAIN / SET for it: not the driver
    self.assertEqual(step(m, set_release=True), 0)               # SET with MAIN off engages nothing
    self.assertEqual(step(m, main_press=True), 0)                # the driver's MAIN: on, not engaged yet
    self.assertEqual(step(m, set_release=True), 1)
    self.assertEqual(step(m, main_press=True), 0)                # MAIN off again
    self.assertEqual(m.cause, 'main_off')

  def test_main_on_variant(self):
    m = CameraModel(v_engage_min=0., main_on=True)
    self.assertEqual(step(m, logged=0, logged_main=False), 0)
    self.assertEqual(step(m, main_press=True, set_release=True), 1)  # MAIN presses are ignored, MAIN stays on

  def test_own_exit_only_with_main_still_on(self):
    m = CameraModel(v_engage_min=0.)
    step(m, logged=1)
    self.assertEqual(step(m, logged=4), 4)
    self.assertEqual(m.cause, 'camera_own_exit')
    m = CameraModel(v_engage_min=0.)
    step(m, logged=1)
    self.assertEqual(step(m, logged=0, logged_main=False), 1)  # a logged MAIN-off exit is 12.16's synthetic MAIN press

  def test_override_counts_as_engaged(self):
    m = CameraModel(v_engage_min=0.)
    self.assertEqual(step(m, logged=2), 1)
    self.assertEqual(step(m, logged=1), 1)


class TestRuns(unittest.TestCase):
  def test_lengths_and_long_runs(self):
    r = Runs(limit=2.76)
    for i in range(1000):
      t = i * 0.01
      r.step(t, 1.0 <= t < 1.4 or 3.0 <= t < 6.0 or t >= 9.5, {'cause': 'brake'})
    r.finish()
    s = r.summary()
    self.assertEqual(s['runs'], 3)
    self.assertAlmostEqual(s['longest_s'], 3.0, places=2)
    self.assertEqual(s['hist'], {'<=0.5s': 2, '>2.76s': 1})
    self.assertEqual([(o['t'], o['seconds'], o['cause']) for o in s['over_2.76s']], [(3.0, 3.0, 'brake')])


class TestUnseen(unittest.TestCase):
  def test_exact_and_by_range(self):
    ref, ours = Values(), Values()
    for v in (1.2, 1.8, 3.0):
      ref.add({'JerkLowerLimit': v, 'COUNTER': 1})
    for v in (1.8, 5.0):
      ours.add({'JerkLowerLimit': v, 'COUNTER': 2, 'NEW': 0})
    out = unseen(ours.to_json(), ref.to_json())
    self.assertEqual(set(out), {'JerkLowerLimit', 'NEW'})
    self.assertEqual(out['JerkLowerLimit']['ours_unseen'], {'5.0': 1})
    many = Values()
    for i in range(300):
      many.add({'aReqValue': i / 100})
    ours = Values()
    ours.add({'aReqValue': 1.234})
    ours.add({'aReqValue': 3.5})
    self.assertEqual(unseen(ours.to_json(), many.to_json())['aReqValue']['ours_unseen'], {'3.5': 1})  # range: 0..2.99


if __name__ == '__main__':
  unittest.main()
