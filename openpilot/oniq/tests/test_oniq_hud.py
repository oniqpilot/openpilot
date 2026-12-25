"""Carrot-style driving-screen extras (selfdrive/ui/mici/onroad/oniq_hud.py): display only. The pure helpers, on plain values."""
from datetime import datetime

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad.oniq_hud import blindspot_sides, clock_texts, lead_info


class TestOniqHud(OpenpilotTestCase):
  def test_clock_texts_with_weekday(self):
    time_text, date_text = clock_texts(datetime(2026, 12, 18, 9, 5))  # a Friday
    self.assertEqual(time_text, "09:05")
    self.assertRegex(date_text, r"^12-18\(\w+\)$")

  def test_lead_info_metric(self):
    far = lead_info(True, 42.4, -4.0, True)
    self.assertEqual((far.distance, far.closing, far.level), ("42", "-14", 1))  # 10.6 s to contact: closing
    near = lead_info(True, 9.0, -4.0, True)
    self.assertEqual(near.level, 2)  # 2.25 s to contact

  def test_lead_info_steady_and_none(self):
    self.assertEqual(lead_info(True, 30.0, 0.2, True).closing, "")
    self.assertEqual(lead_info(True, 30.0, 0.2, True).level, 0)
    self.assertIsNone(lead_info(False, 30.0, 0.0, True))
    self.assertIsNone(lead_info(True, 0.0, 0.0, True))
    self.assertIsNone(lead_info(True, float("nan"), 0.0, True))
    self.assertIsNone(lead_info(True, 30.0, float("-inf"), True))  # round() of an infinite closing speed would raise
    self.assertIsNone(lead_info(True, 30.0, float("nan"), True))

  def test_lead_info_imperial(self):
    info = lead_info(True, 30.0, 5.0, False)
    self.assertEqual(info.distance, "98")  # 98.4 ft
    self.assertEqual(info.closing, "+11")  # 11.2 mph, opening

  def test_lead_distance_hysteresis(self):
    previous = lead_info(True, 3.49, 0.0, True)
    jitter = lead_info(True, 3.55, -2.0, True, previous)
    self.assertEqual((jitter.distance, jitter.closing, jitter.level), ("3", "-7", 2))
    changed = lead_info(True, 3.66, 0.0, True, jitter)
    self.assertEqual(changed.distance, "4")
    self.assertEqual(lead_info(True, 3.45, 0.0, True, changed).distance, "4")
    self.assertEqual(lead_info(True, 3.34, 0.0, True, changed).distance, "3")
    self.assertIsNone(lead_info(False, 3.5, 0.0, True, changed))
    self.assertEqual(lead_info(True, 1.12, 0.0, False, changed).distance, "4")
    self.assertEqual(lead_info(True, 1.04, 0.0, False, changed).distance, "3")

  def test_blindspot_sides(self):
    self.assertEqual(blindspot_sides(False, False, True, True), (0.0, 0.0))
    self.assertEqual(blindspot_sides(True, False, False, False), (0.45, 0.0))
    self.assertEqual(blindspot_sides(True, True, True, False), (1.0, 0.45))
