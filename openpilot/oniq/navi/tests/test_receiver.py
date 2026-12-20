"""The receiver on synthetic frames: what it publishes, when, and what it must leave absent."""
import math
import unittest

from openpilot.oniq.navi.receiver import NaviReceiver
from openpilot.oniq.navi.tests.helpers import (Clock, camera_value, cluster_sign, hda, padding, position, profile,
                                               proshort_curve, segment, status_sign, stub)

PATH = 8
LIVE = (hda(link_class=0), position())  # 0x4A3 fresh + 0x4B4 live: navi_turn's own liveness inputs


def guided(clock: Clock, seconds: float = 0.5, v_ego: float = 0.0):
  clock.tick((segment(1, PATH),) + LIVE, v_ego)
  return clock.run(seconds, 0.2, LIVE, v_ego)


class TestTurn(unittest.TestCase):
  def test_left_turn_appears_after_one_second_and_counts_down(self):
    c = Clock()
    guided(c)
    c.tick((stub(PATH, 300, -90.0),) + LIVE, 10.0)
    out = c.run(0.9, 0.2, LIVE, 10.0)
    self.assertIsNone(out.turn)  # navi_turn waits 1 s for a neighbouring point
    out = c.run(0.2, 0.2, LIVE, 10.0)
    self.assertIsNotNone(out.turn)
    side, distance = out.turn
    self.assertEqual(side, 1)
    self.assertAlmostEqual(distance, 300 - 10.0 * 1.1, delta=0.5)
    out = c.run(10.0, 0.2, LIVE, 10.0)
    self.assertAlmostEqual(out.turn[1], 300 - 10.0 * 11.1, delta=0.5)

  def test_right_turn(self):
    c = Clock()
    guided(c)
    c.tick((stub(PATH, 200, 90.0),) + LIVE, 0.0)
    self.assertEqual(c.run(1.5, 0.2, LIVE).turn[0], 2)

  def test_no_turn_without_destination_guidance(self):
    c = Clock()
    c.tick((segment(0, PATH),) + LIVE)  # predicted path only
    c.run(0.5, 0.2, LIVE)
    c.tick((stub(PATH, 300, -90.0),) + LIVE)
    self.assertIsNone(c.run(2.0, 0.2, LIVE).turn)

  def test_slight_bend_and_uturn_angles_are_not_turns(self):
    for angle in (-30.0, 160.0):
      c = Clock()
      guided(c)
      c.tick((stub(PATH, 300, angle),) + LIVE)
      self.assertIsNone(c.run(2.0, 0.2, LIVE).turn, angle)

  def test_padding_keeps_the_route_and_reset_drops_the_turn(self):
    c = Clock()
    guided(c)
    c.tick((stub(PATH, 300, -90.0),) + LIVE)
    c.run(1.5, 0.2, LIVE)
    c.tick((padding(),) + LIVE)
    self.assertIsNotNone(c.run(0.5, 0.2, LIVE).turn)
    c.tick((segment(2, PATH),) + LIVE)
    self.assertIsNone(c.run(0.5, 0.2, LIVE).turn)

  def test_stale_position_hides_the_turn(self):
    c = Clock()
    guided(c)
    c.tick((stub(PATH, 300, -90.0),) + LIVE)
    c.run(1.5, 0.2, LIVE)
    self.assertIsNone(c.run(1.5, 0.2, (hda(),)).turn)  # 0x4B4 stopped: navi not live

  def test_freeway_link_class_is_not_a_city_turn(self):
    c = Clock()
    live = (hda(link_class=1), position())
    c.tick((segment(1, PATH),) + live)
    c.run(0.5, 0.2, live)
    c.tick((stub(PATH, 300, -90.0),) + live)
    self.assertIsNone(c.run(2.0, 0.2, live).turn)


