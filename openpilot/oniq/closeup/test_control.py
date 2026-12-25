"""Closing up behind a standing car, driven the way the planner drives it: one call per frame, the car follows the request."""
import itertools
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np

from openpilot.oniq.closeup import control
from openpilot.oniq.closeup.control import CloseUp, Motion, View
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState

DT = 0.05
STANDING = -0.05  # m/s^2, the plan's request at rest: the median of 139,682 recorded plans, never below -0.68


class Drive:
  """Our car behind a lead, with a camera result every 0.4 s."""
  def __init__(self, gap=6.0, camera_error=-0.3, approach=3.0):
    self.t, self.v, self.a, self.x = 0.0, 0.0, 0.0, 0.0
    self.lead_x, self.lead_v, self.radar_error, self.camera_error = gap, 0.0, 0.0, camera_error
    self.lead_y = 0.0
    self.empty, self.camera_on, self.view = True, True, None
    self.creep = 0.0  # m/s^2 the car adds to the request
    self.gas = self.brake = self.force_decel = self.reset = self.fcw = False
    self.radar, self.prob, self.model_accel, self.curvature = True, 0.99, -0.3, 0.0
    self.stopped, self.invalid = {}, ()  # inputs that no longer arrive: when their last message was made
    self.jump = 0.0  # m/s^2 the car gains when its brake lets go
    self.silent = 0.0  # m/s below which the wheels report nothing as it sets off
    self.let_go, self.released, self.heard = 0.0, 0.0, True  # s from the first request until the brake lets go
    self.sensor_error, self.sensor_on = 0.0, True
    self.asked, self.state = 0.0, LongCtrlState.pid  # the plan's request
    self.added = 0.0  # m/s^2 that BrakeFeedback adds to it on the way to the car
    self.own = None  # openpilot's request by speed, while it rolls to its stop
    self.close_up = CloseUp(lambda: self.view and View(*self.view), lambda: Motion(self.a + self.sensor_error, self.t) if self.sensor_on else None,
                            clock=lambda: self.t)
    self.plans = []
    if approach:
      self.v = 1.0
      for _ in range(round(approach / DT)):
        self.lead_x += DT
        self.step(accel=0.0)
      self.v = 0.0

  @property
  def gap(self):
    return self.lead_x - self.x

  def step(self, accel=None):
    if self.camera_on and (self.view is None or self.t - self.view[0] >= 0.4):
      self.view = (self.t, 0 if self.view is None else self.view[1] + 1, self.empty)
    lead = NS(present=self.radar, radar=self.radar, dRel=self.gap + self.radar_error, yRel=self.lead_y, vLead=self.lead_v)
    model = NS(action=NS(desiredAcceleration=self.model_accel),
               leadsV3=[NS(prob=self.prob, x=[self.gap + self.camera_error + control.RADAR_TO_CAMERA], v=[self.lead_v])])

    class SM(dict):
      valid = {s: s not in self.invalid for s in control.INPUTS}
      logMonoTime = {s: self.stopped.get(s, self.t)*1e9 for s in control.INPUTS}
    self.heard = self.v > self.silent or (self.heard and self.v > 0.0)
    wheels = self.v if self.heard else 0.01
    command = -2.0 if self.v == 0.0 else self.asked + self.added  # LongControl's hold at rest; the plan does not ask for that
    sm = SM(carState=NS(vEgo=wheels, aEgo=self.a, gasPressed=self.gas, brakePressed=self.brake),
            controlsState=NS(forceDecel=self.force_decel, longControlState=self.state),
            radarState=NS(leadOne=lead), modelV2=model, carControl=NS(currentCurvature=self.curvature, actuators=NS(accel=command)))
    plan = self.close_up.update(sm, DT, self.reset, self.fcw, self.asked)
    self.plans.append(plan)
    if self.own and accel is None:
      if plan is None and self.v > 0.0:
        accel = self.own(self.v)
      self.asked = accel if plan is None and accel is not None else STANDING if plan is None else plan.accel
      self.state = LongCtrlState.stopping if (self.v < 0.3 if plan is None else plan.should_stop) else LongCtrlState.pid
    a = accel if accel is not None else 0.0 if plan is None else plan.accel
    v = self.v
    if v == 0.0 and accel is None:
      self.released = self.released + DT if a > 0.0 else 0.0
    held = v == 0.0 and accel is None and self.released < self.let_go
    extra = self.creep if v > 0.0 else 0.0
    if self.jump and self.released:
      extra += self.jump * min(1.0, max(0.0, 2.0 - (self.released - self.let_go)))  # it fades a second after the brake let go
      self.released += DT if v > 0.0 else 0.0
    self.v = max(0.0, v + (a + extra) * DT) if not held and (plan is not None or accel is not None) else 0.0
    self.a = (self.v - v) / DT
    self.x += self.v * DT
    self.lead_x += self.lead_v * DT
    self.t += DT
    return plan

  def run(self, seconds):
    return [self.step() for _ in range(round(seconds / DT))]

  def crawling(self):
    self.run(3.0)
    assert self.v > 0.25
    return self


def rolling_in(gap=8.6, firmer=1.0):
  """openpilot on the way to its own stop, as recorded on 2026-12-24: it would rest 5.4 m behind."""
  d = Drive(gap, approach=0.0)
  d.v, d.own = 1.5, lambda v: firmer * float(np.interp(v, (0.3, 0.5, 0.6, 0.9, 1.5), (-0.14, -0.25, -0.31, -0.45, -0.6)))
  d.asked = d.own(d.v)
  return d


