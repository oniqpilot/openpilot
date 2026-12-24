"""「앞차 출발」: when it speaks up, what it never covers, what it logs, and that the plan is the same with it on and off."""
import os
import subprocess
import sys
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import lead_depart
from openpilot.oniq.ko.event_texts import LEAD_DEPART_ALERT_TEXTS
from openpilot.oniq.lead_depart import LATER_S, LEAD_DEPART_ALERT, PARAM, QUIET_S, SHOW_S, WAIT_S, Departure, LeadDepart, LeadDepartAlert, Sample
from openpilot.oniq.settings.registry import SETTINGS
from openpilot.oniq.steer_alert import STEER_ALERT
from openpilot.oniq.tests.lead_rests import load, new_planner, play
from openpilot.selfdrive.selfdrived.events import EVENTS, Alert, AudibleAlert, EmptyAlert, Priority, VisualAlert
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.ui.soundd import Soundd, sound_list

# Prints the toggles on the driving page, the entries in its refresh list, then the setting before and after each of two taps.
TAP = """
import sys
from openpilot.common.prefix import OpenpilotPrefix
with OpenpilotPrefix():
  import raylib_nb as rl
  from openpilot.common.params import Params
  from openpilot.system.ui.lib.application import MousePos, gui_app
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("lead departure toggle")
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
  key = sys.argv[1]
  Params().put_bool(key, True, block=True)
  page = DrivingLayoutMici()
  toggles = [w for w in page._scroller.items if isinstance(w, BigParamControl) and w.param == key]
  seen = [Params().get_bool(key)]
  for _ in range(2 if toggles else 0):
    toggles[0]._handle_mouse_release(MousePos(0, 0))
    seen.append(Params().get_bool(key))
  print("RESULT", [len(toggles), sum(param == key for param, _ in page._refresh_toggles), *seen])
"""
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
    for gap in (10., 13., 14.5):
      s = Scene(gap=gap)
      s.drive(3)
      self.assertEqual(s.drive(1.5, v=1.), ["depart"])
    for gap in (1.5, 15.5):
      s = Scene(gap=gap)
      s.drive(3)
      self.assertEqual(s.drive(3, v=1.), [])
    s = Scene()
    s.drive(3)
    s.d += 3.  # radar jumps to a farther car that is moving
    self.assertEqual(s.drive(3, v=1.), [])

  def test_time_without_radar_does_not_count_toward_the_wait(self):
    s = Scene()
    s.drive(3)
    s.drive(.7, v=1.)  # the signs have held for less than the wait
    self.assertEqual(s.told, [])
    s.t, s.d, s.camera_d = s.t + .4, s.d + .4, s.camera_d + .4  # no message, then the same car where it should be
    self.assertEqual(s.drive(WAIT_S - .05, v=1.), [])
    self.assertEqual(s.drive(.2, v=1.), ["depart"])

  def test_radar_and_camera_must_follow_the_same_car_while_it_leaves(self):
    for v, camera_v in ((1., 3.), (1., 1.8), (3., 1.)):
      s = Scene()
      s.camera_d = 5.5
      s.drive(3)
      self.assertEqual(s.drive(3, v=v, camera_v=camera_v), [], (v, camera_v))
    s = Scene()  # the camera reads a car that pulls away somewhat slower
    s.drive(3)
    self.assertEqual(s.drive(1.5, v=1.5, camera_v=1.), ["depart"])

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
    self.sm.__getitem__.side_effect = lambda s: NS(longActive=self.engaged, shouldStop=self.held)
    self.a.rule.departure = Departure(0., 4., 1.)
    self.held, self.engaged, self.CS = True, True, NS(vEgo=0., gasPressed=False)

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

  def test_a_notice_that_waited_is_dropped_when_it_is_out_of_date(self):
    for change in (lambda: setattr(self, "held", False), lambda: setattr(self.a.rule.departure, "still_since", 1.),
                   lambda: setattr(self.a.rule, "departure", None)):
      self.setUp()
      self.update(STEER_ALERT)
      change()
      self.assertEqual([self.update() is LEAD_DEPART_ALERT for _ in range(200)].count(True), 0)
      self.assertFalse(self.a.shown)

  def test_a_notice_that_waits_outlives_one_slow_radar_frame_but_not_a_stopped_lead(self):
    for slow_frames, last_v, expected in ((1, 1., True), (4, 1., True), (1, 0., False)):
      with self.subTest(slow_frames=slow_frames, last_v=last_v):
        self.setUp()
        s = Scene()
        s.drive(3)
        self.assertEqual(s.drive(1.2, v=1.), ["depart"])
        self.a.rule = s.rule
        self.update(STEER_ALERT)
        shown = []
        for i in range(50):
          v, camera_v = (.25, 1.) if i < slow_frames else (last_v, last_v)
          s.drive(STEP, v=v, camera_v=camera_v)
          shown += [self.update() is LEAD_DEPART_ALERT for _ in range(5)]
        self.assertEqual(any(shown), expected)

  def test_a_notice_is_not_shown_while_the_lead_reads_as_standing(self):
    self.a.rule.departure.still_since = 1.
    self.assertIs(self.update(), EmptyAlert)
    self.a.rule.departure.still_since = None
    self.assertIs(self.update(), LEAD_DEPART_ALERT)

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
    filename, count, _ = sound_list[LEAD_DEPART_ALERT.audible_alert]
    self.assertEqual(count, 1)
    self.assertNotIn(filename, [f for sound, (f, _, _) in sound_list.items() if sound != LEAD_DEPART_ALERT.audible_alert])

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


