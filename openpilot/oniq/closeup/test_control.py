"""Closing up behind a standing car, driven the way the planner drives it: one call per frame, the car follows the request."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from openpilot.oniq.closeup import control
from openpilot.oniq.closeup.control import CloseUp, View
from openpilot.selfdrive.controls.lib.longcontrol import LongControl

DT = 0.05


class Drive:
  """Our car behind a lead, with a camera result every 0.4 s."""
  def __init__(self, gap=6.0, approach=3.0):
    self.t, self.v, self.a, self.x = 0.0, 0.0, 0.0, 0.0
    self.lead_x, self.lead_v, self.radar_error, self.camera_error = gap, 0.0, 0.0, -0.3
    self.empty, self.camera_on, self.view = True, True, None
    self.creep = 0.0  # m/s^2 the car adds to the request
    self.gas = self.brake = self.force_decel = self.reset = self.fcw = False
    self.radar, self.prob, self.model_accel, self.curvature = True, 0.99, -0.3, 0.0
    self.stopped, self.invalid = {}, ()  # inputs that no longer arrive: when their last message was made
    self.close_up = CloseUp(lambda: self.view and View(*self.view), clock=lambda: self.t)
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
    lead = NS(present=self.radar, radar=self.radar, dRel=self.gap + self.radar_error, vLead=self.lead_v)
    model = NS(action=NS(desiredAcceleration=self.model_accel),
               leadsV3=[NS(prob=self.prob, x=[self.gap + self.camera_error + control.RADAR_TO_CAMERA], v=[self.lead_v])])

    class SM(dict):
      valid = {s: s not in self.invalid for s in control.INPUTS}
      logMonoTime = {s: self.stopped.get(s, self.t)*1e9 for s in control.INPUTS}
    sm = SM(carState=NS(vEgo=self.v, aEgo=self.a, gasPressed=self.gas, brakePressed=self.brake), controlsState=NS(forceDecel=self.force_decel),
            radarState=NS(leadOne=lead), modelV2=model, carControl=NS(currentCurvature=self.curvature))
    plan = self.close_up.update(sm, DT, self.reset, self.fcw)
    self.plans.append(plan)
    a = accel if accel is not None else 0.0 if plan is None else plan.accel
    v = self.v
    self.v = max(0.0, v + (a + (self.creep if v > 0.0 else 0.0)) * DT) if plan is not None or accel is not None else 0.0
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
    plans = [d.step() for _ in range(20)]
    self.assertFalse(plans[0].should_stop)
    self.assertTrue(any(p.should_stop for p in plans if p))
    self.assertTrue(all(p.accel <= control.ARRIVE for p in plans if p and p.should_stop))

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
