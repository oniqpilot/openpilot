"""The driving-screen extras on the real screens (oniq/tests/hud_probe.py drives them in a fresh process).

Settings: the toggle is in the driving settings scroller, in its refresh list, and a tap persists OniqHudExtras.
Road view: with the param on, the real AugmentedRoadView draws the blind-spot bar, the navi items and the clock; with it off it
draws none of them, which is the stock screen. A lead car with an infinite closing speed does not break the render.
Navi: the curve is drawn, and a spot hides it.
"""
import functools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from openpilot.common.test import OpenpilotTestCase


@functools.cache
def probe(scenario: str) -> dict:
  with tempfile.TemporaryDirectory() as tmp:
    result = Path(tmp) / "result.json"
    out = subprocess.run([sys.executable, "-m", "openpilot.oniq.tests.hud_probe", scenario, "--out", str(result)],
                         capture_output=True, text=True, env=dict(os.environ), timeout=300)
    if out.returncode != 0:
      raise AssertionError(f"hud_probe {scenario} exited {out.returncode}:\n{out.stderr[-3000:]}")
    return json.loads(result.read_text(encoding="utf-8"))


class TestHudToggle(OpenpilotTestCase):
  def test_model_stop_visibility_taps_reopen_and_refresh(self):
    self.assertEqual(probe("model-stop"), {
      "stock_visible": False, "long_visible": True, "initial": True, "after_tap": False,
      "reopened": False, "after_second_tap": True, "refreshed": True,
    })

  def test_toggle_is_in_the_settings_and_persists(self):
    out = probe("toggle")
    self.assertEqual(out["in_scroller"], 1)
    self.assertTrue(out["refreshed"])
    self.assertEqual((out["before"], out["after_tap"], out["after_second_tap"]), (False, True, False))


class TestLightNotice(OpenpilotTestCase):
  def test_the_light_is_named_and_drawn(self):
    out = probe("light-notice")
    self.assertEqual({name: (len(r["texts"]), len(r["circles"]), len(r["line_xs"]) > 0) for name, r in out.items()}, {
      "green": (2, 1, False), "arrow": (2, 0, True), "both": (2, 1, True),
      "green_behind_car": (2, 0, False), "nothing": (0, 0, False), "off": (0, 0, False),
    })
    self.assertNotEqual(out["green"]["texts"], out["arrow"]["texts"])
    xs = [x for r in out.values() for x in r["line_xs"] + r["circles"]]
    self.assertTrue(all(536 - 72 <= x <= 536 for x in xs), xs)


class TestHudOnRoadView(OpenpilotTestCase):
  @property
  def road(self):
    return probe("road")

  def test_off_is_the_stock_screen(self):
    off = self.road["off"]
    self.assertEqual(off["bars"], [])
    self.assertEqual([t for t in off["texts"] if t not in ("openpilot", "unavailable", "waiting to start")], [])

  def test_on_draws_blindspot_bar_navi_and_clock(self):
    on = self.road["on"]
    self.assertEqual(len(on["bars"]), 1)  # the left blind-spot bar
    self.assertIn("60", on["texts"])  # the speed-limit sign
    self.assertIn("camera 80 300m", on["texts"])  # the camera warning, which hides the curve
    self.assertTrue(any(":" in t for t in on["texts"]))  # the clock

  def test_lead_car_is_drawn_and_an_infinite_closing_speed_does_not_crash(self):
    self.assertNotIn("98", self.road["on"]["texts"])  # vRel=-inf: no lead text, and the frame rendered
    finite = self.road["finite_lead"]["texts"]
    self.assertIn("98", finite)  # 30 m in feet
    self.assertIn("-11", finite)  # 5 m/s closing in mph


class TestCloseUpNote(OpenpilotTestCase):
  def test_says_that_closing_up_is_off_only_when_it_matters(self):
    self.assertEqual(probe("close-up"), {
      "warmup": [], "works": [], "rests": ["closer stop paused"], "rests_at_60": [], "rests_under_an_alert": [], "works_again": [],
      "ended": ["closer stop off for this drive"], "setting_off": [],
    })


class TestNaviDraw(OpenpilotTestCase):
  @property
  def navi(self):
    return probe("navi")

  def test_curve_is_drawn(self):
    self.assertEqual(self.navi["curve"]["texts"], ["curve 75 200m"])

  def test_spot_hides_the_curve(self):
    self.assertEqual(self.navi["spot_over_curve"]["texts"], ["camera 80 300m"])

  def test_limit_and_turn_and_nothing(self):
    self.assertEqual(self.navi["limit"]["texts"], ["60"])
    self.assertEqual(self.navi["turn"]["texts"], ["230m"])
    self.assertEqual(self.navi["nothing"]["texts"], [])


class TestNaviSubscription(OpenpilotTestCase):
  """Real Cap'n Proto oniqNavi messages (enums and all) through PubMaster -> SubMaster -> the real renderer."""
  def test_extras_read_real_oniq_navi_messages(self):
    out = probe("navi-live")
    self.assertTrue(out["before_publish"])  # no service up: nothing drawn, no crash
    self.assertEqual(out["limit_kph"], 70)
    self.assertIn("camera 80 300m", out["camera"]["texts"])
    self.assertIn("speed bump (map) 120m", out["bump"]["texts"])
    self.assertIn("school zone 30 250m", out["school"]["texts"])
    self.assertIn("curve 75 200m", out["curve"]["texts"])

  def test_turn_arrow_points_to_the_turn_side(self):
    out = probe("navi-live")
    # the arrow's stem x: the row starts at 18 px, the stem is on the side away from the turn
    for name, sign, cx in (("turn_left", -1, 18 + 42), ("turn_right", 1, 18 + 18)):
      self.assertEqual(out[name]["texts"], ["230m"], name)
      xs = out[name]["line_xs"]
      self.assertTrue(xs, name)
      far = max(xs, key=lambda x: abs(x - cx))
      self.assertEqual(1 if far > cx else -1, sign, name)
      self.assertEqual((min(xs), max(xs)), (36, 60), name)  # clear of the text at 70 px on both sides