class TestSigns(unittest.TestCase):
  def test_hda_limit_and_map_source(self):
    c = Clock()
    out = c.run(0.3, 0.2, (hda(limit=30, map_source=2),))
    self.assertTrue(out.hda_valid)
    self.assertEqual((out.hda_limit_kph, out.map_source, out.link_class), (30, 2, 0))
    out = c.run(2.5)  # no 0x4A3 for 2.5 s
    self.assertFalse(out.hda_valid)

  def test_cluster_and_status_signs_are_separate_and_expire(self):
    c = Clock()
    out = c.run(0.5, 0.1, (cluster_sign(50), status_sign(60)))
    self.assertEqual((out.cluster_kph, out.status_kph), (50, 60))
    out = c.run(1.2)
    self.assertEqual((out.cluster_kph, out.status_kph), (None, None))

  def test_no_sign_is_absent_not_zero(self):
    c = Clock()
    out = c.run(0.5, 0.1, (cluster_sign(0), status_sign(0)))
    self.assertEqual((out.cluster_kph, out.status_kph), (None, None))

  def test_0x380_only_from_the_24_byte_bus_1_frame(self):
    c = Clock()
    out = c.run(0.5, 0.1, (status_sign(60, bus=0, size=8),))
    self.assertIsNone(out.status_kph)


class TestSpots(unittest.TestCase):
  def test_control_camera_needs_guidance_or_matching_warning(self):
    c = Clock()
    out = c.tick((segment(0, PATH), position(), hda(limit=60), profile(camera_value(50), 80, PATH)))
    self.assertIsNone(out.control_camera)
    self.assertEqual(c.tick((hda(limit=50),)).control_camera.kph, 50)
    self.assertIsNotNone(c.tick((hda(limit=0),)).control_camera)
    self.assertIsNone(c.tick((segment(1, PATH + 1), hda(limit=50))).control_camera)
    self.assertTrue(c.tick((segment(1, PATH),)).control_camera.on_path)

  def test_section_requires_live_average(self):
    c = Clock()
    self.assertEqual(c.tick((hda(limit=80), position(avg=60))).section_kph, 80)
    self.assertEqual(c.tick((hda(limit=0), position(avg=60))).section_kph, 80)
    self.assertEqual(c.tick((position(avg=510),)).section_kph, 0)
    self.assertEqual(c.tick((hda(limit=80), position(avg=511))).section_kph, 0)
    self.assertEqual(c.tick((hda(limit=80), position(avg=60))).section_kph, 80)
    self.assertEqual(c.run(1.1, 0.2, (hda(limit=80),)).section_kph, 0)

  def test_camera_counts_down_and_drops_once_passed(self):
    c = Clock()
    guided(c)
    c.tick((profile(camera_value(50), 500, PATH),) + LIVE, 20.0)
    out = c.run(1.0, 0.2, LIVE, 20.0)
    self.assertIsNotNone(out.camera)
    self.assertEqual((out.camera.kph, out.camera.kind, out.camera.on_path), (50, 1, True))
    self.assertAlmostEqual(out.camera.distance, 500 - 20.0 * 1.01, delta=0.5)
    out = c.run(23.5, 0.2, LIVE, 20.0)  # 500 m ahead at 20 m/s: about 10 m left
    self.assertAlmostEqual(out.camera.distance, 500 - 20.0 * 24.51, delta=0.5)
    self.assertIsNone(c.run(1.0, 0.2, LIVE, 20.0).camera)
    self.assertEqual(sum(e["type"] == "camera" for e in c.out.events), 1)  # still listed for de-duplication

  def test_repeated_announcement_is_one_camera(self):
    c = Clock()
    guided(c)
    for _ in range(3):
      c.tick((profile(camera_value(50), 500, PATH),) + LIVE)
      c.run(0.3, 0.2, LIVE)
    self.assertEqual(sum(e["type"] == "camera" for e in c.out.events), 1)

  def test_bump_and_school_zone(self):
    c = Clock()
    guided(c)
    c.tick((profile(6, 120, PATH),) + LIVE)
    c.tick((profile(9, 400, PATH),) + LIVE)
    out = c.run(0.3, 0.2, LIVE)
    self.assertEqual((out.bump.kind, out.bump.kph), (6, 0))
    self.assertAlmostEqual(out.bump.distance, 120, delta=0.5)
    self.assertEqual((out.school_zone.kind, out.school_zone.kph), (9, 30))

  def test_camera_and_bump_in_one_can_event_are_both_kept(self):
    c = Clock()
    guided(c)
    out = c.tick((profile(camera_value(50), 300, PATH), profile(6, 120, PATH)) + LIVE)
    self.assertEqual(out.camera.kph, 50)
    self.assertAlmostEqual(out.camera.distance, 300, delta=0.5)
    self.assertAlmostEqual(out.bump.distance, 120, delta=0.5)

  def test_moved_camera_does_not_hide_a_nearer_one(self):
    c = Clock()
    guided(c)
    c.tick((profile(camera_value(50), 100, PATH),) + LIVE)
    c.tick((profile(camera_value(60), 110, PATH),) + LIVE)
    out = c.tick((profile(camera_value(50), 115, PATH),) + LIVE)  # the 50 camera moves past the 60 one
    self.assertEqual(out.camera.kph, 60)
    self.assertAlmostEqual(out.camera.distance, 110, delta=0.5)
    self.assertEqual([e["speed"] for e in out.events], [60, 50])

  def test_no_bump_on_a_freeway(self):
    c = Clock()
    live = (hda(link_class=1), position())
    c.tick((segment(1, PATH),) + live)
    c.tick((profile(6, 120, PATH),) + live)
    self.assertIsNone(c.run(0.3, 0.2, live).bump)

  def test_off_path_spot_is_marked(self):
    c = Clock()
    guided(c)
    c.tick((profile(camera_value(60), 300, PATH + 1),) + LIVE)
    self.assertFalse(c.run(0.3, 0.2, LIVE).camera.on_path)

  def test_route_reset_clears_spots(self):
    c = Clock()
    guided(c)
    c.tick((profile(camera_value(50), 500, PATH),) + LIVE)
    c.run(0.3, 0.2, LIVE)
    c.tick((segment(2, PATH),) + LIVE)
    self.assertIsNone(c.run(0.3, 0.2, LIVE).camera)