class TestCloseUp(unittest.TestCase):
  def setUp(self):
    self.events = []
    patcher = patch.object(control.cloudlog, 'event', side_effect=lambda name, **k: self.events.append(k))
    patcher.start()
    self.addCleanup(patcher.stop)

  def why(self):
    return [e['why'] for e in self.events if e['state'] == 'end']

  def test_closes_up_to_three_metres_at_a_crawl(self):
    for gap in (4.5, 6.0, 10.0, 13.0):
      self.events.clear()
      d = Drive(gap)
      speeds = []
      for _ in range(round(42 / DT)):
        d.step()
        speeds.append(d.v)
      self.assertTrue(2.9 < d.gap < 3.4, (gap, d.gap))
      self.assertLess(max(speeds), 0.35)
      self.assertEqual(self.why(), ['arrived'])
      self.assertIsNone(d.plans[-1])

  def test_it_stops_only_once_when_it_can_take_over_from_openpilots_stop(self):
    for gap, firmer in ((7.6, 1.0), (8.6, 1.0), (9.4, 1.0), (7.6, 1.2), (7.6, 1.4)):
      with self.subTest(gap=gap, firmer=firmer):
        self.events.clear()
        d = rolling_in(gap, firmer)
        way = []
        for _ in range(round(30 / DT)):
          before = d.asked
          plan = d.step()
          if plan:
            way.append((d.v, d.gap, d.asked - before))
        self.assertEqual(self.why(), ['arrived'])
        self.assertGreater(self.events[0]['speed'], control.STOP_SPEED if firmer == 1.0 else control.JUMPED)
        self.assertGreater(min(v for v, g, _ in way if g > 3.6), 0.25)
        self.assertLessEqual(max(abs(step) for *_, step in way), 1.5 * control.JERK * DT)  # from the first request on
        self.assertTrue(2.9 < d.gap < 3.4, d.gap)
        self.assertEqual(d.v, 0.0)

  def test_openpilot_finishes_a_stop_that_is_firm_or_far_or_not_proven_empty(self):
    cases = {
      'firm': lambda: rolling_in(6.6, firmer=3.0),
      'far, perhaps at a line': lambda: rolling_in(11.5),
      'someone there': lambda: self.changed(empty=False),
      'camera off': lambda: self.changed(camera_on=False),
      'the car ahead still rolls': lambda: self.changed(lead_v=0.3),
      'camera and radar disagree': lambda: self.changed(camera_error=-1.2),
      'a bend': lambda: self.changed(curvature=0.02),
    }
    for name, make in cases.items():
      with self.subTest(name):
        d = make()
        while d.v > 0.0:
          self.assertIsNone(d.step())

  def changed(self, **values):
    d = rolling_in()
    for name, value in values.items():
      setattr(d, name, value)
    return d

  def test_it_waits_until_openpilot_brakes_gently(self):
    for firmer in (1.5, 1.6):
      with self.subTest(firmer=firmer):
        d = rolling_in(7.6, firmer)
        plan = None
        while plan is None:
          self.assertGreater(d.v, 0.0)
          asked, plan = d.asked, d.step()
        self.assertGreaterEqual(asked, control.ACCEL_MIN)

  def test_it_does_not_take_over_once_the_stop_request_is_out(self):
    d = rolling_in()
    update = d.close_up.update

    def stopping(sm, *rest):
      sm['controlsState'].longControlState = LongCtrlState.stopping
      return update(sm, *rest)
    d.close_up.update = stopping
    while d.v > 0.0:
      self.assertIsNone(d.step())

  def test_taking_over_late_goes_on_from_openpilots_own_request(self):
    for added in (0.0, -0.1):  # LongControl keeps what BrakeFeedback adds and puts it on our request too
      with self.subTest(added=added):
        d = rolling_in()
        d.added, d.camera_on = added, False
        self.roll_to(d, 0.55)
        d.camera_on = True
        plan = None
        while plan is None:
          self.assertGreater(d.v, 0.0)
          before, plan = d.asked, d.step()
        self.assertLess(d.v, 0.45)
        self.assertAlmostEqual(plan.accel, before + control.JERK*DT, places=6)

  def roll_to(self, d, v):
    for _ in range(round(20 / DT)):
      if d.v <= v:
        return
      d.step()
    self.fail('it did not slow down')

  def test_another_car_on_the_way_in_voids_the_pictures(self):
    d = rolling_in()
    self.roll_to(d, 0.75)
    d.lead_x -= 0.6
    changed = d.t
    while d.step() is None:
      self.assertGreater(d.v, 0.0)
    self.assertGreaterEqual(d.t - DT - changed, control.REST_TIME - DT)

  def test_a_stop_it_could_not_take_over_is_closed_up_after_a_rest(self):
    d = rolling_in()
    d.camera_on = False
    self.roll_to(d, 0.3)
    d.camera_on = True
    while d.v > 0.0:
      self.assertIsNone(d.step())
    rested = d.t
    while d.step() is None:
      self.assertLess(d.t, 20.0)
    self.assertGreaterEqual(d.t - rested, control.REST_TIME - 4*DT)  # it counts from 0.02 m/s on
    d.run(25.0)
    self.assertEqual(self.why(), ['arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def test_a_danger_right_after_taking_over_brakes_firmly(self):
    d = rolling_in()
    while d.step() is None:
      self.assertGreater(d.v, 0.0)
    d.empty = False
    d.run(0.5)
    self.assertEqual(d.plans[-1].accel, control.FIRM)
    self.assertEqual(self.why(), ['camera sees something'])

  def test_a_car_that_speeds_up_after_taking_over_is_stopped(self):
    d = rolling_in()
    while d.step() is None:
      self.assertGreater(d.v, 0.0)
    d.run(3.0)
    d.v = 0.58
    d.step()
    self.assertEqual(self.why(), ['jumped'])

  def jumpy(self, gap, jump=0.6, let_go=0.45, late=3, silent=0.25):
    """A car as recorded on 2026-12-24: the brake lets go late, then it gains more than asked and the wheels are silent at first."""
    d = Drive(gap)
    d.jump, d.let_go, d.late, d.silent, d.creep = jump, let_go, late, silent, 0.05
    speeds = []
    for _ in range(round(45 / DT)):
      d.step()
      speeds.append(d.v)
    return d, max(speeds), [p.accel for p in d.plans if p]

  def test_a_car_that_jumps_as_its_brake_lets_go_is_caught(self):
    for gap in (4.4, 6.0, 10.0):
      for jump in (0.4, 0.6, 0.7):
        for let_go in (0.35, 0.45, 0.75):
          with self.subTest(gap=gap, jump=jump, let_go=let_go):
            self.events.clear()
            d, top, asked = self.jumpy(gap, jump, let_go)
            self.assertEqual(self.why(), ['arrived'])
            self.assertLessEqual(top, 0.45)
            self.assertGreaterEqual(min(asked), control.ACCEL_MIN)
            self.assertTrue(2.8 < d.gap < 3.5, d.gap)

  def test_wheels_that_stay_silent_end_it_quietly(self):
    d, top, asked = self.jumpy(8.0, silent=0.6)
    self.assertEqual(self.why(), ['no progress'])
    self.assertLessEqual(top, 0.45)
    self.assertLessEqual(max(asked), control.SET_OFF)
    self.assertGreater(d.gap, 7.0)

  def test_a_jump_too_hard_to_catch_ends_it_without_the_firm_brake(self):
    d, top, asked = self.jumpy(8.0, jump=0.9)
    self.assertEqual(self.why(), ['jumped'])
    self.assertGreaterEqual(min(asked), control.SOFT)
    self.assertLess(top, control.OVERSPEED)
    self.assertGreater(d.gap, 6.5)

  def test_the_jump_after_a_pause_is_caught_like_the_first(self):
    d = Drive(9.0)
    d.jump, d.let_go, d.silent, d.creep = 0.6, 0.45, 0.25, 0.05
    d.run(6.0)
    d.camera_on = False
    d.run(4.0)
    self.assertEqual(d.v, 0.0)
    d.camera_on, first = True, len(d.plans)
    speeds = []
    for _ in range(round(30 / DT)):
      d.step()
      speeds.append(d.v)
    asked = [p.accel for p in d.plans[first:] if p]
    self.assertEqual(self.why(), ['arrived'])
    self.assertLessEqual(max(speeds), 0.45)
    self.assertAlmostEqual(asked[next(k for k, x in enumerate(asked) if x > 0.0)], control.JERK*DT, places=3)

  def test_the_wheels_alone_still_stop_a_jump_the_sensor_does_not_show(self):
    d = Drive(8.0)
    d.jump, d.let_go, d.late, d.silent = 0.6, 0.45, 3, 0.25
    d.close_up.read_motion = lambda: Motion(0.0, d.t)
    d.run(12.0)
    self.assertEqual(self.why(), ['jumped'])
    self.assertEqual(d.v, 0.0)
    self.assertGreater(d.gap, 2.8)

  def test_a_brake_that_does_not_let_go_is_not_asked_for_more(self):
    d = Drive(6.0)
    d.let_go = 99.0
    d.silent = 0.3
    plans = [p for p in d.run(20.0) if p]
    self.assertEqual(self.why(), ['no progress'])
    self.assertEqual(max(p.accel for p in plans), control.SET_OFF)
    self.assertLess(len(plans) * DT, control.SILENT_TIME + 0.2)
    self.assertEqual(d.v, 0.0)

  def test_a_bump_at_rest_does_not_raise_the_request(self):
    d = Drive(6.0)
    d.let_go, d.silent = 99.0, 0.3
    while d.close_up.phase != control.Phase.crawl:
      d.step()
    d.run(0.2)
    d.sensor_error = 0.4
    d.run(0.1)
    d.sensor_error = 0.0
    d.run(4.0)
    self.assertLessEqual(max(p.accel for p in d.plans if p), control.SET_OFF)
    self.assertEqual(self.why(), ['no progress'])

  def test_it_needs_the_sensor(self):
    d = Drive(6.0)
    d.sensor_on = False
    self.assertEqual(set(d.run(5.0)), {None})
    d = Drive(8.0).crawling()
    d.sensor_on = False
    d.run(3.0)
    self.assertEqual(self.why(), ['old input'])
    self.assertEqual(d.v, 0.0)
    d = Drive(8.0).crawling()
    d.close_up.read_motion = lambda t=d.t: Motion(0.0, t)  # its last message stays
    self.events.clear()
    d.run(3.0)
    self.assertEqual(self.why(), ['old input'])

  def follows(self, d):
    """The end is over: openpilot has the car, and keeps it when the car ahead drives off."""
    self.assertEqual(d.v, 0.0)
    self.assertEqual(d.close_up.phase, control.Phase.wait)
    self.assertIsNone(d.plans[-1])
    d.lead_v = 2.0
    self.assertEqual(set(d.run(3.0)), {None})

  def test_a_sensor_that_reads_too_much_does_not_keep_the_car(self):
    for error in (0.05, 0.085, 0.1, 0.15):
      with self.subTest(error=error):
        self.events.clear()
        d = Drive(6.0)
        d.sensor_error = error
        d.run(40.0)
        self.assertEqual(self.why(), ['arrived'])
        self.follows(d)

  def test_a_sensor_that_stops_on_a_high_value_does_not_keep_the_car(self):
    for value in (0.1, 0.3, 0.7, None):
      for jump in (0.0, 0.6):
        with self.subTest(value=value, jump=jump):
          self.events.clear()
          d = Drive(8.0)
          d.jump, d.let_go, d.silent = jump, 0.45, 0.25 if jump else 0.0
          while d.v < 0.15:
            d.step()
          last = None if value is None else Motion(value, d.t)
          d.close_up.read_motion = lambda last=last: last
          d.run(5.0)
          self.assertEqual(self.why(), ['old input'])
          self.assertGreater(d.gap, 7.0)
          self.follows(d)

  def test_an_old_sensor_value_is_not_added_up(self):
    d = Drive(8.0).crawling()
    v = d.close_up.v
    self.assertGreater(d.close_up.rolling(0.01, Motion(0.7, d.t), DT), v)
    v = d.close_up.v
    self.assertEqual(d.close_up.rolling(0.01, Motion(0.7, d.t - control.FRESH - DT), DT), v)

  def test_a_pause_comes_to_rest_with_a_sensor_that_reads_too_much(self):
    d = Drive(9.0)
    d.sensor_error = 0.12
    d.run(5.0)
    d.camera_on = False
    d.run(4.5)
    self.assertEqual(d.v, 0.0)
    self.assertTrue(d.plans[-1].should_stop)
    d.camera_on = True
    d.run(40.0)
    self.assertEqual(self.why(), ['arrived'])
    self.follows(d)

  def test_a_sensor_that_reads_too_much_or_stops_does_not_keep_the_car_after_taking_over(self):
    for error in (0.05, 0.085, 0.1, 0.15):
      with self.subTest(error=error):
        self.events.clear()
        d = rolling_in()
        d.sensor_error = error
        d.run(40.0)
        self.assertGreater(self.events[0]['speed'], control.STOP_SPEED)
        self.assertEqual(self.why(), ['arrived'])
        self.follows(d)
    for value in (0.1, 0.3, 0.7, None):
      with self.subTest(value=value):
        self.events.clear()
        d = rolling_in()
        while d.step() is None:
          self.assertGreater(d.v, 0.0)
        last = None if value is None else Motion(value, d.t)
        d.close_up.read_motion = lambda last=last: last
        d.run(6.0)
        self.assertEqual(self.why(), ['old input'])
        self.follows(d)

  def test_silent_wheels_just_after_the_jump_are_not_rest(self):
    d = Drive(8.0)
    d.jump, d.let_go, d.silent = 0.6, 0.45, 0.6
    while d.v < 0.15:
      d.step()
    d.empty = False
    while not self.why():
      d.step()
    self.assertGreater(d.v, 0.1)
    d.run(round(d.v / -control.FIRM, 1))  # until it stands; Drive stops at once without a request
    self.assertEqual(d.plans[-2:], [control.Plan(control.FIRM, False)]*2)
    d.run(2.0)
    self.follows(d)

  def test_does_not_start(self):
    cases = {
      'someone in between': {'empty': False},
      'radar only sees it far away': {'lead_x': 20.0},
      'already close': {'lead_x': 3.6},
      'the car ahead rolls': {'lead_v': 0.3},
      'no radar': {'radar': False},
      'model does not see it': {'prob': 0.5},
      'model sees something 2 m nearer': {'camera_error': -2.0},
      'driver brakes': {'brake': True},
      'not engaged': {'reset': True},
      'driver does not respond': {'force_decel': True},
      'the wheel is turned': {'curvature': -0.01},
      **{f'{s} stopped': {'stopped': {s: 0.0}} for s in control.INPUTS},
      **{f'{s} not valid': {'invalid': (s,)} for s in control.INPUTS},
    }
    for name, change in cases.items():
      with self.subTest(name):
        d = Drive()
        for k, v in change.items():
          setattr(d, k, d.x + v if k == 'lead_x' else v)
        self.assertEqual(set(d.run(5.0)), {None})

  def test_does_not_start_without_a_camera_result(self):
    d = Drive()
    d.camera_on, d.view = False, None
    self.assertEqual(set(d.run(5.0)), {None})

  def test_one_old_result_is_not_three(self):
    d = Drive()
    d.close_up.read_view = lambda: View(d.t - 0.1, 7, True)
    self.assertEqual(set(d.run(5.0)), {None})

  def test_engaging_at_rest_does_not_start_it(self):
    self.assertEqual(set(Drive(approach=0).run(8.0)), {None})

  def test_dangers_brake_firmly_and_stay_stopped(self):
    cases = {
      'camera sees something': {'empty': False},
      'radar nearer': {'radar_error': -0.6},
      'model nearer': {'camera_error': -2.0},
      'model brakes': {'model_accel': -2.0},
      'fcw': {'fcw': True},
      'model lost the car': {'camera_error': float('nan')},
    }
    normal = {'empty': True, 'radar_error': 0.0, 'camera_error': -0.3, 'model_accel': -0.3, 'fcw': False}
    for why, change in cases.items():
      with self.subTest(why):
        self.events.clear()
        d = Drive(8.0).crawling()
        for k, v in change.items():
          setattr(d, k, v)
        x = d.x
        plans = d.run(1.2)
        self.assertEqual(self.why(), [why])
        self.assertEqual(min(p.accel for p in plans if p), control.FIRM)
        self.assertEqual(d.v, 0.0)
        self.assertLess(d.x - x, 0.45)
        for k, v in normal.items():
          setattr(d, k, v)
        self.assertEqual(set(d.run(8.0)), {None})

  def closing_up(self, how):
    """A car that closes up: on the frame after it took over, a second later, or having started from rest."""
    if how == 'from rest':
      return Drive(8.0).crawling()
    d = rolling_in()
    while d.step() is None:
      self.assertGreater(d.v, 0.0)
    d.run(0.0 if how == 'just taken over' else 1.0)
    return d

  def test_openpilots_own_hard_brake_goes_out_at_once_and_stays(self):
    for how in ('just taken over', 'a second later', 'from rest'):
      for own in (-1.0, -2.0, -3.5):
        for slowly in (False, True):
          with self.subTest(how=how, own=own, slowly=slowly):
            self.events.clear()
            d = self.closing_up(how)
            d.own, asked = None, -0.3
            while d.v > 0.0:
              before, asked = d.plans[-1].accel, max(own, asked - 0.1) if slowly else own
              d.asked = asked
              plan = d.step()
              if plan is None:  # it stands
                break
              if asked <= control.OWN_BRAKE:
                self.assertLessEqual(plan.accel, asked)
                self.assertLessEqual(plan.accel, before)
                self.assertFalse(plan.should_stop)  # with it LongControl would build up its own brake at 1 m/s^3
            self.assertLess(d.v, 0.02)
            if self.why() != ['openpilot brakes']:
              self.assertTrue(slowly)  # it stood before the request got there
              self.assertGreater(asked, control.OWN_BRAKE)

  def test_openpilots_hard_brake_is_not_eased_by_a_later_request_and_does_not_start_again(self):
    d = self.closing_up('a second later')
    d.own, d.asked = None, -1.4
    d.step()
    d.asked = -0.2
    while (plan := d.step()) is not None:
      self.assertLessEqual(plan.accel, -1.4)
    self.assertEqual(d.v, 0.0)
    self.assertEqual(set(d.run(12.0)), {None})
    self.assertEqual(self.why(), ['openpilot brakes'])

  def test_while_it_holds_openpilots_brake_more_goes_out_at_once_and_pedals_and_cancel_end_it(self):
    for change in ('more', 'gas', 'brake', 'reset', 'force_decel'):
      with self.subTest(change):
        d = self.closing_up('from rest')
        d.asked = -1.0
        self.assertEqual(d.step().accel, -1.0)
        self.assertGreater(d.v, 0.02)
        if change == 'more':
          d.asked = -3.0
          self.assertEqual(d.step().accel, -3.0)
        else:
          setattr(d, change, True)
          self.assertIsNone(d.step())

  def test_after_openpilots_brake_a_car_that_leaves_does_not_start_it_before_openpilot_drove(self):
    d = self.closing_up('from rest')
    d.asked = -2.0
    d.run(1.0)
    self.assertEqual(d.v, 0.0)
    d.asked, d.lead_v = -0.3, 1.0
    d.run(2.0)
    d.lead_v = 0.0
    self.assertEqual(set(d.run(12.0)), {None})
    d.v = 1.0
    for _ in range(round(1.0 / DT)):
      d.step(accel=0.0)
    d.v = 0.0
    self.assertNotEqual(set(d.run(4.0)), {None})

  def test_it_brakes_for_the_firmer_of_openpilot_and_a_danger(self):
    for own, firmest in ((-1.2, control.FIRM), (-2.5, -2.5)):
      for first in ('fcw', 'openpilot'):
        with self.subTest(own=own, first=first):
          d = self.closing_up('from rest')
          d.fcw, d.asked = first == 'fcw', own if first == 'openpilot' else -0.3
          d.step()
          d.fcw, d.asked = True, own
          self.assertEqual(d.step().accel, firmest)

  def test_openpilots_ordinary_requests_do_not_end_it(self):
    # Up to -0.50 was recorded while closing up. Noise short of the limit changes nothing at all.
    plain, noisy = self.closing_up('from rest'), self.closing_up('from rest')
    self.events.clear()
    for k in range(60):
      noisy.asked = control.OWN_BRAKE + (0.001, 0.05, 0.6)[k % 3]
      self.assertEqual(plain.step(), noisy.step())
    self.assertEqual(self.why(), [])
    noisy.asked = control.OWN_BRAKE - 0.001
    noisy.step()
    noisy.asked = control.OWN_BRAKE + 0.001
    self.assertLess(noisy.step().accel, control.OWN_BRAKE)
    self.assertEqual(self.why(), ['openpilot brakes'])

  def test_the_brake_reaches_the_car_below_the_stop_speed(self):
    # The last metre is rolled below 0.3 m/s, where a stop request would make LongControl ramp up from almost nothing.
    for when in ('rolling slowly', 'already stopping at the target'):
      with self.subTest(when):
        d = Drive(6.0).crawling()
        lc = LongControl(NS(openpilotLongitudinalControl=False, carFingerprint='', stopAccel=-2.0,
                            longitudinalTuning=NS(kiBP=[0.0], kiV=[0.0])))

        def request(plan, d=d, lc=lc):
          cs = NS(vEgo=d.v, vEgoRaw=d.v, aEgo=0.0, brakePressed=False, gasPressed=False, cruiseState=NS(standstill=False))
          for _ in range(5):
            out = lc.update(True, cs, plan.accel, plan.should_stop, (-3.5, 2.0))
          return out
        reached = (lambda d=d: d.v < 0.28) if when == 'rolling slowly' else (lambda d=d: d.close_up.phase == control.Phase.halt)
        while not reached():
          request(d.step())
        self.assertGreater(d.v, 0.1)
        d.view = (d.t, d.view[1] + 1, False)
        self.assertLessEqual(request(d.step()), control.FIRM)

  def test_a_lead_that_jumps_needs_a_new_rest_and_new_pictures(self):
    d = Drive(5.0)
    d.run(0.9)
    d.lead_x += 4.0
    waited = 0.0
    while d.step() is None:
      waited += DT
    self.assertGreaterEqual(waited, control.REST_TIME)
    self.assertLess(waited, 3.0)

  def test_pictures_from_before_the_jump_do_not_count(self):
    d = Drive(5.0)

    def late():  # a new result every 0.2 s, each of a picture taken 0.8 s before
      count = round(d.t / DT) // 4
      return View(count*0.2 - 0.8, count, True)
    d.close_up.read_view = late
    d.run(0.9)
    d.lead_x += 4.0
    waited = 0.0
    while d.step() is None:
      waited += DT
    self.assertGreater(waited, 0.8 + 2*0.2 - DT)

  def test_engaging_again_after_an_arrival_does_not_start_it(self):
    d = Drive(6.0)
    d.run(20.0)
    self.assertEqual(self.why(), ['arrived'])
    d.reset = True
    d.run(1.0)
    d.lead_x += 1.5
    d.run(1.0)
    d.reset = False
    self.assertEqual(set(d.run(8.0)), {None})

  def test_a_lost_camera_result_or_lead_stops_it(self):
    for why, change in {'camera result missing': {'camera_on': False}, 'radar lost the car': {'radar': False}}.items():
      with self.subTest(why):
        self.events.clear()
        d = Drive(8.0).crawling()
        for k, v in change.items():
          setattr(d, k, v)
        d.run(8.0)
        self.assertEqual(self.why(), [why])
        self.assertEqual(d.v, 0.0)

  def test_two_reasons_together_are_never_softer_than_either(self):
    # reason: (its brake, what it reads, what makes it true). Two that need the same reading to differ cannot be true together.
    reasons = {
      'fcw': (control.FIRM, {'fcw': True}),
      'camera sees something': (control.FIRM, {'empty': False}),
      'radar nearer': (control.FIRM, {'radar_error': -6.0}),
      'model nearer': (control.FIRM, {'camera_error': -6.5}),
      'model brakes': (control.FIRM, {'model_accel': -2.0}),
      'too fast': (control.FIRM, {'v': 0.8}),
      'model lost the car': (control.FIRM, {'camera_error': float('nan')}),
      **{f'old input: {s}': (control.SOFT, {f'stopped {s}': True}) for s in control.INPUTS},
      'radar lost the car': (control.SOFT, {'radar': False, 'radar_error': 0.0, 'lead_v': 0.0}),
      'way bends': (control.SOFT, {'curvature': 0.02, 'radar': True}),
      'no progress': (control.SOFT, {'time': 60.0}),
      'camera result missing': (control.SOFT, {'pause': 6.0}),
      'arrived': (None, {'v': 0.25, 'start_gap': 2.9}),  # None: eases in, nothing is wrong
      'pause, old picture': (None, {'age': 1.0}),
      'pause, lost result': (None, {'skipped': 1}),
      'car ahead leaves': (0.0, {'lead_v': 0.6}),
    }

    def brake(change):
      d = Drive(8.0).crawling()
      d.close_up.accel = 0.0  # at an even speed
      for k, v in change.items():
        if k.startswith('stopped '):
          d.stopped[k.split()[1]] = 0.0
        elif k == 'start_gap':
          d.close_up.start_gap = d.close_up.travel + v
        elif k in ('time', 'pause'):
          setattr(d.close_up, k, v)
        else:
          setattr(d, k, v)
      d.view = (d.t - change.get('age', 0.0), d.view[1] + 1 + change.get('skipped', 0), d.empty)
      plan = d.step()
      return 0.0 if plan is None else plan.accel
    pairs = 0
    alone = {why: brake(change) for why, (_, change) in reasons.items()}
    for a, (brake_a, change_a) in reasons.items():
      with self.subTest(a):
        if brake_a is None:
          self.assertTrue(control.SOFT < alone[a] < 0.0, alone[a])
        else:
          self.assertEqual(alone[a], brake_a)
      for b, (_, change_b) in reasons.items():
        if {a, b} == {'arrived', 'car ahead leaves'}:
          continue  # the one pair where neither is a hazard: openpilot follows the car
        if a < b and all(change_a[k] == change_b[k] for k in change_a.keys() & change_b.keys()):
          pairs += 1
          with self.subTest(a, and_=b):
            self.assertLessEqual(brake(change_a | change_b), min(alone[a], alone[b]) + 1e-9)
    self.assertGreater(pairs, 180)

  def test_a_car_that_leaves_during_a_pause_is_followed_with_the_next_picture_or_at_rest(self):
    for camera in (True, False):
      with self.subTest(camera):
        self.events.clear()
        d = Drive(8.0).crawling()
        self.late_camera(d, 0.1)
        d.camera_on, d.lead_v = False, 0.6
        self.assertIsNotNone(d.step())
        d.camera_on = camera
        plans = d.run(control.MISSING_TIME - 1.0)
        self.assertIsNone(plans[-1])
        self.assertEqual(plans[0] is None, camera)
        self.assertEqual(self.why(), ['car ahead leaves'])

  def test_openpilot_follows_a_car_that_leaves_as_we_arrive(self):
    d = Drive(8.0).crawling()
    while not (d.gap <= control.TARGET + control.COAST and d.v < control.STOP_SPEED):
      d.step()
    self.assertEqual(self.why(), [])
    d.lead_v = 0.6
    self.assertIsNone(d.step())
    self.assertEqual(self.why(), ['car ahead leaves'])

  def test_the_brake_eases_in_and_out_when_nothing_is_wrong(self):
    d = Drive(8.0)
    while d.close_up.phase != control.Phase.crawl:
      d.step()
    requests, steps = [], []
    for k in range(round(30.0 / DT)):
      d.camera_on = not 40 < k < 100  # one long pause on the way
      plan = d.step()
      if plan is None:
        break
      requests.append(plan.accel)
      if d.v >= 0.02 and len(requests) > 1:  # at rest the request is free to change
        steps.append(abs(requests[-1] - requests[-2]))
    self.assertEqual(self.why(), ['arrived'])
    self.assertEqual(self.events[-1]['pauses'], 1)
    self.assertLessEqual(max(steps), 1.2*control.JERK*DT)
    self.assertGreater(min(requests), control.SOFT)

  def test_a_pause_stops_a_car_that_slows_less_than_asked(self):
    for creep in (0.0, 0.12, 0.22):
      with self.subTest(creep):
        d = Drive(9.0)
        d.creep = creep
        d.run(4.0)
        d.camera_on = False
        while d.close_up.pause == 0.0:
          d.step()
        x = d.x
        d.run(3.0)
        self.assertLess(d.x - x, 0.8)
        self.assertEqual(d.v, 0.0)
        self.assertEqual(self.why(), [])

  def test_a_pause_with_too_little_distance_left_brakes_at_once(self):
    for left, at_once in ((4.5, False), (3.2, True)):
      with self.subTest(left):
        d = Drive(8.0).crawling()
        d.lead_x = d.x + left
        d.close_up.start_gap = d.close_up.travel + left
        d.camera_on, d.view = False, (d.t - 1.0, *d.view[1:])
        self.assertEqual(d.step().accel == control.SOFT, at_once)

  def test_the_stop_request_at_arrival_waits_until_nothing_pulls(self):
    d = Drive(6.0).crawling()
    d.lead_x = d.x + 3.34
    d.close_up.start_gap, d.close_up.accel, d.v = d.close_up.travel + 3.34, 0.05, 0.25
    plans = d.run(3.0)
    self.assertGreater(plans[0].accel, control.ARRIVE)  # it eases in
    self.assertFalse(any(p.should_stop for p in plans if p))
    self.assertIsNone(plans[-1])  # at rest openpilot's own stop request holds the car
    self.assertEqual(self.why(), ['arrived'])

  def test_a_hazard_does_not_wait_for_the_easing(self):
    for when in ('pause', 'arrival'):
      with self.subTest(when):
        d = Drive(6.0).crawling()
        if when == 'pause':
          self.late_camera(d, 0.1)
        else:
          while d.close_up.phase != control.Phase.halt:
            d.step()
        d.fcw = True
        self.assertEqual(d.step(), control.Plan(control.FIRM, False))

  def test_old_input_and_a_bend_stop_it(self):
    cases = {f'{s} stopped': ('old input', {'stopped': s}) for s in control.INPUTS} | {'the wheel turns': ('way bends', {'curvature': 0.01})}
    for name, (why, change) in cases.items():
      with self.subTest(name):
        self.events.clear()
        d = Drive(8.0).crawling()
        for k, v in change.items():
          setattr(d, k, {v: d.t} if k == 'stopped' else v)
        d.run(3.0)
        self.assertEqual(self.why(), [why])
        self.assertEqual(d.v, 0.0)

  def test_a_result_that_never_arrived_breaks_the_row(self):
    started = {}
    for counts in ((10, 11, 12), (10, 12, 13), (10, 12, 13, 14)):
      d = Drive(6.0)
      d.camera_on = False
      plan = None
      for count in counts:
        d.view = (d.t, count, True)
        plan = d.run(0.4)[-1]
      started[counts] = plan is not None
    self.assertEqual(started, {(10, 11, 12): True, (10, 12, 13): False, (10, 12, 13, 14): True})

  def test_a_result_that_never_arrived_pauses_the_crawl(self):
    d = Drive(8.0).crawling()
    d.camera_on = False
    d.view = (d.t, d.view[1] + 2, True)
    before = d.plans[-1].accel
    self.assertLess(d.step().accel, before)
    self.assertGreater(d.close_up.pause, 0.0)

  def late_camera(self, d, seconds):
    d.camera_on = False
    d.run(control.VIEW_AGE)
    plans = d.run(seconds)
    d.camera_on = True
    return plans

  def test_a_late_camera_result_only_pauses_it(self):
    d = Drive(8.0).crawling()
    plans = self.late_camera(d, 0.2)
    self.assertLess(plans[-1].accel, 0.0)
    d.run(25.0)
    self.assertEqual(self.why(), ['arrived'])
    self.assertEqual(self.events[-1]['pauses'], 1)
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def test_after_a_long_pause_it_needs_as_many_new_empty_pictures_as_to_start(self):
    d = Drive(8.0).crawling()
    self.late_camera(d, 3.0)
    self.assertEqual(d.v, 0.0)
    count, x = d.view[1], d.x
    for _ in range(round(4.0 / DT)):
      if d.x == x:
        d.step()
    self.assertGreater(d.x, x)
    self.assertEqual(d.view[1] - count, control.VIEWS)
    d.run(25.0)
    self.assertEqual(self.why(), ['arrived'])

  def test_pictures_from_before_another_car_do_not_end_a_pause(self):
    d = Drive(6.0).crawling()
    self.late_camera(d, 0.1)
    d.camera_on = False
    changed = d.t
    d.lead_x += 3.0
    d.view = (changed - 0.2, d.view[1] + 1, True)  # taken before the change, delivered after it
    d.step()
    self.assertGreater(d.close_up.pause, 0.0)
    d.camera_on, taken = True, 0
    for _ in range(round(3.0 / DT)):
      count = d.view[1]
      d.step()
      taken += d.view[1] != count
      if d.close_up.pause == 0.0:
        break
    self.assertEqual(taken, control.VIEWS)

  def test_a_pause_is_not_a_lack_of_progress(self):
    d = Drive(6.0)
    while d.step() is None:
      pass
    d.camera_on, d.view = False, (d.t - control.VIEW_AGE, *d.view[1:])
    d.run(3.7)
    d.camera_on = True
    d.run(25.0)
    self.assertEqual(self.why(), ['arrived'])

  def test_dangers_end_a_pause(self):
    cases = {'radar nearer': {'radar_error': -0.6}, 'model nearer': {'camera_error': -2.0}, 'camera sees something': {'empty': False, 'camera_on': True}}
    for why, change in cases.items():
      with self.subTest(why):
        self.events.clear()
        d = Drive(8.0).crawling()
        self.late_camera(d, 0.1)
        d.camera_on = False
        for k, v in change.items():
          setattr(d, k, v)
        self.assertEqual(d.step().accel, control.FIRM)
        self.assertEqual(self.why(), [why])

  def test_pedals_and_disengaging_hand_back_on_the_same_frame(self):
    for change in ('gas', 'brake', 'reset', 'force_decel'):
      with self.subTest(change):
        d = Drive(8.0).crawling()
        setattr(d, change, True)
        self.assertIsNone(d.step())
        setattr(d, change, False)
        d.v = 0.0
        self.assertEqual(set(d.run(8.0)), {None})

  def test_openpilot_follows_a_car_that_leaves(self):
    d = Drive(8.0).crawling()
    d.lead_v = 0.6
    self.assertIsNone(d.step())
    self.assertEqual(self.why(), ['car ahead leaves'])

  def test_closes_up_again_when_the_car_ahead_rolled_on(self):
    d = Drive(6.0)
    d.run(15.0)
    d.lead_v = 1.0
    d.run(3.0)
    d.lead_v = 0.0
    d.run(20.0)
    self.assertEqual(self.why(), ['arrived', 'arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def left(self, rolled, change=None):
    """The car ahead leaves while we close up, rolls on that far and stands. change(d) happens on its way."""
    self.events.clear()
    d = Drive(8.0).crawling()
    d.lead_v = 1.0
    self.assertIsNone(d.step())
    self.assertEqual(self.why(), ['car ahead leaves'])
    for k in range(round(rolled / DT) - 1):
      if k == 10 and change:
        change(d)
      self.assertIsNone(d.step())
    d.lead_v = 0.0
    self.assertEqual(d.v, 0.0)  # openpilot held the car: it drove nowhere by itself
    return d

  def test_closes_up_again_behind_a_car_that_left_while_closing_up(self):
    d = self.left(3.0)
    waited = 0.0
    while d.step() is None and waited < 5.0:
      waited += DT
    self.assertGreaterEqual(waited, control.REST_TIME - DT)
    self.assertLess(waited, 3.0)
    d.run(40.0)
    self.assertEqual(self.why(), ['car ahead leaves', 'arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)
    self.assertEqual(set(d.run(8.0)), {None})

  def test_closes_up_each_time_the_car_ahead_leaves_and_stands(self):
    d = self.left(2.0)
    d.run(3.0)
    d.lead_v = 1.0
    d.run(2.0)
    d.lead_v = 0.0
    d.run(40.0)
    self.assertEqual(self.why(), ['car ahead leaves', 'car ahead leaves', 'arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def test_a_car_that_left_starts_nothing_unless_it_is_the_same_and_stands_farther_on(self):
    def out_of_sight(d):
      d.radar = False
      self.assertIsNone(d.step())
      d.radar = True

    cases = {
      'hardly rolled on': (0.8, None),
      'too far': (9.0, None),
      'radar goes over to another car': (2.0, lambda d: setattr(d, 'lead_x', d.lead_x + 1.5)),
      'radar goes over to a nearer one': (3.0, lambda d: setattr(d, 'lead_x', d.lead_x - 0.6)),
      'it turned off': (2.0, lambda d: setattr(d, 'lead_y', 1.0)),
      'it was out of sight': (2.0, out_of_sight),
    }
    for name, (rolled, change) in cases.items():
      with self.subTest(name):
        self.assertEqual(set(self.left(rolled, change).run(12.0)), {None})

  def test_after_a_car_left_every_other_condition_of_a_start_still_holds(self):
    cases = {
      'someone in between': {'empty': False},
      'no camera result': {'camera_on': False, 'view': None},
      'it rolls': {'lead_v': 0.25},
      'model does not see it': {'prob': 0.5},
      'model sees something nearer': {'camera_error': -2.15},
      'the wheel is turned': {'curvature': -0.01},
      'no sensor': {'sensor_on': False},
    }
    for name, change in cases.items():
      with self.subTest(name):
        d = self.left(2.0)
        for k, v in change.items():
          setattr(d, k, v)
        self.assertEqual(set(d.run(5.0)), {None})

  def test_pedals_and_disengaging_forget_the_car_that_left(self):
    for change in ('gas', 'brake', 'reset', 'force_decel'):
      with self.subTest(change):
        d = self.left(2.0)
        setattr(d, change, True)
        self.assertIsNone(d.step())
        setattr(d, change, False)
        self.assertEqual(set(d.run(8.0)), {None})

  def test_a_danger_as_the_car_ahead_leaves_is_no_leaving(self):
    d = Drive(8.0).crawling()
    d.lead_v, d.asked = 1.0, -1.5
    self.assertIsNotNone(d.step())
    d.run(2.0)
    d.lead_v, d.asked = 0.0, STANDING
    self.assertEqual(set(d.run(12.0)), {None})
    self.assertEqual(self.why(), ['openpilot brakes'])

  def seen_near(self, error=-1.4, rolled=6.2, change=None, near_error=-0.5):
    """We stand close behind a car, it rolls on and stands again, and from there the driving model reads it short by error."""
    self.events.clear()
    d = Drive(5.0, near_error)
    d.run(15.0)
    d.lead_v = 1.0
    for k in range(round(rolled / DT)):
      if k == round(rolled / DT) // 2:
        d.camera_error = error
        if change:
          change(d)
      self.assertIsNone(d.step())
    d.lead_v = 0.0
    self.events.clear()
    return d

  def test_a_car_once_measured_alike_from_near_is_closed_up_to_though_the_model_reads_it_short(self):
    """2026-12-25, 10:35: 55 s of standing 9.35 m behind a car we had stood 3.1 m behind, the model reading 1.1-1.5 m less than radar."""
    d = self.seen_near()
    self.assertTrue(9.2 < d.gap < 9.5, d.gap)
    d.run(3.0)
    self.assertEqual([e['state'] for e in self.events], ['start'])
    d.run(35.0)
    self.assertEqual(self.why(), ['arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def test_it_need_not_have_stood_near_a_car_to_know_it(self):
    d = Drive(7.0, approach=0.0)
    for error, seconds, lead_v in ((-0.5, 2.0, 12.0), (-1.4, 2.0, 13.5), (-1.4, 3.0, 12.0)):
      d.camera_error, d.lead_v, d.v = error, lead_v, 12.0
      for _ in range(round(seconds / DT)):
        self.assertIsNone(d.step(accel=0.0))
    while d.lead_v > 0.0:
      d.v = d.lead_v = max(0.0, d.lead_v - 2.0 * DT)
      self.assertIsNone(d.step(accel=0.0))
    self.assertGreater(d.gap, 9.0)
    d.run(3.0)
    self.assertEqual([e['state'] for e in self.events], ['start'])

  def test_a_car_never_measured_alike_from_near_needs_both_distances(self):
    self.assertEqual(set(Drive(9.4, -1.4).run(12.0)), {None})  # far away from the start
    for error in (-1.5, -2.5):  # radar on a truck's axle, its body nearer
      with self.subTest(error=error):
        self.assertEqual(set(Drive(5.0, error).run(12.0)), {None})
        self.assertEqual(set(self.seen_near(error, near_error=error).run(12.0)), {None})

  def test_the_two_distances_must_agree_for_a_second_and_from_near(self):
    for seconds, gap, starts in ((0.4, 7.0, False), (0.5, 7.8, False), (1.2, 7.0, True), (3.0, 8.5, False), (8.0, 2.7, False)):
      with self.subTest(seconds=seconds, gap=gap):
        self.events.clear()
        d = Drive(gap, approach=0.0)
        d.v = d.lead_v = 1.0
        for _ in range(round(seconds / DT)):
          d.step(accel=0.0)
        d.camera_error, d.lead_v = -1.4, 2.0
        while d.gap < 9.4:
          d.step(accel=0.0)
        d.v = d.lead_v = 0.0
        d.run(4.0)
        self.assertEqual(bool(self.events), starts)

  def test_a_car_known_from_near_is_forgotten_when_it_may_be_another(self):
    def for_a_step(name, value):
      def change(d):
        before = getattr(d, name)
        setattr(d, name, value)
        d.step()
        setattr(d, name, before)
      return change

    cases = {
      'out of sight': for_a_step('radar', False),
      'radar goes over to a farther car': lambda d: setattr(d, 'lead_x', d.lead_x + 0.6),
      'radar goes over to a nearer one': lambda d: setattr(d, 'lead_x', d.lead_x - 0.6),
      'radar goes over to one beside it': lambda d: setattr(d, 'lead_y', 1.0),
      'radar gives no side': lambda d: setattr(d, 'lead_y', float('nan')),
      'gas': for_a_step('gas', True),
      'brake': for_a_step('brake', True),
      'not engaged': for_a_step('reset', True),
    }
    for name, change in cases.items():
      with self.subTest(name):
        self.assertEqual(set(self.seen_near(change=change).run(12.0)), {None})

  def test_a_pedal_forgets_a_car_known_from_near_even_when_openpilot_drove_on_since(self):
    for change, starts in ((None, True), ('gas', False), ('brake', False), ('reset', False)):
      with self.subTest(change):
        d = self.seen_near()
        if change:
          setattr(d, change, True)
          d.step()
          setattr(d, change, False)
        d.v = d.lead_v = 1.0
        for _ in range(round(2.0 / DT)):
          self.assertIsNone(d.step(accel=0.0))
        d.v = d.lead_v = 0.0
        d.run(4.0)
        self.assertEqual(bool(self.events), starts)

  def test_a_good_moment_does_not_make_a_truck_known(self):
    """The model's error wanders for seconds. What counts is the whole time near this car, not its best second."""
    for body, starts in ((-0.5, True), (-1.5, False)):
      for period in (6.0, 11.0):
        with self.subTest(body=body, period=period):
          self.events.clear()
          d = Drive(5.5, body - 0.8, approach=0.0)
          d.v = d.lead_v = 1.0
          for k in range(round(33.0 / DT)):
            d.camera_error = body - 0.8*float(np.cos(2*np.pi*k*DT/period))
            d.step(accel=0.0)
          d.camera_error, d.lead_v = -1.5, 2.0
          while d.gap < 9.4:
            d.step(accel=0.0)
          d.v = d.lead_v = 0.0
          d.run(4.0)
          self.assertEqual(bool(self.events), starts)

  def test_short_readings_on_the_way_do_not_make_the_car_unknown(self):
    d = Drive(7.0, approach=0.0)  # near it for 2 s only
    d.v, d.lead_v = 1.0, 1.5
    while d.gap < 9.4:
      d.step(accel=0.0)
    d.v = d.lead_v = 0.0
    d.camera_error = -1.9
    d.run(20.0)
    self.assertEqual(self.why(), ['model nearer'])
    self.assertLess(self.events[-1]['gap'], control.KNOWN_FROM + 1.95)

  def test_input_that_stops_for_a_moment_forgets_a_car_known_from_near(self):
    def stop(d):
      d.stopped = {'radarState': -1.0}
      d.step()
      d.stopped = {}
    self.assertEqual(set(self.seen_near(change=stop).run(12.0)), {None})

  def test_a_car_that_left_may_go_from_one_side_to_the_other(self):
    def swing(d):
      d.lead_y = -0.5
      d.step()
      d.lead_y = 0.5
    d = self.left(3.0, swing)
    d.run(3.0)
    self.assertEqual([e['state'] for e in self.events], ['start', 'end', 'start'])

  def test_old_input_from_near_makes_no_car_known(self):
    for name in ('modelV2', 'radarState'):
      with self.subTest(name):
        self.events.clear()
        d = Drive(7.0, approach=0.0)
        d.stopped = {name: -1.0}
        d.v = d.lead_v = 1.0
        for _ in range(round(3.0 / DT)):
          d.step(accel=0.0)
        d.stopped, d.camera_error, d.lead_v = {}, -1.4, 2.0
        while d.gap < 9.4:
          d.step(accel=0.0)
        d.v = d.lead_v = 0.0
        self.assertEqual(set(d.run(4.0)), {None})

  def test_behind_a_car_known_from_near_every_other_condition_of_a_start_still_holds(self):
    cases = {
      'someone in between': {'empty': False},
      'no camera result': {'camera_on': False, 'view': None},
      'it rolls': {'lead_v': 0.25},
      'model does not see it': {'prob': 0.5},
      'model sees something more than 2 m nearer': {'camera_error': -2.1},
      'model gives no distance': {'camera_error': float('nan')},
      'the wheel is turned': {'curvature': -0.01},
      'no sensor': {'sensor_on': False},
    }
    for name, change in cases.items():
      with self.subTest(name):
        d = self.seen_near()
        for k, v in change.items():
          setattr(d, k, v)
        self.assertEqual(set(d.run(5.0)), {None})
    self.assertEqual(set(self.seen_near(rolled=11.5).run(12.0)), {None})  # too far
    d = Drive(5.0)
    d.run(15.0)
    d.lead_v = 1.0
    d.run(3.5)
    d.lead_v, d.camera_error = 0.0, -1.8  # less than 5 m ahead by the model
    self.assertLess(d.gap + d.camera_error, control.KNOWN_FROM)
    self.assertEqual(set(d.run(12.0)), {None})

  def test_on_the_way_to_a_car_known_from_near_the_model_counts_again_from_five_metres(self):
    d = self.seen_near()
    d.run(6.0)
    d.camera_error = -2.4  # short, but still more than 5 m ahead
    d.run(1.0)
    self.assertEqual(self.why(), [])
    for _ in range(round(20 / DT)):
      if not self.why():
        d.step()
    self.assertEqual(self.why(), ['model nearer'])
    self.assertEqual(d.plans[-1].accel, control.FIRM)
    self.assertAlmostEqual(d.gap + d.camera_error, control.KNOWN_FROM, delta=0.05)

  def drifting(self, d, to, rate=0.2):
    """The model reads shorter and shorter, m/s, until it ends."""
    for _ in range(round(25 / DT)):
      if self.why():
        return
      d.camera_error = max(to, d.camera_error - rate*DT)
      d.step()

  def test_a_reading_that_strays_past_the_limit_little_by_little_ends_as_softly_as_an_arrival(self):
    d = self.seen_near()
    d.run(6.0)
    self.drifting(d, -1.8)
    self.assertEqual(self.why(), ['model nearer'])
    self.assertLess(d.gap + d.camera_error, control.KNOWN_FROM + 0.05)
    x, plans = d.x, [d.plans[-2], d.plans[-1], *d.run(6.0)]
    requests = [p.accel for p in plans if p]
    self.assertGreaterEqual(min(requests), control.SOFT)
    self.assertLessEqual(max(abs(b - a) for a, b in itertools.pairwise(requests)), 1.5 * control.JERK * DT)
    self.assertEqual(d.v, 0.0)
    self.assertLess(d.x - x, 0.55)
    self.assertIsNone(d.plans[-1])

  def test_a_reading_that_dropped_brakes_firmly_on_the_same_frame_or_as_soon_as_it_counts(self):
    d = self.seen_near()
    d.run(6.0)
    d.camera_error -= 0.6  # still more than 5 m ahead
    d.run(2.0)
    self.assertEqual(self.why(), [])
    self.drifting(d, -2.0, rate=0.0)
    self.assertEqual(self.why(), ['model nearer'])
    self.assertEqual(d.plans[-1].accel, control.FIRM)

  def test_a_drop_during_the_soft_stop_brakes_firmly(self):
    d = self.seen_near()
    d.run(6.0)
    self.drifting(d, -1.8)
    d.run(0.3)
    self.assertGreater(d.v, 0.1)
    self.assertGreater(d.plans[-1].accel, control.SOFT)
    d.camera_error -= 0.6
    self.assertEqual(d.step().accel, control.FIRM)

  def test_another_car_in_radar_on_the_way_gets_the_firm_brake(self):
    for change in ({'lead_y': 1.0}, {'radar_error': 3.0}):
      with self.subTest(**change):
        d = self.seen_near(error=-1.9)
        d.run(6.0)
        self.assertEqual(self.why(), [])
        for k, v in change.items():
          setattr(d, k, v)
        self.assertEqual(d.step().accel, control.FIRM)
        self.assertEqual(self.why(), ['model nearer'])

  def test_a_drop_is_told_from_a_glide_by_how_much_it_falls_in_half_a_second(self):
    for fall, softly in ((0.8, True), (3.0, False)):  # m/s
      with self.subTest(fall=fall):
        d = self.seen_near()
        d.run(9.0)
        self.assertEqual(self.why(), [])
        start = d.camera_error
        for k in range(round(1.5 / DT)):
          if not self.why():
            d.camera_error = max(start - 0.9, start - fall*k*DT)
            d.step()
        self.assertEqual(self.why(), [] if d.gap + start - 0.9 >= control.KNOWN_FROM else ['model nearer'])
        self.drifting(d, d.camera_error, rate=0.0)
        self.assertEqual(self.why(), ['model nearer'])
        self.assertEqual(d.plans[-1].accel != control.FIRM, softly)

  def test_the_soft_stop_is_only_for_a_car_that_slows_as_asked(self):
    """A push of its own, as on a downhill the car layer does not cancel; the gentle brake goes to -0.5 only."""
    for creep in (-0.1, 0.0, 0.2, 0.33, 0.37, 0.4, 0.45, 0.5):
      for recovers in (False, True):  # the reading, right after the end
        with self.subTest(creep=creep, recovers=recovers):
          d = self.seen_near()
          d.creep = creep
          d.run(8.0)
          self.drifting(d, -1.8)
          self.assertEqual(self.why(), ['model nearer'])
          x = d.x
          if recovers:
            d.camera_error = -1.4
          brake = min(p.accel for p in [d.plans[-1], *d.run(6.0)] if p)
          self.assertEqual(brake < control.SOFT, creep > 0.35)
          self.assertEqual(d.v, 0.0)
          self.assertLess(d.x - x, 0.1 if creep > 0.35 else 0.65)

  def test_a_soft_stop_leaves_nothing_behind_for_the_next_way(self):
    d = self.seen_near()
    d.run(6.0)
    self.drifting(d, -3.0, rate=0.4)
    d.run(4.0)
    self.assertEqual((self.why(), d.v), (['model nearer'], 0.0))
    d.camera_error = -0.5
    d.v = d.lead_v = 1.0
    for _ in range(round(2.0 / DT)):
      d.step(accel=0.0)
    d.v = d.lead_v = 0.0
    self.events.clear()
    d.run(40.0)
    self.assertEqual(self.why(), ['arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def test_a_reading_that_strays_while_it_stops_for_another_reason_gets_the_firm_brake(self):
    for change, why in (({'curvature': 0.02}, 'way bends'), ({'v': 0.6}, 'jumped')):
      for creep in (0.0, 0.33, 0.48):
        with self.subTest(why, creep=creep):
          d = self.seen_near()
          d.creep = creep
          d.run(8.0)
          for k, v in change.items():
            setattr(d, k, v)
          x = d.x
          self.assertGreater(d.step().accel, control.FIRM)
          self.assertEqual(self.why(), [why])
          d.camera_error = -1.8
          while d.gap + d.camera_error >= control.KNOWN_FROM and d.v > 0.0:
            d.step()
          if d.v > 0.0:
            self.assertEqual(d.step().accel, control.FIRM)
          d.run(5.0)
          self.assertEqual(d.v, 0.0)
          self.assertLess(d.x - x, 0.6)

  def test_a_soft_stop_right_after_setting_off_from_a_pause_stays_soft(self):
    for seconds in np.arange(0.3, 1.5, 0.1):
      with self.subTest(seconds=round(float(seconds), 1)):
        d = self.seen_near()
        d.creep = 0.1
        d.run(9.0)
        self.late_camera(d, 2.5)
        self.assertEqual(d.v, 0.0)
        while d.v == 0.0:
          d.step()
        d.run(float(seconds))
        d.camera_error = -1.7
        plans = d.run(5.0)
        self.assertEqual(self.why(), ['model nearer'])
        self.assertGreaterEqual(min(p.accel for p in plans if p), control.SOFT)
        self.assertEqual(d.v, 0.0)

  def test_it_stops_behind_the_car_whatever_the_car_adds(self):
    """The gentle brake goes to -0.5 only. A push of 0.5 rolled on into the car ahead."""
    for push in np.arange(0.0, 1.01, 0.05):
      for gap in (4.5, 6.0, 10.0):
        with self.subTest(push=round(float(push), 2), gap=gap):
          self.events.clear()
          d = Drive(gap)
          d.creep = push
          d.run(45.0)
          self.assertEqual(d.v, 0.0)
          self.assertGreater(d.gap, 2.2)
          if push < 0.36:
            self.assertEqual(self.why(), ['arrived'])
            self.assertGreater(d.gap, 2.9)
            self.assertGreaterEqual(min(p.accel for p in d.plans if p), control.SOFT)

  def test_it_stops_behind_the_car_when_the_push_begins_on_the_way(self):
    for push in (0.3, 0.5, 0.55, 0.7, 1.0):
      for at in (4.2, 3.6, 3.4, 3.3, 3.2):  # m, the gap; it arrives at 3.35
        with self.subTest(push=push, at=at):
          self.events.clear()
          d = Drive(5.0)
          while d.gap > at:
            d.step()
          d.creep = push
          d.run(20.0)
          self.assertEqual(d.v, 0.0)
          self.assertGreater(d.gap, 2.2)

  def test_it_stops_behind_the_car_when_radar_loses_it_close_by(self):
    for push in (0.0, 0.5, 0.6, 0.7):
      for at in (3.6, 3.4, 3.2, 3.1, 3.0, 2.9):
        with self.subTest(push=push, at=at):
          self.events.clear()
          d = Drive(5.0)
          while d.gap > at and d.t < 40.0:
            if d.gap < 3.8:
              d.creep = push
            d.step()
          d.radar = False
          plans = d.run(20.0)
          self.assertEqual(d.v, 0.0)
          self.assertGreater(d.gap, 2.2)
          if push == 0.0:
            self.assertGreaterEqual(min((p.accel for p in plans if p), default=0.0), control.SOFT)

  def pause_at(self, at, push, seconds, sensor_error=0.0):
    """The pause's own plans, and the metres rolled until the car rests or rolls on."""
    self.events.clear()
    d = Drive(at + 1.5)
    d.sensor_error = sensor_error
    while d.gap > at and d.t < 60.0:
      d.step()
    d.creep, d.camera_on = push, False
    while d.close_up.pause == 0.0 and d.v > 0.0:  # a hard push may end it first
      d.step()
    x, end, plans = d.x, d.t + seconds, []
    while d.v > 0.0 and d.close_up.phase != control.Phase.wait and (d.t < end or d.close_up.pause > 0.0) and d.t < end + 20.0:
      d.camera_on = d.t >= end
      plans.append(d.step())
    return d, d.x - x, plans

  def test_a_pause_stops_the_car_whatever_it_adds(self):
    """The gentle brake goes to -0.5 only. A push of 0.5 rolled on for 3 m without a new picture."""
    for push in (0.4, 0.45, 0.5, 0.55, 0.7, 1.0):
      for at in (7.5, 5.0, 4.0, 3.6):
        with self.subTest(push=push, at=at):
          d, rolled, _ = self.pause_at(at, push, 30.0)
          self.assertEqual(d.v, 0.0)
          self.assertLess(rolled, 1.7)
          self.assertGreater(d.gap, 2.2)

  def test_a_pause_that_stops_the_car_stays_gentle(self):
    for push in (0.0, 0.1, 0.2, 0.27, 0.35):
      for error in (-0.1, 0.0, 0.1):
        for at in (7.5, 5.0):
          with self.subTest(push=push, error=error, at=at):
            d, _, plans = self.pause_at(at, push, 4.5, error)
            self.assertGreaterEqual(min(p.accel for p in plans if p), control.SOFT)
            self.assertEqual(self.why(), [])
            self.assertGreater(d.gap, 2.9)

  def test_a_pause_right_after_setting_off_stays_gentle(self):
    """The brake lets go and the car still gains speed: it rolls farther than its speed says."""
    for jump in (0.0, 0.4):
      for push in (0.12, 0.27):
        for after in (0.0, 0.15, 0.35, 0.8):
          for second in (False, True):
            with self.subTest(jump=jump, push=push, after=after, second=second):
              self.events.clear()
              d = Drive(9.0)
              d.jump, d.let_go, d.creep = jump, 0.45, push
              d.silent = 0.25 if jump and not second else 0.0
              d.run(1.0)
              if second:
                self.late_camera(d, 4.0)
                for _ in range(round(3.0 / DT)):
                  if d.close_up.pause > 0.0:
                    d.step()
              self.assertEqual(d.close_up.phase, control.Phase.crawl)
              d.run(after)
              d.camera_on = False
              plans = d.run(4.5)
              self.assertEqual(d.v, 0.0)
              self.assertGreaterEqual(min(p.accel for p in plans if p), control.SOFT)
              self.assertEqual(self.why(), [])

  def test_a_soft_end_that_does_not_stop_the_car_turns_firm(self):
    for change, why in (({'curvature': 0.02}, 'way bends'), ({'v': 0.6}, 'jumped'), ({'radar': False}, 'radar lost the car'),
                        ({'stopped': {'modelV2': 0.0}}, 'old input')):
      for push in (0.0, 0.5, 0.55, 1.0):
        with self.subTest(why, push=push):
          self.events.clear()
          d = Drive(9.0).crawling()
          for k, v in change.items():
            setattr(d, k, v)
          x = d.x
          self.assertEqual(d.step().accel, control.SOFT)
          self.assertEqual(self.why(), [why])
          d.creep = push
          plans = d.run(8.0)
          self.assertEqual(d.v, 0.0)
          self.assertLess(d.x - x, 1.2)
          if push == 0.0:
            self.assertGreaterEqual(min(p.accel for p in plans if p), control.SOFT)

  def test_a_car_ahead_that_creeps_on_as_we_arrive_is_no_failure_to_stop(self):
    d = Drive(5.0)
    while d.gap > 3.6:
      d.step()
    d.lead_v = 0.3
    d.run(6.0)
    d.lead_v = 0.0
    d.run(20.0)
    self.assertEqual(self.why(), ['arrived'])
    self.assertGreaterEqual(min(p.accel for p in d.plans if p), control.SOFT)
    self.assertGreater(d.gap, 2.9)

  def test_one_short_radar_reading_on_the_way_is_no_failure_to_stop(self):
    d = Drive(5.0)
    while d.gap > 3.71:
      d.step()
    d.radar_error = -0.38
    d.step()
    d.radar_error, d.lead_v = 0.0, 0.3
    d.run(5.0)
    d.lead_v = 0.0
    d.run(20.0)
    self.assertEqual(self.why(), ['arrived'])
    self.assertGreaterEqual(min(p.accel for p in d.plans if p), control.SOFT)

  def test_a_push_that_comes_during_the_soft_stop_gets_the_firm_brake(self):
    for recovers in (False, True):
      with self.subTest(recovers=recovers):
        d = self.seen_near()
        d.run(8.0)
        self.drifting(d, -1.8)
        x = d.x
        if recovers:
          d.camera_error = -1.4
        d.creep = 0.6
        plans = d.run(6.0)
        self.assertEqual(min(p.accel for p in plans if p), control.FIRM)
        self.assertEqual(d.v, 0.0)
        self.assertLess(d.x - x, 0.85)

  def test_a_drop_counts_for_one_way_only(self):
    d = self.seen_near()
    d.run(6.0)
    d.camera_error -= 1.4
    d.run(2.0)
    self.assertEqual(self.why(), ['model nearer'])
    d.camera_error = -1.4
    d.v = d.lead_v = 1.0  # openpilot follows it to another stop
    for _ in range(round(2.0 / DT)):
      self.assertIsNone(d.step(accel=0.0))
    d.v = d.lead_v = 0.0
    self.events.clear()
    d.run(4.0)
    self.drifting(d, -2.0)
    self.assertEqual(self.why(), ['model nearer'])
    self.assertGreaterEqual(d.plans[-1].accel, control.SOFT)

  def test_a_reading_that_strays_very_far_or_very_near_still_brakes_firmly(self):
    d = self.seen_near()
    d.run(3.0)
    self.drifting(d, -3.5, rate=0.4)  # 2.6 m short is more than the model strays
    self.assertGreater(d.gap + d.camera_error, control.KNOWN_FROM)
    self.assertEqual((self.why(), d.plans[-1].accel), (['model nearer'], control.FIRM))
    d = self.seen_near()
    while d.gap > 3.6:
      d.step()
    self.drifting(d, -3.0)
    self.assertLess(d.gap + d.camera_error, control.SOFT_FROM)
    self.assertEqual((self.why(), d.plans[-1].accel), (['model nearer'], control.FIRM))

  def test_after_a_start_with_both_distances_alike_the_model_counts_all_the_way(self):
    d = self.seen_near(error=-0.5)
    d.run(6.0)
    d.camera_error = -2.0
    self.assertGreater(d.gap + d.camera_error, control.KNOWN_FROM)
    self.assertEqual(d.step().accel, control.FIRM)
    self.assertEqual(self.why(), ['model nearer'])

  def test_on_the_way_to_a_car_known_from_near_all_other_dangers_brake_as_before(self):
    for change, why in (({'empty': False}, 'camera sees something'), ({'radar_error': -0.6}, 'radar nearer'), ({'prob': 0.3}, 'model lost the car'),
                        ({'model_accel': -1.5}, 'model brakes'), ({'camera_error': -2.8}, 'model nearer')):
      with self.subTest(why):
        d = self.seen_near()
        d.run(6.0)
        for k, v in change.items():
          setattr(d, k, v)
        plans = d.run(0.6)
        self.assertEqual(self.why(), [why])
        self.assertEqual(min(p.accel for p in plans if p), control.FIRM)

  def test_the_rest_after_an_arrival_begins_at_standstill(self):
    d = Drive(6.0)
    while d.close_up.phase != control.Phase.halt:
      d.step()
    self.assertGreater(d.v, 0.1)
    d.lead_x += 1.5  # it stands farther on while we still roll
    d.view = None
    while d.v >= 0.02:
      d.step()
    waited = 0.0
    while d.step() is None and waited < 5.0:
      waited += DT
    self.assertGreaterEqual(waited, control.REST_TIME - DT)
    self.assertLess(waited, 3.0)

  def test_gives_up_when_the_car_does_not_move(self):
    d = Drive(6.0)
    for _ in range(round(8 / DT)):
      d.step(accel=0.0)
    self.assertEqual(self.why(), ['no progress'])

  def test_the_message_that_the_watcher_begins_to_look_is_no_result(self):
    messages = [(True, 1, True), (False, 0, False), (True, 2, False)]

    class SubMaster(dict):
      def __init__(self, services):
        self.updated, self.valid = {}, {}

      def update(self, timeout):
        self.updated[control.SERVICE] = bool(messages)
        if messages:
          valid, count, empty = messages.pop(0)
          self.valid[control.SERVICE], self[control.SERVICE] = valid, NS(captureNs=count*10**9, count=count, empty=empty)
    with patch('openpilot.cereal.messaging.SubMaster', SubMaster):
      read = control.view_reader()
      first, second = View(1.0, 1, True), View(2.0, 2, False)
      self.assertEqual([read() for _ in range(4)], [first, first, second, second])

  def test_a_sensor_message_that_is_not_valid_is_as_good_as_none(self):
    messages = [(True, True, True, 0.5), (False, True, True, 0.6), (True, False, True, 0.7), (True, True, False, 0.7), (True, True, True, float('nan')),
                (True, True, True, 0.8)]

    class SubMaster(dict):
      def __init__(self, services):
        self.updated, self.valid, self.logMonoTime = {}, {}, {}

      def update(self, timeout):
        valid, good, sensors, x = messages.pop(0)
        self.updated[control.MOTION], self.valid[control.MOTION], self.logMonoTime[control.MOTION] = True, valid, 2*10**9
        self[control.MOTION] = NS(accelerationDevice=NS(valid=good, x=x), sensorsOK=sensors)
    with patch('openpilot.cereal.messaging.SubMaster', SubMaster):
      read = control.motion_reader()
      self.assertEqual([read() for _ in range(6)], [Motion(0.5, 2.0), None, None, None, None, Motion(0.8, 2.0)])
