"""「앞차 출발」: when it speaks up, what it never covers, what it logs, and that the plan is the same with it on and off."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import lead_depart
from openpilot.oniq.ko.event_texts import LEAD_DEPART_ALERT_TEXTS
from openpilot.oniq.lead_depart import LEAD_DEPART_ALERT, PARAM, QUIET_S, SHOW_S, WAIT_S, LeadDepart, LeadDepartAlert, Sample
from openpilot.oniq.settings.registry import SETTINGS
from openpilot.oniq.steer_alert import STEER_ALERT
from openpilot.oniq.tests.lead_rests import load, new_planner, play
from openpilot.selfdrive.selfdrived.events import EVENTS, Alert, AudibleAlert, EmptyAlert, Priority, VisualAlert
from openpilot.selfdrive.ui.soundd import Soundd, sound_list

ALERT_FIELDS = {"alertText1", "alertText2", "alertType", "alertSize", "alertStatus", "alertSound"}
STEP = 0.05


class Scene:
  """A lead 4 m ahead. drive() moves it away at a speed, seen by radar and by the camera."""

  def __init__(self, gap=4., **rule):
    self.rule, self.t, self.d, self.camera_d, self.told = LeadDepart(**rule), 100., gap, gap, []

  def drive(self, seconds, v=0., camera_v=None, **sample):
    camera_v = v if camera_v is None else camera_v
    for _ in range(round(seconds / STEP)):
      self.t += STEP
      self.d += v * STEP
      self.camera_d += camera_v * STEP
      s = {"v_ego": 0., "gas": False, "engaged": True, "held": True, "radar": (self.d, v, v), "camera": (self.camera_d, camera_v)} | sample
      if (x := self.rule.update(Sample(self.t, **s))) is not None:
        self.told.append(x)
    return [x["phase"] for x in self.told]


class TestRule(unittest.TestCase):
  def test_told_once_per_departure(self):
    s = Scene()
    self.assertEqual(s.drive(3), [])
    self.assertEqual(s.drive(.5 + WAIT_S - .1, v=1.), [])  # 0.5 m opened, then the wait
    self.assertEqual(s.drive(.3, v=1.), ["depart"])
    self.assertAlmostEqual(s.told[0]["gap"], 4., places=1)
    self.assertEqual(s.drive(5, v=1.), ["depart"])
    self.assertEqual(s.drive(1), ["depart", "end"])
    self.assertEqual(s.told[1]["why"], "lead_stopped")

  def test_a_lead_that_leaves_again_is_told_again(self):
    s = Scene(gap=3.)
    s.drive(3)
    s.drive(1.5, v=1.)
    s.drive(3)
    self.assertEqual(s.drive(1.5, v=1.), ["depart", "end", "depart"])

  def test_every_condition_is_needed(self):
    for name, before, leave in (("stood too briefly", {"seconds": 1}, {}), ("our plan lets go", {}, {"held": False}),
                                ("gas", {}, {"gas": True}), ("not engaged", {}, {"engaged": False}), ("we move", {}, {"v_ego": .2}),
                                ("camera sees it stand", {}, {"camera_v": 0.}), ("camera sees none", {}, {"camera": None}),
                                ("radar sees none", {}, {"radar": None})):
      with self.subTest(name):
        s = Scene()
        s.drive(**{"seconds": 3} | before)
        self.assertEqual(s.drive(3, v=1., **leave), [])

  def test_the_camera_needs_both_range_and_speed(self):
    for camera in ((9., 0.), (4., 1.)):  # farther but standing, moving but no farther
      s = Scene()
      s.drive(3)
      self.assertEqual(s.drive(3, v=1., camera=camera), [])

  def test_gap_limit_and_another_object(self):
    for gap in (1.5, 7.5):
      s = Scene(gap=gap)
      s.drive(3)
      self.assertEqual(s.drive(3, v=1.), [])
    s = Scene()
    s.drive(3)
    s.d += 3.  # radar jumps to a farther car that is moving
    self.assertEqual(s.drive(3, v=1.), [])

  def test_how_it_ended(self):
    for why, after in (("driver_gas", {"gas": True, "engaged": False}), ("own_start", {"v_ego": .3}), ("disengaged", {"engaged": False})):
      s = Scene()
      s.drive(3)
      s.drive(1.5, v=1.)
      s.drive(.1, v=1., **after)
      self.assertEqual(s.told[-1]["why"], why)
    s = Scene()
    s.drive(3)
    s.drive(25, v=1.)
    self.assertEqual(s.told[-1]["why"], "timeout")


class TestAlert(unittest.TestCase):
  def setUp(self):
    self.a = LeadDepartAlert()
    self.a.quiet_frames = int(QUIET_S * 100) + 1
    self.a.frames_left = int(SHOW_S * 100)
    self.sm = mock.MagicMock()
    self.sm.updated = {"radarState": False}
    self.sm.__getitem__.side_effect = lambda s: NS(longActive=self.engaged)
    self.engaged, self.CS = True, NS(vEgo=0., gasPressed=False)

  def update(self, current=EmptyAlert, on=True):
    return self.a.update(self.sm, self.CS, on, current)

  def test_shown_for_its_time(self):
    self.assertEqual([self.update() is LEAD_DEPART_ALERT for _ in range(310)].count(True), int(SHOW_S * 100))

  def test_never_replaces_another_alert_and_does_not_come_back(self):
    alerts = [STEER_ALERT] + [a for kinds in EVENTS.values() for a in kinds.values() if isinstance(a, Alert)]
    for alert in alerts:
      self.setUp()
      self.assertIs(self.update(), LEAD_DEPART_ALERT)
      self.assertIs(self.update(alert), alert)
      self.assertIs(self.update(), EmptyAlert)

  def test_waits_for_another_sound_to_finish(self):
    self.update(STEER_ALERT)
    shown = [self.update() is LEAD_DEPART_ALERT for _ in range(200)]
    self.assertEqual(shown.index(True), int(QUIET_S * 100))

  def test_gone_at_once_when_we_move_or_the_driver_acts(self):
    for change in (lambda: setattr(self.CS, "vEgo", .2), lambda: setattr(self.CS, "gasPressed", True), lambda: setattr(self, "engaged", False)):
      self.setUp()
      self.assertIs(self.update(), LEAD_DEPART_ALERT)
      change()
      self.assertIs(self.update(), EmptyAlert)
    self.setUp()
    self.update()
    self.assertIs(self.update(on=False), EmptyAlert)

  def test_lowest_priority_nothing_for_the_cluster_and_its_own_sound(self):
    self.assertEqual((LEAD_DEPART_ALERT.priority, LEAD_DEPART_ALERT.visual_alert), (Priority.LOWEST, VisualAlert.none))
    self.assertEqual((LEAD_DEPART_ALERT.alert_text_1,), LEAD_DEPART_ALERT_TEXTS)
    others = {a.audible_alert for kinds in EVENTS.values() for a in kinds.values() if isinstance(a, Alert)} | {STEER_ALERT.audible_alert}
    self.assertNotIn(LEAD_DEPART_ALERT.audible_alert, others)
    self.assertEqual(sound_list[LEAD_DEPART_ALERT.audible_alert][1], 1)

  def test_any_warning_starts_its_sound_over_ours(self):
    s = Soundd()
    longest = max(len(s.loaded_sounds[k]) for k, (_, count, _) in sound_list.items() if count == 1) / 48000
    self.assertLess(longest, QUIET_S)
    for sound in set(sound_list) - {AudibleAlert.complete, -1, -2}:
      s = Soundd()
      s.update_alert(AudibleAlert.complete)
      s.get_sound_data(4800)
      s.update_alert(sound)
      self.assertEqual((s.current_alert, s.current_sound_frame), (sound, 0))


class TestRecordedRests(unittest.TestCase):
  """Four rests of December 2026 drives: 1 and 28 we stayed, 21 our car followed, 68 the lead turned right on a red light."""

  @classmethod
  def setUpClass(cls):
    cls.rests = load()

  def test_the_plan_is_the_same_with_the_setting_on_and_off(self):
    for name, r in self.rests.items():
      with self.subTest(name), OpenpilotPrefix(), mock.patch.object(lead_depart.cloudlog, "event") as event:
        on, logged_on = play(r, True, new_planner(r)), event.call_args_list[:]
        event.reset_mock()
        off, logged_off = play(r, False, new_planner(r)), event.call_args_list[:]
        shown = 0
        for (_, a, plan_a), (_, b, plan_b) in zip(on, off, strict=True):
          self.assertEqual(plan_a, plan_b)
          for x, y in zip(a, b, strict=True):
            x, y = x.to_dict(), y.to_dict()
            shown += x["alertText1"] == LEAD_DEPART_ALERT.alert_text_1
            self.assertEqual(y["alertText1"], "")
            self.assertEqual({k: v for k, v in x.items() if k not in ALERT_FIELDS}, {k: v for k, v in y.items() if k not in ALERT_FIELDS})
        self.assertGreater(shown, 30)
        self.assertGreater(len({p[0] for _, _, p in on}), 10)  # the planner did plan
        departs = [[c.kwargs for c in log if c.kwargs["phase"] == "depart"] for log in (logged_on, logged_off)]
        self.assertEqual([len(d) for d in departs], [1, 1])  # kept as data with the setting off as well
        self.assertEqual([d[0].pop("setting") for d in departs], [True, False])
        self.assertEqual(*departs)
        ends = [[c.kwargs["shown"] for c in log if c.kwargs["phase"] == "end"] for log in (logged_on, logged_off)]
        self.assertEqual((any(ends[0]), any(ends[1])), (bool(ends[0]), False))


class TestSetting(unittest.TestCase):
  def test_on_by_default_and_on_the_phone(self):
    with OpenpilotPrefix():
      self.assertIs(Params().get_default_value(PARAM), True)
    setting = next(s for s in SETTINGS if s.key == PARAM)
    self.assertTrue(setting.visible(NS(has_long=True)))
    self.assertFalse(setting.visible(NS(has_long=False)))
    self.assertIn("red light", setting.description)


if __name__ == "__main__":
  unittest.main()
