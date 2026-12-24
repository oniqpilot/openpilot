"""The log-only count of "we could probably go": what reads as green, which conditions it needs, and that it only logs."""
import math
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import lead_depart
from openpilot.oniq.go_count import LIGHT_AGE_MAX, Seen, missing
from openpilot.oniq.lead_depart import LeadDepartAlert, Sample
from openpilot.oniq.signal6 import green
from openpilot.oniq.signal6.green import GREEN, GREEN_LEFT, NOTHING, ONE, PAIR, RED, RED_LEFT, STOP, YELLOW, Reading, Publisher, read_light
from openpilot.selfdrive.selfdrived.events import EmptyAlert


def head(x, state=GREEN, y=60., w=26., score=.8):
  return (x, y, x + w, y + 9., state, score)


PAIR_BOXES = [head(150), head(230)]


class TestLight(unittest.TestCase):
  def test_states(self):
    for name, boxes, state in (
      ("two heads", PAIR_BOXES, PAIR), ("green with a left arrow", [head(150, GREEN_LEFT), head(230, GREEN_LEFT)], PAIR), ("one head", [head(150)], ONE),
      ("a left arrow read as two classes", [head(144, GREEN_LEFT), head(240), head(324)], ONE),
      ("three boxes on one head", [head(150), head(151), head(152, y=61.)], ONE), ("none", [], NOTHING),
      ("different heights", [head(150), head(230, y=120.)], ONE), ("one far, one near", [head(150), head(230, w=60.)], ONE),
      ("dark heads and pedestrian lights", [head(150, 5), head(230, 6)], NOTHING), ("a tall box", [(150, 60, 170, 80, GREEN, .8)], NOTHING),
    ):
      with self.subTest(name):
        self.assertEqual(read_light(boxes, 208.), state)

  def test_any_stop_colour_vetoes(self):
    for state in (RED, YELLOW, RED_LEFT):
      self.assertEqual(read_light([*PAIR_BOXES, head(1, state, w=12.)], 208.), STOP)

  def test_only_our_direction(self):
    self.assertEqual(read_light(PAIR_BOXES, 400.), ONE)
    self.assertEqual(read_light(PAIR_BOXES, 500.), NOTHING)
    self.assertEqual(read_light(PAIR_BOXES, math.nan), NOTHING)


class LightFile(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    p = mock.patch.object(green, "PATH", Path(tmp.name) / "light")
    p.start()
    self.addCleanup(p.stop)


class TestFile(LightFile):
  def test_streak_and_age(self):
    self.assertIsNone(green.latest())
    p, now = Publisher(), time.monotonic_ns()
    for i, (boxes, state, streak) in enumerate(((PAIR_BOXES, PAIR, 1), (PAIR_BOXES, PAIR, 2), ([head(150)], ONE, 1), (PAIR_BOXES, PAIR, 1))):
      p.update(now - 10**9 + i, boxes, 208.)
      light, age = green.latest()
      self.assertEqual(light, Reading(now - 10**9 + i, state, streak))
      self.assertTrue(1. <= age < 5.)

  def test_unusable_file(self):
    for text in ("", "1 pair", "x pair 2", "1 blue 2", f"{time.monotonic_ns() + 10**12} pair 2"):
      green.PATH.write_text(text)
      self.assertIsNone(green.latest(), text)


GOOD = {"lead_gap": 10., "lead_still": False, "second_gap": None, "model_stop": True, "plan_stop": True, "force_decel": False, "blinker": False,
        "light": (Reading(1, PAIR, 2), 1.)}


class TestConditions(unittest.TestCase):
  def test_all_hold(self):
    self.assertEqual(missing(Seen(**GOOD)), [])
    self.assertEqual(missing(Seen(**GOOD | {"second_gap": 9.5})), [])

  def test_each_is_needed(self):
    for change, name in (({"lead_gap": None}, "lead"), ({"lead_still": True}, "lead"), ({"second_gap": 8.}, "lane"), ({"model_stop": False}, "holder"),
                         ({"plan_stop": False}, "holder"), ({"force_decel": True}, "holder"), ({"blinker": True}, "blinker"),
                         ({"light": None}, "no_light"), ({"light": (Reading(1, PAIR, 2), LIGHT_AGE_MAX + .1)}, "no_light"),
                         ({"light": (Reading(1, PAIR, 1), 1.)}, "light"), *(({"light": (Reading(1, s, 5), 1.)}, "light") for s in (STOP, ONE, NOTHING))):
      with self.subTest(change):
        self.assertEqual(missing(Seen(**GOOD | change)), [name])


class TestLogged(LightFile):
  def play(self, light, setting=True, seconds=4.):
    """A lead 5 m ahead that leaves at 1.5 m/s after 3 s while the model holds us; then the driver presses the gas. Returns alerts and log."""
    alert, out, log, d = LeadDepartAlert(), [], [], 5.
    green.PATH.unlink(missing_ok=True)
    sm = {"radarState": NS(leadTwo=NS(present=False, dRel=0.)), "modelV2": NS(action=NS(shouldStop=True), frameId=7),
          "longitudinalPlan": NS(shouldStop=True, longitudinalPlanSource="e2e", aTarget=.02), "controlsState": NS(forceDecel=False),
          "carControl": NS(longActive=True)}

    class Sm(dict):
      updated = {"radarState": True}
    with mock.patch.object(lead_depart.cloudlog, "event", side_effect=lambda _, **x: log.append(x)):
      for i in range(round((3 + seconds) / .05)):
        v, gas = (1.5 if i >= 60 else 0.), i >= round((3 + seconds) / .05) - 2
        d += v * .05
        if light is not None:
          green.PATH.write_text(f"{time.monotonic_ns() - 10**9} {light} 3")
        with mock.patch.object(Sample, "read", return_value=Sample(100 + i * .05, 0., gas, True, True, (d, v, v), (d, v))):
          out.append(alert.update(Sm(sm), NS(gasPressed=gas, vEgo=0., leftBlinker=False, rightBlinker=False), setting, EmptyAlert).alert_type)
    return out, log

  def test_logged_once_with_the_light(self):
    _, log = self.play(PAIR)
    self.assertEqual([x["phase"] for x in log], ["depart", "could_go", "end"])
    self.assertEqual((log[0]["light"], log[1]["light"], log[1]["frame_id"]), (PAIR, PAIR, 7))
    self.assertEqual({x["light_lane"] for x in log}, {"not_tied"})
    self.assertGreater(log[1]["lead_gap"], log[1]["gap"])
    self.assertEqual((log[2]["could_go"], log[2]["why_not"]), (log[1]["after"], ""))

  def test_says_why_not(self):
    for light, why in ((STOP, "light"), (None, "no_light")):
      _, log = self.play(light)
      self.assertEqual([x["phase"] for x in log], ["depart", "end"])
      self.assertEqual((log[1]["could_go"], log[1]["why_not"]), (-1., why))

  def test_changes_no_alert(self):
    for setting in (True, False):
      self.assertEqual(self.play(PAIR, setting)[0], self.play(STOP, setting)[0])

  def test_the_file_is_read_only_while_a_lead_leaves(self):
    with mock.patch.object(green, "latest", return_value=None) as latest, OpenpilotPrefix():
      self.play(PAIR, seconds=.2)  # it has not opened 0.5 m yet
      latest.assert_not_called()


if __name__ == "__main__":
  unittest.main()