class TestCurve(unittest.TestCase):
  def test_curve_radius_sign_and_reference_speed(self):
    c = Clock()
    live = (hda(link_class=1), position())
    c.tick((segment(1, PATH),) + live)
    c.tick((proshort_curve(400, PATH, 511 + 50),) + live)  # R = 4.4 * 50 = 220 m, left
    out = c.run(0.3, 0.2, live)
    self.assertIsNotNone(out.curve)
    self.assertAlmostEqual(out.curve.curvature, 1 / 220.0, places=6)
    self.assertAlmostEqual(out.curve.ref_kph, math.sqrt(1.9 * 220.0) * 3.6, places=3)
    self.assertTrue(out.curve.road_allowed)
    self.assertAlmostEqual(out.curve.distance, 400, delta=0.5)

  def test_two_curves_in_one_can_event_are_both_kept(self):
    c = Clock()
    live = (hda(link_class=1), position())
    c.tick((segment(1, PATH),) + live)
    out = c.tick((proshort_curve(400, PATH, 511 + 50), proshort_curve(200, PATH, 511 - 50)) + live)
    self.assertAlmostEqual(out.curve.distance, 200, delta=0.5)
    self.assertEqual(len(c.rx.curves), 2)

  def test_curve_on_another_path_is_ignored(self):
    c = Clock()
    guided(c)
    c.tick((proshort_curve(400, PATH + 1, 511 - 50),) + LIVE)
    self.assertIsNone(c.run(0.3, 0.2, LIVE).curve)

  def test_second_segment_in_one_can_event_is_applied(self):
    c = Clock()
    guided(c)
    out = c.tick((segment(1, PATH), segment(1, PATH + 1)) + LIVE)
    self.assertEqual((out.segment_state, out.path_index), (1, PATH + 1))

  def test_route_state_lives_600_s_not_2_s(self):
    c = Clock()
    guided(c)
    out = c.run(30.0, 0.2, LIVE)  # no 0x4B9 for 30 s: 12.16 dropped the state after 2 s
    self.assertTrue(out.segment_valid)
    self.assertEqual((out.segment_state, out.path_index), (1, PATH))


class TestReceiverIsolation(unittest.TestCase):
  def test_other_buses_and_addresses_are_ignored(self):
    c = Clock()
    stray = [(0x4B9, b"\x00" * 8, 130), (0x123, b"\x00" * 8, 0), (0x4A3, hda()[1], 2)]
    out = c.run(0.5, 0.1, stray)
    self.assertFalse(out.hda_valid or out.segment_valid)

  def test_empty_frames_publish_nothing(self):
    out = Clock(NaviReceiver()).run(1.0)
    self.assertEqual((out.turn, out.camera, out.bump, out.curve, out.cluster_kph, out.status_kph), (None,) * 6)
    self.assertFalse(out.hda_valid or out.segment_valid)


if __name__ == "__main__":
  unittest.main()
