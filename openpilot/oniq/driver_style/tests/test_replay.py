import unittest
from dataclasses import replace

from openpilot.oniq.driver_style.observations import Observation
from openpilot.oniq.driver_style.replay import matched_following


class TestComparison(unittest.TestCase):
  def setUp(self):
    self.one = Observation("a", "1", True, True, True, "follow", 6, 21., 36.)
    self.two = replace(self.one, trip="b", speed_kph=72., distance_m=36.)
    self.latest = replace(self.one, trip="c", distance_m=26., speed_kph=48.)

  def test_common_static_gap_not_double_counted(self):
    score = matched_following([self.one, self.two], [self.latest], 1.45, 6.)
    self.assertEqual(score["observed_residual_s"], 1.5)
    self.assertEqual(score["measured_median_abs_error_m"], 0.)
    self.assertAlmostEqual(score["standard_median_abs_error_m"], .667)

  def test_do_not_extrapolate_or_convert_unknowns_to_zero(self):
    score = matched_following([self.one, self.two],
                               [replace(self.latest, speed_kph=80.), replace(self.latest, event="2", reviewed_road=False)], 1.45, 6.)
    self.assertEqual(score["test_pairs"], 1)
    self.assertEqual(score["overlap_pairs"], 0)
    self.assertNotIn("measured_median_abs_error_m", score)

  def test_separate_routes_even_if_one_changes_event_name(self):
    with self.assertRaises(ValueError):
      matched_following([self.one, self.two], [replace(self.one, event="3")], 1.45, 6.)
    self.assertEqual(matched_following([self.one, self.one], [self.latest], 1.45, 6.)["status"], "insufficient_trips")

  def test_held_out_data_cannot_affect_fit(self):
    a = matched_following([self.one, self.two], [self.latest], 1.45, 6.)
    b = matched_following([self.one, self.two], [replace(self.latest, distance_m=69.)], 1.45, 6.)
    self.assertEqual(a["observed_residual_s"], b["observed_residual_s"])
    self.assertNotEqual(a["measured_median_abs_error_m"], b["measured_median_abs_error_m"])
