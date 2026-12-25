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
    self.assertEqual(names, {"carState", "carControl", "selfdriveState", "controlsState", "radarState", "vehicleParameters", "modelV2"})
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

  def write(self, name, **kw):
    seg = Path(self.tmp.name) / name
    write_synthetic_segment(seg, FRAMES, **kw)
    return str(seg)

  def test_recorded_carparams_without_openpilot_long_runs_no_pack(self):
    # r1: replay forced openpilot longitudinal on; plannerd builds no pack without it
    seg = self.write("stock-long--0", long=False)
    r = replay.replay_segment(seg, flags.PLANNER)
    self.assertEqual((r["frames"], r["off_mismatch"], r["pack"], r["caps"], r["lower_acted"]), (FRAMES, 0, False, {}, 0))
    self.assertEqual(replay.main(["--jobs", "1", "--bits", str(flags.PLANNER), seg]), 1)  # nothing of the pack compared
    self.assertEqual(replay.main(["--jobs", "1", "--bits", "0", seg]), 0)  # off vs pristine was compared

  def test_navi_from_invalid_or_stale_carstate_is_dropped(self):
    # r1: navi kept the last carState's targets whatever its state
    # the camera cap is below the cruise speed from frame `first` on (it closes in); invalid / stale from frame 100
    first = FRAMES - replay.replay_segment(str(self.seg), flags.NAVI_CAMERA)["caps"]["camera"]["moving"]
    self.assertTrue(0 < first < 80, first)
    invalid = replay.replay_segment(self.write("cs-invalid--0", cs_invalid=set(range(100, FRAMES))), flags.NAVI_CAMERA)
    self.assertEqual(invalid["caps"]["camera"]["moving"], 100 - first)
    stale = replay.replay_segment(self.write("cs-stale--0", cs_until=100), flags.NAVI_CAMERA)
    self.assertEqual(stale["caps"]["camera"]["moving"], 100 + 19 - first)  # alive for under a second (19 more frames)

  def test_nothing_compared_fails(self):
    # r1: no segment, an empty list or a segment without a complete planner frame exited 0
    no_model = self.write("no-model--0", model=False)
    with self.assertRaisesRegex(ValueError, "no complete planner frame"):
      replay.replay_segment(no_model, flags.PLANNER)
    self.assertEqual(replay.main(["--jobs", "1", no_model]), 1)
    empty = Path(self.tmp.name) / "empty.txt"
    empty.write_text("")
    for argv in ([], ["--list", str(empty)]):
      with self.assertRaises(SystemExit) as cm:
        replay.main(argv)
      self.assertNotEqual(cm.exception.code, 0)
    self.assertEqual(replay.main(["--jobs", "1", str(self.seg)]), 0)

  def test_passed_needs_frames_and_the_pack(self):
    ok = {"errors": [], "frames": 10, "pack_segments": 1, "off_mismatch": 0, "lower_violation": 0, "a_out_of_range": 0}
    self.assertTrue(replay.passed(ok, flags.PLANNER))
    for key, bad in (("frames", 0), ("pack_segments", 0), ("errors", [{}]), ("off_mismatch", 1), ("lower_violation", 1),
                     ("a_out_of_range", 1)):
      self.assertFalse(replay.passed({**ok, key: bad}, flags.PLANNER), key)
    self.assertTrue(replay.passed({**ok, "pack_segments": 0}, 0))

  def test_off_only(self):
    r = replay.replay_segment(str(self.seg), 0)
    self.assertEqual((r["frames"], r["off_mismatch"], r["caps"]), (FRAMES, 0, {}))
