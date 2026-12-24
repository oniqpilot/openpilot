"""oniqNavi.turnPreview: the display's next turn (turn_preview.py). Synthetic frames through the real receiver."""
import subprocess
import unittest
from dataclasses import replace
from unittest import mock

from openpilot.cereal import messaging
from openpilot.common.basedir import BASEDIR
from openpilot.oniq.navi import messages, turn_preview
from openpilot.oniq.navi.messages import fill
from openpilot.oniq.navi.receiver import Spot
from openpilot.oniq.navi.tests.helpers import Clock, hda, padding, position, segment, stub

LIVE = (hda(link_class=0), position())
GUIDED = (segment(1, 8), *LIVE)


def drive(*stubs, seconds=1.5, v_ego=0.0, live=LIVE):
  clock = Clock()
  clock.run(0.5, 0.1, GUIDED)
  clock.tick(stubs)
  clock.run(seconds, 0.1, live, v_ego)
  return clock


class TestTurnPreview(unittest.TestCase):
  def test_thirty_degrees_and_nextTurn_keeps_its_own_limit(self):
    for angle, shown, control in ((28.1, False, False), (30.9, True, False), (43.6, True, False), (-90.0, True, True), (140.6, False, False)):
      with self.subTest(angle):
        out = drive(stub(8, 600, angle)).out
        self.assertEqual(out.turn_preview is not None, shown)
        self.assertEqual(out.turn is not None, control)
        if shown:
          self.assertEqual(out.turn_preview.side, turn_preview.LEFT if angle < 0 else turn_preview.RIGHT)

  def test_distance_counts_down_and_is_corrected(self):
    clock = drive(stub(8, 1000, 90.0), v_ego=10.0)
    out = clock.out.turn_preview
    self.assertAlmostEqual(out.raw_distance, 1000 - clock.out.odometer, delta=0.2)
    self.assertAlmostEqual(out.raw_distance - out.distance, turn_preview.ZERO_M + turn_preview.PER_M * 1000, delta=1e-3)
    self.assertEqual(out.announced_at, 1000)

  def test_shown_through_the_junction_then_the_next_one(self):
    clock = drive(stub(8, 100, 90.0), stub(8, 400, -90.0))
    self.assertEqual(clock.out.turn_preview.side, turn_preview.RIGHT)
    distances = []
    while clock.out.turn_preview.side == turn_preview.RIGHT:
      distances.append(clock.out.turn_preview.distance)
      clock.run(0.1, 0.1, LIVE, 10.0)
    self.assertAlmostEqual(distances[-1], turn_preview.PASSED, delta=1.1)
    self.assertGreater(clock.out.turn_preview.distance, 200)

  def test_both_halves_of_a_divided_road_are_one_turn(self):
    out = drive(stub(8, 500, -80.0), stub(8, 520, -76.0)).out.turn_preview
    self.assertEqual((out.side, round(out.raw_distance)), (turn_preview.LEFT, 500))

  def test_u_turn_and_contradiction_show_nothing(self):
    self.assertIsNone(drive(stub(8, 500, -90.0), stub(8, 540, -90.0)).out.turn_preview)
    self.assertIsNone(drive(stub(8, 500, -90.0), stub(8, 505, 90.0)).out.turn_preview)

  def test_route_reset_and_other_path_drop_the_turn(self):
    for end in (segment(2, 8), segment(0, 8), segment(1, 9)):
      clock = drive(stub(8, 600, 90.0))
      self.assertIsNotNone(clock.out.turn_preview)
      clock.run(0.2, 0.1, (end, *LIVE))
      self.assertIsNone(clock.out.turn_preview)
    clock = drive(stub(8, 600, 90.0))
    clock.run(0.2, 0.1, (padding(), *LIVE))
    self.assertIsNotNone(clock.out.turn_preview)

  def test_other_path_and_unguided_points_are_ignored(self):
    self.assertIsNone(drive(stub(40, 600, 90.0)).out.turn_preview)
    clock = Clock()
    clock.run(0.5, 0.1, (segment(0, 8), *LIVE))
    clock.tick((stub(8, 600, 90.0),))
    self.assertIsNone(clock.run(1.5, 0.1, LIVE).turn_preview)

  def test_hidden_on_a_motorway_and_without_the_position_stream(self):
    self.assertIsNone(drive(stub(8, 600, 90.0), live=(hda(link_class=1), position())).out.turn_preview)
    clock = drive(stub(8, 600, 90.0))
    clock.run(3.0, 0.1, (hda(link_class=0),))
    self.assertIsNone(clock.out.turn_preview)
    clock.run(0.3, 0.1, LIVE)
    self.assertIsNotNone(clock.out.turn_preview)  # the point is not sent again, so it is kept

  def test_message(self):
    clock = drive(stub(8, 600, -45.0))
    msg = messaging.new_message("oniqNavi")
    fill(msg.oniqNavi, clock.out, 1)
    out = msg.oniqNavi.turnPreview
    self.assertTrue(out.valid)
    self.assertEqual(str(out.direction), "left")
    self.assertAlmostEqual(out.rawDistance, 600, delta=0.1)
    self.assertAlmostEqual(out.angle, -45.0, delta=0.1)
    empty = messaging.new_message("oniqNavi")
    fill(empty.oniqNavi, Clock().tick(), 1)
    self.assertFalse(empty.oniqNavi.turnPreview.valid)

  def test_a_failure_leaves_the_rest_of_the_receiver_alone(self):
    clock = drive(stub(8, 600, 90.0))
    receiver = clock.rx
    with mock.patch.object(turn_preview.TurnPreviewer, "update", side_effect=RuntimeError("boom")):
      out = clock.run(0.5, 0.1, LIVE)
    self.assertIsNone(out.turn_preview)
    self.assertIsNotNone(out.turn)
    self.assertIs(clock.rx, receiver)

  def test_a_failure_while_writing_costs_the_message_only_this_value(self):
    good = replace(drive(stub(8, 600, 90.0)).out, control_camera=Spot(300.0, 80, 1, True), camera=Spot(300.0, 80, 1, True))
    for broken in ({"side": 0}, {"announced_at": None}):
      with self.subTest(broken), mock.patch.object(messages, "_preview_failed", False), mock.patch.object(messages, "cloudlog") as cloudlog:
        for _ in range(3):
          msg = messaging.new_message("oniqNavi")
          fill(msg.oniqNavi, replace(good, turn_preview=replace(good.turn_preview, **broken)), 1)
          navi = msg.oniqNavi
          self.assertFalse(navi.turnPreview.valid)
          self.assertEqual((navi.controlCamera.valid, navi.controlCamera.distance, navi.controlCamera.kph), (True, 300.0, 80))
          self.assertTrue(navi.camera.valid and navi.nextTurn.valid)
        cloudlog.exception.assert_called_once()

  def test_only_the_display_reads_it(self):
    found = subprocess.run(["git", "grep", "-l", "-E", "turnPreview|turn_preview|turn_display|OniqNextTurn", "--", "openpilot", "opendbc_repo"], cwd=BASEDIR,
                           capture_output=True, text=True, check=True).stdout.split()
    readers = {f for f in found if "/tests/" not in f}
    self.assertLessEqual(readers, {
      "openpilot/cereal/custom.capnp", "openpilot/common/params_keys.h", "openpilot/oniq/navi/README.md", "openpilot/oniq/navi/turn_preview.py",
      "openpilot/oniq/navi/turn_display.py", "openpilot/selfdrive/hioniq/diagnostics.py",
      "openpilot/oniq/navi/receiver.py", "openpilot/oniq/navi/messages.py", "openpilot/oniq/settings/registry.py",
      "openpilot/selfdrive/ui/mici/layouts/settings/driving.py", "openpilot/selfdrive/ui/mici/onroad/oniq_hud.py",
      "openpilot/selfdrive/ui/mici/onroad/oniq_navi_hud.py"})


if __name__ == "__main__":
  unittest.main()
