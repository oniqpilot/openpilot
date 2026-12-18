"""replay.py on a synthetic 12.16 (fork schema) segment: pack off equals the pristine planner frame by frame, pack on only
lowers, and the fork's factory-navi fields reach the pack. Values are made up (no drive data)."""
import tempfile
from pathlib import Path

from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.compat import logs
from openpilot.oniq.compat.fork_long import navi_input, planner_input, write_synthetic_segment
from openpilot.oniq.long import flags, replay

FRAMES = 160


class TestReplay(OpenpilotTestCase):
  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.TemporaryDirectory()
    cls.seg = Path(cls.tmp.name) / "seg--0"
    write_synthetic_segment(cls.seg, FRAMES)

  @classmethod
  def tearDownClass(cls):
    cls.tmp.cleanup()

  def test_fork_inputs_under_stock_names(self):
    log = logs.read_log(self.seg / "rlog.zst")
    names = {planner_input(e)[0] for e in log.events if planner_input(e) is not None}
    self.assertEqual(names, {"carState", "selfdriveState", "controlsState", "radarState", "vehicleParameters", "modelV2"})
    radar = next(planner_input(e)[1] for e in log.events if e.which() == "radarState" and e.radarState.leadOne.status)
    self.assertTrue(radar.leadOne.present)
    cs = next(e.carState for e in log.events if e.which() == "carState")
    inp = navi_input(cs)
    self.assertEqual((inp.camera_kph, inp.camera_distance, inp.bump_distance, inp.curve), (50., 400., None, None))

  def test_off_equals_pristine_and_on_only_lowers(self):
    r = replay.replay_segment(str(self.seg), flags.PLANNER)
    self.assertEqual(r["frames"], FRAMES)
    self.assertEqual(r["off_mismatch"], 0)
    self.assertEqual(r["lower_violation"], 0)
    self.assertEqual(r["a_out_of_range"], 0)
    self.assertGreater(r["lower_acted"], 0)
    self.assertGreater(r["caps"]["camera"]["engaged"], 0)
    self.assertGreater(r["caps"]["vision"]["engaged"], 0)  # the curve from frame 80
    self.assertGreater(r["navi_vs_1216"]["frames"], 0)

  def test_off_only(self):
    r = replay.replay_segment(str(self.seg), 0)
    self.assertEqual((r["frames"], r["off_mismatch"], r["caps"]), (FRAMES, 0, {}))