class TestLater(unittest.TestCase):
  """The notice comes LATER_S after the departure. Rule and alert together, from the messages on."""

  def notice(self, seconds=8., **changes):
    """Seconds from the departure to the notice and how long it stays. changes: name=(from, to, value), in seconds after the departure."""
    s, a, departed, shown, log = Scene(), LeadDepartAlert(), None, [], []
    s.drive(3)
    a.rule, plan, control = s.rule, mock.MagicMock(shouldStop=True), NS(longActive=True)
    CS, sm = NS(vEgo=0., gasPressed=False, leftBlinker=False, rightBlinker=False), mock.MagicMock()
    radar = NS(leadTwo=NS(present=False, dRel=0.))
    sm.__getitem__.side_effect = lambda k: {"longitudinalPlan": plan, "carControl": control, "radarState": radar}.get(k, mock.MagicMock())
    with mock.patch.object(lead_depart.cloudlog, "event", side_effect=lambda _, **x: log.append(x)), mock.patch.object(lead_depart, "visible_red"):
      for frame in range(round(seconds * 100)):
        now = {} if departed is None else {k: v for k, (t0, t1, v) in changes.items() if t0 <= (frame - departed) / 100 < t1}
        CS.vEgo, CS.gasPressed = now.get("v_ego", 0.), now.get("gas", False)
        plan.shouldStop, control.longActive = now.get("plan_stop", True), now.get("engaged", True)
        current = STEER_ALERT if "other" in now else EmptyAlert
        sm.updated = {"radarState": frame % 5 == 0}
        if sm.updated["radarState"]:
          v = now.get("lead_v", 1.)
          s.t, s.d, s.camera_d = s.t + STEP, s.d + v * STEP, s.camera_d + v * STEP
        sample = Sample(s.t, CS.vEgo, CS.gasPressed, control.longActive, plan.shouldStop, (s.d, v, v), (s.camera_d, v))
        with mock.patch.object(Sample, "read", return_value=sample):
          on_screen = a.update(sm, CS, True, current) is LEAD_DEPART_ALERT
        if departed is None and log:
          departed = frame
        if on_screen:
          shown.append((frame - departed) / 100)
    self.assertEqual(log[0]["phase"], "depart")
    self.assertTrue(all(x["shown"] == bool(shown) for x in log if x["phase"] == "end"))
    return (shown[0], len(shown) / 100) if shown else None

  def test_later_and_for_its_full_time(self):
    self.assertEqual(self.notice(), (LATER_S, SHOW_S))

  def test_dropped_when_within_that_time(self):
    for name, changes in (("we set off", {"v_ego": (1., 9., .2)}), ("the driver presses the gas", {"gas": (1., 9., True)}),
                          ("only a tap", {"gas": (1., 1.1, True)}), ("the lead stops again", {"lead_v": (.7, 9., 0.)}),
                          ("disengaged", {"engaged": (1., 9., False)}), ("the plan has let go", {"plan_stop": (1.2, 9., False)})):
      with self.subTest(name):
        self.assertIsNone(self.notice(seconds=5., **changes))

  def test_kept_when_nothing_really_changed(self):
    self.assertEqual(self.notice(plan_stop=(.5, .8, False)), (LATER_S, SHOW_S))
    self.assertEqual(self.notice(lead_v=(.7, .8, .25)), (LATER_S, SHOW_S))

  def test_the_lead_stops_just_before_the_notice(self):
    self.assertIsNone(self.notice(seconds=5., lead_v=(1.3, 9., 0.)))

  def test_another_sound_still_comes_first(self):
    self.assertAlmostEqual(self.notice(other=(1., 1.2, True))[0], 1.2 + QUIET_S, delta=.03)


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
        heard = name in ("28", "68")
        self.assertTrue(shown > 30 if heard else shown == 0, shown)  # 1: the lead stopped again, 21: we set off before the notice was due
        self.assertGreater(len({p[0] for _, _, p in on}), 10)  # the planner did plan
        departs = [[c.kwargs for c in log if c.kwargs["phase"] == "depart"] for log in (logged_on, logged_off)]
        self.assertEqual([len(d) for d in departs], [1, 1])  # kept as data with the setting off as well
        self.assertEqual([d[0].pop("setting") for d in departs], [True, False])
        self.assertEqual(*departs)
        ends = [[c.kwargs["shown"] for c in log if c.kwargs["phase"] == "end"] for log in (logged_on, logged_off)]
        self.assertEqual((any(ends[0]), any(ends[1])), (heard and bool(ends[0]), False))


