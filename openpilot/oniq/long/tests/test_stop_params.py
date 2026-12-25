from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.alley import speed as alley_speed
from openpilot.oniq.garage import speed as garage_speed
from openpilot.oniq.long import speed_camera
from openpilot.oniq.long.stop_params import stop_feature_enabled
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner

KEYS = (speed_camera.PARAM, garage_speed.PARAM, alley_speed.PARAM)
LONG = SimpleNamespace(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_9")
OTHER = SimpleNamespace(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_5")
STOCK = SimpleNamespace(openpilotLongitudinalControl=False, carFingerprint="HYUNDAI_IONIQ_9")


class TestStopParams(OpenpilotTestCase):
  def test_valid_bools_are_quiet(self):
    params = Params()
    with patch.object(cloudlog, 'warning') as warn:
      for key in KEYS:
        for on in (True, False):
          params.put_bool(key, on, block=True)
          self.assertIs(stop_feature_enabled(key, params), on)
      warn.assert_not_called()

  def test_missing_and_corrupt_values_disable_and_log(self):
    for key in KEYS:
      path = Path(Params().get_param_path(key))
      for raw in (None, b'', b'2', b'1\n', b'true', b'\xff'):
        with self.subTest(key=key, raw=raw), patch.object(cloudlog, 'warning') as warn:
          if raw is None:
            path.unlink(missing_ok=True)
          else:
            path.write_bytes(raw)
          self.assertFalse(stop_feature_enabled(key))
          warn.assert_called_once()
          self.assertIn(key, str(warn.call_args))

  def test_planner_skips_only_the_invalid_feature_until_restart(self):
    key = speed_camera.PARAM
    params = Params()
    with patch.object(cloudlog, 'warning') as warn:
      Path(params.get_param_path(key)).write_bytes(b"1x")
      planner = LongitudinalPlanner(LONG)
      self.assertIsNone(planner.camera)
      self.assertIsNotNone(planner.early_decel)
      params.put_bool(key, True, block=True)
      self.assertIsNone(planner.camera)
      self.assertIsNotNone(LongitudinalPlanner(LONG).camera)
      warn.assert_called_once()

  def test_open_and_read_errors_disable_and_log(self):
    for key in KEYS:
      for target in ('openpilot.common.params.Params', 'openpilot.common.params.Params.get_param_path', 'pathlib.Path.open'):
        with self.subTest(key=key, target=target), patch(target, side_effect=OSError('read failed')), patch.object(cloudlog, 'warning') as warn:
          self.assertFalse(stop_feature_enabled(key))
          warn.assert_called_once()
          self.assertIn(key, str(warn.call_args))
          self.assertIn('read failed', str(warn.call_args))

  def test_closer_stop_is_built_in(self):
    Params().put_bool("CloserLeadStop", False, block=True)  # the switch it once had
    self.assertTrue(LongitudinalPlanner(LONG).closer_stop)
    self.assertFalse(LongitudinalPlanner(STOCK).closer_stop)
    self.assertFalse(LongitudinalPlanner(OTHER).closer_stop)

  def test_closer_stop_requires_distant_stopped_radar_and_resets(self):
    from openpilot.oniq.long.tests.test_early_decel import lead, sm_of
    mpc = LongitudinalPlanner(LONG).mpc
    mpc.closer_stop = True

    def step(first):
      mpc.set_cur_state(4., 0.)  # slow enough for a gentle stop from 30 m
      mpc.update(None, sm_of(first)['radarState'])
      return mpc.stop_offset

    for first in (lead(d=10.), lead(radar=False), lead(v_lead=4.), lead(status=False)):
      self.assertEqual(step(first), 0.)
    for _ in range(40):
      step(lead(d=30.))
    self.assertEqual(mpc.stop_offset, 1.5)
    self.assertEqual(mpc.params[0, 2], 30.)
    self.assertEqual(step(lead(d=8.)), 0.)
    self.assertTrue((mpc.yref == 0).all())
    self.assertGreater(step(lead()), 0.)
    mpc.closer_stop = False
    self.assertEqual(step(lead()), 0.)
