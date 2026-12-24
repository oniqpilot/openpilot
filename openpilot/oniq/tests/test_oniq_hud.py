"""Carrot-style driving-screen extras (selfdrive/ui/mici/onroad/oniq_hud.py): display only, default off.

The pure helpers are checked on plain values. The OFF build is checked at the source: with OniqHudExtras unset (default
"0") the widget draws nothing and reads no message, so the driving screen is the stock one.
"""
import re
from datetime import datetime
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad.oniq_hud import blindspot_sides, clock_texts, lead_info


class TestOniqHud(OpenpilotTestCase):
  def test_param_default_is_off(self):
    self.assertFalse(Params().get_bool("OniqHudExtras"))
    self.assertIn('{"OniqHudExtras", {PERSISTENT, BOOL, "0"}}', (Path(BASEDIR) / "openpilot/common/params_keys.h").read_text())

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

  def test_off_draws_only_a_speed_bump_from_the_navi(self):
    src = (Path(BASEDIR) / "openpilot/selfdrive/ui/mici/onroad/oniq_hud.py").read_text()
    for name in ("_render", "render_edges"):
      body = re.search(rf"  def {name}\(.*?\n(.*?)(?=\n  def |\Z)", src, re.S).group(1)
      code = [line.strip() for line in body.split("\n") if line.strip() and not line.strip().startswith(('"""', '#'))]
      self.assertTrue(code[0].startswith("if not self.on"), name)
    # a speed bump shows without the extras since 1.0.21 (test_oniq_navi_hud test_bump_visible_without_full_navigation_or_extras), and the next turn
    # with its own setting (test_next_turn_has_its_own_setting); nothing else does
    navi = re.search(r"  def render_navi\(.*?\n(.*?)(?=\n  def |\Z)", src, re.S).group(1)
    off = re.search(r"    if not self\.on:\n(.*?\n      return)\n", navi, re.S).group(1)
    self.assertEqual([line.strip() for line in off.split("\n")],
                     ["self._sign = None", "if bump is not None or turn is not None:",
                      "self._navi_hud.render(rect, NaviView(bump=bump, turn=turn))", "return"])
    self.assertNotIn(".render(", navi[:navi.index("if not self.on:")])
    self.assertFalse(Params().get_bool("OniqHudExtras"))
