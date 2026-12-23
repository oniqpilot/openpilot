from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import early_decel, model_stop
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner

FEATURES = ((early_decel.PARAM, early_decel.EarlyLeadDecel), (model_stop.PARAM, model_stop.SmoothModelStop))
LONG = SimpleNamespace(openpilotLongitudinalControl=True)
STOCK = SimpleNamespace(openpilotLongitudinalControl=False)


class TestStopParams(OpenpilotTestCase):
  def test_valid_bools_and_stock_long_are_quiet(self):
    with patch.object(cloudlog, 'warning') as warn:
      for key, feature in FEATURES:
        params = Params()
        params.put_bool(key, True, block=True)
        self.assertIsInstance(feature.create(LONG, params), feature)
        params.put_bool(key, False, block=True)
        self.assertIsNone(feature.create(LONG, params))
        with patch('openpilot.common.params.Params') as factory:
          self.assertIsNone(feature.create(STOCK))
          factory.assert_not_called()
      warn.assert_not_called()

  def test_missing_and_corrupt_values_disable_and_log(self):
    for key, feature in FEATURES:
      path = Path(Params().get_param_path(key))
      for raw in (None, b'', b'2', b'1\n', b'true', b'\xff'):
        with self.subTest(key=key, raw=raw), patch.object(cloudlog, 'warning') as warn:
          if raw is None:
            path.unlink(missing_ok=True)
          else:
            path.write_bytes(raw)
          self.assertIsNone(feature.create(LONG))
          warn.assert_called_once()
          self.assertIn(key, str(warn.call_args))

  def test_planner_skips_only_the_invalid_feature_until_restart(self):
    Params().put_bool("CloserLeadStop", True, block=True)
    params = Params()
    for key, _ in FEATURES:
      params.put_bool(key, True, block=True)
    for key, attr, other in ((early_decel.PARAM, "early_decel", "model_stop"), (model_stop.PARAM, "model_stop", "early_decel")):
      with self.subTest(key=key), patch.object(cloudlog, 'warning') as warn:
        Path(params.get_param_path(key)).write_bytes(b"1x")
        planner = LongitudinalPlanner(LONG)
        self.assertIsNone(getattr(planner, attr))
        self.assertIsNotNone(getattr(planner, other))
        params.put_bool(key, True, block=True)
        self.assertIsNone(getattr(planner, attr))
        self.assertIsNotNone(getattr(LongitudinalPlanner(LONG), attr))
        warn.assert_called_once()

  def test_open_and_read_errors_disable_and_log(self):
    for key, feature in FEATURES:
      for target in ('openpilot.common.params.Params', 'openpilot.common.params.Params.get_param_path', 'pathlib.Path.open'):
        with self.subTest(key=key, target=target), patch(target, side_effect=OSError('read failed')), patch.object(cloudlog, 'warning') as warn:
          self.assertIsNone(feature.create(LONG))
          warn.assert_called_once()
          self.assertIn(key, str(warn.call_args))
          self.assertIn('read failed', str(warn.call_args))

  def test_closer_stop_setting(self):
    params = Params()
    self.assertEqual(params.get_default_value("CloserLeadStop"), True)
    for enabled in (True, False):
      params.put_bool("CloserLeadStop", enabled, block=True)
      self.assertEqual(LongitudinalPlanner(LONG).closer_stop, enabled)
      self.assertFalse(LongitudinalPlanner(STOCK).closer_stop)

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