class TestSetting(unittest.TestCase):
  def test_on_by_default_and_on_the_phone(self):
    with OpenpilotPrefix():
      self.assertIs(Params().get_default_value(PARAM), True)
    setting = next(s for s in SETTINGS if s.key == PARAM)
    self.assertTrue(setting.visible(NS(has_long=True)))
    self.assertFalse(setting.visible(NS(has_long=False)))
    self.assertIn("red light", setting.description)

  def test_a_tap_on_the_comma_switches_it(self):
    env = dict(os.environ, SCALE="1", OFFSCREEN="1")  # a fresh process, as oniq/ko/render_check.py explains
    out = subprocess.run([sys.executable, "-c", TAP, PARAM], capture_output=True, text=True, env=env, timeout=120)
    self.assertEqual(out.returncode, 0, out.stderr[-3000:])
    self.assertIn("RESULT [1, 1, True, False, True]", out.stdout)

  def test_selfdrived_follows_the_setting_while_running(self):
    with OpenpilotPrefix():
      params, stop = Params(), threading.Event()
      d = NS(params=params, _personality_param=None, lead_depart_on=None)
      thread = threading.Thread(target=SelfdriveD.params_thread, args=(d, stop), daemon=True)
      thread.start()
      try:
        for value in (True, False, True):
          params.put_bool(PARAM, value, block=True)
          deadline = time.monotonic() + 5
          while d.lead_depart_on is not value and time.monotonic() < deadline:
            time.sleep(.02)
          self.assertIs(d.lead_depart_on, value)
      finally:
        stop.set()
        thread.join()


if __name__ == "__main__":
  unittest.main()
