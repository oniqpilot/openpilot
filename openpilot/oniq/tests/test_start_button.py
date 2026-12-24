"""RES at a standstill: the presses card counts, and the start in the real planner."""
import itertools
import time
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from opendbc.car.hyundai.values import CAR
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import start_button
from openpilot.oniq.closeup.test_planner import CP, DT, frame
from openpilot.oniq.long import blinker_yield
from openpilot.oniq.start_button import Around, ButtonType, Crossing, Phase, StartButton, StartPress, is_attentive
from openpilot.selfdrive.car import card
from openpilot.selfdrive.car.card import Car
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
from openpilot.selfdrive.controls.radard import KalmanParams, Track, get_lead

RES, SET = ButtonType.accelCruise, ButtonType.decelCruise


class Wheel:
  """The real set speed logic and StartPress, one carState after the other, as in card."""
  def __init__(self, kph=70.0):
    self.helper, self.press = VCruiseHelper(NS(**vars(CP), pcmCruise=False)), StartPress()
    self.helper.v_cruise_kph = self.helper.v_cruise_cluster_kph = kph
    self.run()

  def run(self, frames=1, buttons=(), enabled=True, **state):
    for i in range(frames):
      events = [car.CarState.ButtonEvent.new_message(type=b, pressed=p) for b, p in buttons] if i == 0 else []
      cs = NS(**{'standstill': True, 'vEgo': 0.0, 'gasPressed': False, 'brakePressed': False, **state},
              buttonEvents=events, cruiseState=NS(available=True, standstill=False, speed=0.0, speedCluster=0.0))
      self.helper.update_v_cruise(cs, enabled, True)
      self.press.update(self.helper, cs, enabled)

  def tap(self, button=RES, held=15, release=None, **state):
    self.run(held, [(button, True)], **state)
    self.run(1, [(button, False)], **{**state, **(release or {})})
    return self.press.count


class TestStartPress(unittest.TestCase):
  def test_a_short_press_counts_and_leaves_the_set_speed(self):
    w = Wheel()
    self.assertEqual([w.tap(), w.tap(held=2), w.tap(held=45)], [1, 2, 3])
    self.assertEqual((w.helper.v_cruise_kph, w.helper.v_cruise_cluster_kph), (70.0, 70.0))

  def test_other_presses_do_what_they_did(self):
    for how, count, kph in (({'held': 60}, 0, None), ({'button': SET}, 0, 69.0), ({'standstill': False, 'vEgo': 5.0}, 0, 71.0),
                            ({'brakePressed': True}, 0, 71.0), ({'release': {'standstill': False, 'vEgo': 0.5}}, 0, 71.0)):
      with self.subTest(how):
        w, plain = Wheel(), Wheel()
        plain.press.update = lambda *a: None
        self.assertEqual(w.tap(**how), count)
        plain.tap(**how)
        self.assertEqual(w.helper.v_cruise_kph, plain.helper.v_cruise_kph)
        if kph is not None:
          self.assertEqual(w.helper.v_cruise_kph, kph)

  def test_the_press_that_switches_openpilot_on_is_not_a_start(self):
    w = Wheel()
    w.run(10, [(RES, True)], enabled=False)
    w.run(1, [(RES, False)], enabled=True)
    self.assertEqual(w.press.count, 0)
    self.assertEqual(w.tap(), 1)


class Road:
  """The real planner on a car that answers its request 0.3 s later and rolls off with a jump, as recorded."""
  def __init__(self, model=lambda road: -0.1, push=0.1):
    self.model, self.push = model, push  # push: what the car adds by itself, m/s^2, more downhill
    self.on, self.off = LongitudinalPlanner(CP), LongitudinalPlanner(CP)
    self.on.close_up = self.off.close_up = None
    self.told = []
    self.around = {'presses': 0, 'attentive': True, 'points': (), 'corners': ()}
    self.on.start_button = StartButton(lambda: Around(**self.around), lambda *told: self.told.append(told))
    self.k = self.free = 0
    self.v = self.a = self.way = 0.0
    self.silent = 0.0  # m/s below which the wheels report nothing as it sets off
    self.asked, self.stop = [-2.0]*6, True
    self.scene = lambda sm: None
    self.log, self.stops = [], []

  @property
  def phase(self):
    return self.on.start_button.phase

  def step(self, seconds=DT):
    for _ in range(round(seconds/DT)):
      sm = frame(self.k, 0.0 if self.v < self.silent and self.phase in (Phase.wait, Phase.crawl) else self.v, 100.0)
      sm['radarState'].leadOne = sm['radarState'].leadTwo
      sm['modelV2'].leadsV3[0].prob = 0.0
      action = sm['modelV2'].action
      action.desiredAcceleration = self.model(self)
      action.shouldStop = self.v < 0.3 and action.desiredAcceleration < 0.1
      sm['controlsState'].longControlState = LongCtrlState.stopping if self.stop else LongCtrlState.pid
      self.scene(sm)
      for planner in {self.on, self.off}:
        planner.update(sm)
      self.stop = self.on.published_should_stop
      self.asked.append(max(-2.0, min(self.asked[-1], 0.0) - DT) if self.stop else self.on.published_a_target)
      self.free = 0 if self.stop and self.v < 0.02 else self.free + 1
      self.v *= self.free > 0
      t = self.free*DT - 1.0
      self.a = 0.0 if t < 0 else self.asked[-7] + self.push + 2.718**(-t/0.6)
      self.v = max(0.0, self.v + self.a*DT)
      self.way += self.v*DT
      self.k += 1
      self.log.append((self.v, self.asked[-1], self.phase))
      self.stops.append(self.stop if self.on.start_plan is not None else None)
    return self

  def press(self, seconds=DT):
    self.around['presses'] += 1
    return self.step(seconds)


def no_blinker(sm):
  """What the blinker yield reads besides the planner's own inputs."""
  sm['carState'].leftBlinker = sm['carState'].rightBlinker = sm['carState'].leftBlindspot = sm['carState'].rightBlindspot = False
  sm['carControl'].longActive = True
  sm['modelV2'].meta = NS(laneChangeState='off', laneChangeDirection='none')


def goes(road):
  return -0.1 if road.v < 0.3 else 0.8


class TestStartButton(unittest.TestCase):
  def test_the_model_agrees_and_drives_on(self):
    r = Road(goes).step(1.0)
    r.press(6.0)
    self.assertEqual(r.phase, Phase.wait)
    self.assertGreater(r.v, 3.0)
    self.assertIsNone(r.on.start_plan)
    asked = [a for _, a, p in r.log if p != Phase.wait]
    self.assertLessEqual(max(abs(b - a) for a, b in itertools.pairwise(asked)), start_button.CRAWL_JERK*DT + 1e-6)

  def test_the_hand_over_has_no_step_with_a_blinker_setting_on(self):
    """The yield runs before the start and must hear openpilot's own request, not the start's of the last frame."""
    for setting in (blinker_yield.PARAM, blinker_yield.PARAM_WAIT):
      for wants in (0.8, 1.5, 2.0):
        with self.subTest(setting=setting, wants=wants):
          runs = []
          for on in (False, True):
            r = Road(lambda road, wants=wants: -0.1 if road.v < 0.3 else wants)
            with OpenpilotPrefix():
              Params().put_bool(setting, on, block=True)
              r.on.blinker_yield = blinker_yield.BlinkerYield.create(CP)
            self.assertEqual(r.on.blinker_yield is not None, on)
            r.scene = no_blinker
            r.step(1.0).press(6.0)
            runs.append(r)
          plain, r = runs
          phases = [p for _, _, p in r.log]
          self.assertIn(Phase.go, phases)
          self.assertEqual(r.phase, Phase.wait)
          asked = [a for _, a, _ in r.log[phases.index(Phase.crawl):]]
          self.assertLessEqual(max(b - a for a, b in itertools.pairwise(asked)), start_button.CRAWL_JERK*DT + 1e-6)
          self.assertEqual(r.log, plain.log)  # and no blinker, no difference

  def test_a_press_at_a_red_light(self):
    """The model wants to stay: a crawl of about 2 m, then the car stands again."""
    for answer in (-0.1, -0.4, 0.1):
      with self.subTest(answer):
        r = Road(lambda road, answer=answer: answer if road.v > 0.3 else -0.1).step(1.0)
        r.press(8.0)
        self.assertGreater(r.way, 0.5)
        self.assertLess(r.way, 2.1)
        self.assertLess(max(v for v, _, _ in r.log), 0.8)
        self.assertNotIn(Phase.go, [p for _, _, p in r.log])
        self.assertEqual((r.v, r.phase, r.on.published_should_stop), (0.0, Phase.hold, True))
        first = next(k for k, (_, _, p) in enumerate(r.log) if p == Phase.halt)
        until = next(k for k in range(first, len(r.log)) if r.log[k][0] < start_button.GENTLE.speed)
        asked = [a for _, a, _ in r.log[first - 1:until]]
        self.assertLessEqual(max(abs(b - a) for a, b in itertools.pairwise(asked)), start_button.GENTLE.jerk*DT + 1e-6)
        self.assertTrue(r.stops[until + 1])
        way = r.way
        r.step(5.0)
        self.assertEqual(r.way, way)  # one press, one start
        r.press(3.0)
        self.assertGreater(r.way, way)

  def test_a_press_at_a_red_light_downhill(self):
    """Where the car pushes on by itself, the gentle brake grows until the car slows."""
    for push, most in ((0.2, 2.6), (0.3, 3.5), (0.5, 3.0), (0.7, 5.0)):
      with self.subTest(push):
        r = Road(push=push).step(1.0)
        r.press(12.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
        self.assertLess(r.way, most)

  def test_a_gentle_stop_without_radar_grows_too(self):
    r = Road(push=0.3).step(1.0)
    r.press()
    while r.v < 0.3:
      r.step()
    r.around['points'] = None
    r.step(6.0)
    self.assertEqual(r.v, 0.0)

  def test_a_firm_stop_stays_firm_without_radar(self):
    r = self.crawling()
    r.around['points'] = ((9, 5.0, 0.5),)
    r.step()
    r.around['points'] = None
    r.step()
    self.assertEqual(r.on.start_button.stop, start_button.FIRM)

  def test_one_yes_at_a_crawl_is_not_enough(self):
    r = Road(lambda road: 0.8 if 0.35 < road.v < 0.4 else -0.1).step(1.0)
    r.press(8.0)
    self.assertIn(0.8, [r.model(NS(v=v)) for v, _, p in r.log if p == Phase.crawl])
    self.assertNotIn(Phase.go, [p for _, _, p in r.log])

  def test_it_does_not_wait_for_a_car_that_got_stuck_after_the_crawl(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.phase != Phase.go:
      r.step()
    self.assertEqual((r.on.start_button.time, r.on.start_button.way), (0.0, 0.0))
    for _ in range(round((start_button.STILL_TIME + 0.2)/DT)):
      r.v = 0.0
      r.step()
    self.assertEqual(r.phase, Phase.hold)

  def test_the_model_opens_and_closes_again(self):
    r = Road(lambda road: -0.1 if road.v < 0.3 or road.phase == Phase.halt or road.v >= 0.75 else 0.3).step(1.0)
    r.press(8.0)
    phases = [p for p, _ in itertools.groupby(p for _, _, p in r.log)]
    self.assertEqual(phases, [Phase.wait, Phase.crawl, Phase.go, Phase.halt, Phase.hold])
    self.assertEqual(r.v, 0.0)
    self.assertLess(r.way, 3.5)

  def test_the_crawl_has_a_time_limit(self):
    r = Road(push=-5.0).step(1.0)  # against something: it does not move
    r.press(start_button.CRAWL_TIME - 0.2)
    self.assertEqual(r.phase, Phase.crawl)
    r.step(0.3)
    self.assertEqual((r.way, r.phase, r.on.published_should_stop), (0.0, Phase.hold, True))
    r = Road().step(1.0)
    r.press()
    while r.phase == Phase.crawl and r.k < 400:
      r.v = min(r.v, 0.12)  # hardly moves
      r.step()
    self.assertEqual(r.phase, Phase.halt)
    self.assertAlmostEqual(r.on.start_button.time, start_button.CRAWL_TIME, delta=2*DT)
    self.assertLess(r.on.start_button.way, start_button.CRAWL_WAY)

  def crawling(self, model=lambda road: -0.1):
    r = Road(model).step(1.0)
    r.press()
    while r.v < 0.4:
      r.step()
    self.assertEqual(r.phase, Phase.crawl)
    return r

  def test_the_brake_during_the_crawl(self):
    r = self.crawling()
    r.scene = lambda sm: setattr(sm['carState'], 'brakePressed', True)
    r.step()
    self.assertEqual((r.phase, r.on.start_plan), (Phase.wait, None))
    self.assertEqual((r.on.published_a_target, r.on.published_should_stop), (r.off.published_a_target, r.off.published_should_stop))

  def test_what_comes_up_during_the_crawl(self):
    def lead(distance):
      return lambda sm: sm['radarState'].__dict__.update(leadOne=NS(**{**vars(sm['radarState'].leadOne), 'present': True, 'status': True, 'radar': True,
                                                                       'dRel': distance}))
    for name, scene, around, stop in (('near lead', lead(8.0), {}, start_button.FIRM), ('far lead', lead(25.0), {}, start_button.GENTLE),
                                      ('object', None, {'points': ((9, 5.0, 0.5),)}, start_button.FIRM),
                                      ('corner', None, {'corners': ((2.0, 1.0),)}, start_button.FIRM),
                                      ('no radar', None, {'points': None}, start_button.GENTLE)):
      with self.subTest(name):
        r = self.crawling()
        r.scene = scene or r.scene
        r.around.update(around)
        way = r.way
        r.step()
        self.assertEqual((r.phase, r.on.start_button.stop), (Phase.halt, stop))
        r.scene = lambda sm: None  # gone again: it stops all the same
        r.around.update(points=(), corners=())
        r.model = goes
        r.step(5.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
        self.assertLess(r.way - way, 0.6 if stop is start_button.FIRM else 1.7)

  def test_after_a_stop_it_holds(self):
    """The model may have opened as the car moved. It knows nothing of the object and would drive on."""
    for name, change in (('object', {'points': ((9, 5.0, 0.5),)}), ('driver', {'attentive': False}), ('radar', {'points': None})):
      with self.subTest(name):
        r = Road(lambda road: 0.5 if road.way > 0.3 else -0.1).step(1.0)
        r.press()
        while r.v < 0.4:
          r.step()
        free = dict(r.around)
        r.around.update(change)
        r.on.start_button.away = start_button.GLANCE if name == 'driver' else 0.0
        r.step(5.0)
        way = r.way
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
        r.step(5.0)
        r.press(3.0)  # still there: refused
        r.around.update(points=free['points'], attentive=True)
        r.step(5.0)  # gone: it still waits for the driver
        self.assertEqual((r.way, r.on.published_should_stop), (way, True))
        r.press(3.0)
        self.assertGreater(r.way, way + 0.5)

  def disabling(self, sm):
    sm['controlsState'].forceDecel = True

  def test_a_soft_disable_that_clears_does_not_end_the_hold(self):
    for seconds in (DT, 1.0, 2.5):
      with self.subTest(seconds):
        r = self.crawling(lambda road: 0.5 if road.way > 0.3 else -0.1)
        r.around['points'] = ((9, 5.0, 0.5),)
        r.step(5.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
        way = r.way
        r.scene = self.disabling
        r.step(seconds)
        r.around['points'] = ()
        r.press()  # not while it may switch off
        r.scene = lambda sm: None
        r.step(4.0)
        self.assertEqual((r.way, r.phase, r.on.published_should_stop), (way, Phase.hold, True))
        r.press(3.0)
        self.assertGreater(r.way, way + 0.5)

  def test_a_soft_disable_ends_the_start(self):
    """It may clear before openpilot is off. Then the car stands and waits, wherever the start was."""
    for radar_lost in (False, True):
      for phase in (Phase.crawl, Phase.go, Phase.hand):
        with self.subTest(phase=phase, radar_lost=radar_lost):
          r = Road(lambda road: 1.5 if road.way > 0.1 else -0.1).step(1.0)
          r.press()
          while r.phase != phase or r.v < 0.1:
            r.step()
          way = r.way
          if radar_lost:
            r.around['points'] = None
            r.step()
          r.scene = self.disabling
          r.step()
          self.assertEqual((r.phase, r.on.start_button.stop), (Phase.halt, start_button.GENTLE if phase == Phase.crawl else start_button.SOFT))
          r.step(1.5)
          r.scene = lambda sm: None
          r.around['points'] = ()
          r.step(6.0)
          self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
          self.assertLess(r.way - way, 2.0)

  def test_a_soft_disable_refuses_a_press(self):
    r = Road(goes).step(1.0)
    r.scene = self.disabling
    r.press(1.0)
    r.scene = lambda sm: None
    r.step(3.0)
    self.assertEqual((r.way, r.phase), (0.0, Phase.wait))

  def test_doubtful_inputs(self):
    def old(service):
      return lambda sm: setattr(sm, 'logMonoTime', {**sm.logMonoTime, service: sm.logMonoTime['modelV2'] - int(0.4e9)})

    def invalid(service):
      return lambda sm: setattr(sm, 'valid', {**sm.valid, service: False})
    cases = {f'{how.__name__} {s}': (how(s), {}) for how in (old, invalid) for s in start_button.INPUTS}
    cases['no corner radar'] = (lambda sm: None, {'corners': None})
    for name, (scene, around) in cases.items():
      with self.subTest(name):
        r = Road(goes).step(1.0)
        r.scene = scene
        r.around.update(around)
        r.press(1.0)
        self.assertEqual((r.way, r.phase), (0.0, Phase.wait))
        r = self.crawling(goes)
        r.scene = scene
        r.around.update(around)
        r.step(5.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))

  def test_a_press_while_the_messages_are_missing_is_lost(self):
    r = Road(goes).step(1.0)
    r.around['presses'] = None
    r.step(0.5)
    r.around['presses'] = 1
    r.step(3.0)
    self.assertEqual(r.way, 0.0)

  def test_something_comes_up_during_a_soft_disable(self):
    r = self.crawling()
    r.scene = self.disabling
    r.step()
    self.assertEqual(r.on.start_button.stop, start_button.GENTLE)
    r.around['points'] = ((9, 5.0, 0.5),)
    r.step()
    self.assertEqual((r.on.published_a_target, r.on.start_button.stop), (start_button.FIRM.accel, start_button.FIRM))

  def standing(self, *things, corners=True):
    """What the car is told of these things: radar and corner radar points, and the leads by radard's own rule. Each is a dict: x m from
    the bumper on the road, y, v, and car: the driving model sees a car there. A car has several points."""
    def scene(sm, r=self.r):
      points, tracks = [], {}
      cars = []
      for n, thing in enumerate(things):
        thing['x'] += thing.get('v', 0.0)*DT
        x = thing['x'] - r.way
        for i, (dx, dy) in enumerate(((0.0, 0.0), (0.7, -0.8), (-0.4, 0.8)) if thing.get('car') else ((0.0, 0.0),)):
          points.append((10*n + i, x + dx, thing['y'] + dy))
          tracks[10*n + i] = Track(10*n + i, 0.0, KalmanParams(DT))
          tracks[10*n + i].update(x + dx, thing['y'] + dy, thing.get('v', 0.0) - r.v, thing.get('v', 0.0))
        if thing.get('car'):
          cars.append((x + start_button.RADAR_TO_CAMERA, thing))
      cars.sort(key=lambda c: c[0])
      seen = [NS(prob=0.0, x=[0.0]*6, y=[0.0]*6, v=[0.0]*6, a=[0.0]*6, xStd=[1.0]*6, yStd=[1.0]*6, vStd=[1.0]*6) for _ in range(2)]
      for lead, (x, thing) in zip(seen, cars, strict=False):
        lead.prob, lead.x, lead.y, lead.v = 0.95, [x]*6, [-thing['y']]*6, [thing.get('v', 0.0)]*6
      sm['modelV2'].leadsV3 = seen + list(sm['modelV2'].leadsV3[2:])
      empty = vars(sm['radarState'].leadTwo)
      for name, lead, low in (('leadOne', seen[0], True), ('leadTwo', seen[1], False)):
        found = get_lead(r.v, True, tracks, lead, r.v, lead.prob, low_speed_override=low)
        setattr(sm['radarState'], name, NS(**{**empty, **found}))
      r.around['points'] = tuple(points)
      r.around['corners'] = tuple((x, y) for _, x, y in points if x < 12.0) if corners else ()
    self.r.scene = scene

  def stays(self, seconds):
    r, way = self.r, self.r.way
    for _ in range(round(seconds/DT)):
      r.step()
      self.assertEqual((r.way, r.phase, r.on.published_should_stop, r.told[-1][0]), (way, Phase.hold, True, True))
    scene = r.scene
    r.scene = lambda sm: (scene(sm), self.disabling(sm))  # openpilot nearly switches off, and does not
    r.step(1.0)
    r.scene = scene
    r.step(1.0)
    self.assertEqual((r.way, r.phase), (way, Phase.hold))

  def test_nobody_who_leaves_lets_the_car_go(self):
    """A person, with a car close behind or without one, near and far, there from some moment of the start on: the car stops and stays,
    whoever leaves first, and the driver's press counts only with the way free."""
    model = lambda road: 0.5 if road.way > 0.3 else -0.1  # noqa: E731  the model would drive on
    for n, (x, behind, phase) in enumerate(itertools.product((3.7, 5.7, 8.0, 15.0, 20.0, 30.0), (None, 2.5, 2.9, 8.0), (Phase.crawl, Phase.go, Phase.halt))):
      corners = n % 2 == 0
      with self.subTest(x=x, behind=behind, corners=corners, phase=phase):
        self.r = r = self.crawling(model if phase != Phase.halt else lambda road: -0.1)
        r.off = r.on  # nothing here looks at the other planner
        while r.phase != phase:
          r.step()
        r.model = model
        person = {'x': r.way + x, 'y': 0.3}
        others = [] if behind is None else [{'x': person['x'] + behind, 'y': 0.0, 'car': True}]
        self.standing(person, *others, corners=corners)
        r.step(5.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
        self.assertGreater(person['x'] - r.way, x - 1.6)
        self.stays(2.0)
        for car_ in others:
          car_['v'] = 4.0
        self.stays(3.0)
        person['y'] = 1.3  # a step aside, still in the way
        self.stays(3.0)
        r.around['presses'] += 1
        self.stays(3.0)
        self.standing()
        self.stays(5.0)
        way = r.way
        r.press(3.0)
        self.assertGreater(r.way, way + 0.5)
        self.assertEqual(r.told[-1], (False, False))

  def test_the_screen_names_res_only_when_a_press_would_be_taken(self):
    def person(r, x):
      self.r = r
      self.standing({'x': r.way + x, 'y': 0.3})
    away = {'attentive': False}
    cases = {'near': lambda r: person(r, 5.0), 'far': lambda r: person(r, 39.0), 'soft disable': lambda r: setattr(r, 'scene', self.disabling),
             'no radar': lambda r: r.around.update(points=None), 'driver looks away': lambda r: r.around.update(away)}
    for name, change in cases.items():
      with self.subTest(name):
        r = self.crawling()
        r.step(6.0)
        self.assertEqual((r.phase, r.told[-1]), (Phase.hold, (True, True)))
        first = r.told.index((True, False))
        self.assertAlmostEqual((r.told.index((True, True)) - first)*DT, start_button.RES_SHOWN, delta=2*DT)
        change(r)
        r.step(start_button.GLANCE + 0.1 if name == 'driver looks away' else DT)
        self.assertEqual(r.told[-1], (True, False))
        way = r.way
        r.press(2.0)
        self.assertEqual((r.way, r.phase, r.told[-1]), (way, Phase.hold, (True, False)))
        r.scene = lambda sm: None
        r.around.update(points=(), corners=(), attentive=True)
        r.step(start_button.RES_SHOWN - 0.1)
        self.assertEqual(r.told[-1], (True, False))  # does not flicker
        r.step(0.2)
        self.assertEqual(r.told[-1], (True, True))
        r.press()
        self.assertEqual((r.phase, r.told[-1]), (Phase.crawl, (False, False)))

  def test_a_car_that_comes_up_during_the_hold_does_not_end_it(self):
    self.r = r = self.crawling(lambda road: 0.5 if road.way > 0.3 else -0.1)
    person, car_ = {'x': r.way + 5.7, 'y': 0.3}, {'x': r.way + 30.0, 'y': 0.0, 'v': -4.0, 'car': True}
    self.standing(person, car_)
    r.step(5.3)
    car_['v'] = 0.0
    self.stays(4.0)
    car_['v'] = 4.0
    person['y'] = 1.3
    self.stays(8.0)

  def test_a_real_car_ahead_that_leaves(self):
    """One more press, once it is far enough. The accelerator goes at once, and then openpilot follows."""
    for x in (5.0, 11.0, 20.0, 35.0):
      with self.subTest(x):
        self.r = r = self.crawling(lambda road: 0.5 if road.way > 0.3 else -0.1)
        lead = {'x': r.way + x, 'y': 0.0, 'car': True}
        self.standing(lead)
        r.step(5.0)
        self.stays(2.0)
        lead['v'] = 5.0
        self.stays(3.0)
        r.press()
        self.assertEqual(r.phase, Phase.hold if lead['x'] - r.way < start_button.AHEAD else Phase.crawl)
        r.step(8.0)
        way = r.way
        if r.phase == Phase.hold:
          scene = r.scene
          r.scene = lambda sm, scene=scene: (scene(sm), setattr(sm['carState'], 'gasPressed', True))
          r.step()
          r.scene = scene
          self.assertEqual(r.phase, Phase.wait)
          self.assertEqual(r.told[-1], (False, False))
          for _ in range(60):
            r.step()
            self.assertEqual((r.on.published_a_target, r.on.published_should_stop), (r.off.published_a_target, r.off.published_should_stop))
          self.assertGreater(r.way, way + 1.0)

  def test_a_crossing_car_that_stops_in_front_and_drives_off(self):
    self.r = r = self.crawling(lambda road: 0.5 if road.way > 0.3 else -0.1)
    car_ = {'x': r.way + 7.0, 'y': 6.0, 'car': True}
    self.standing(car_)
    for speed, seconds in ((-3.0, 2.0), (0.0, 4.0), (-3.0, 4.0)):
      for _ in range(round(seconds/DT)):
        car_['y'] += speed*DT
        r.step()
    self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
    self.assertLess(r.way, 1.6)
    self.stays(5.0)

  def test_a_person_there_at_the_press(self):
    """The start is refused at every distance, and the plan is openpilot's own."""
    for x, y in itertools.product((3.0, 12.5, 15.0, 20.0, 30.0, 39.0), (0.3, 1.5)):
      with self.subTest(x=x, y=y):
        self.r = r = Road(goes).step(1.0)
        self.standing({'x': x, 'y': y})
        r.press(3.0)
        self.assertEqual((r.way, r.phase, set(r.told)), (0.0, Phase.wait, {(False, False)}))

  def test_without_a_press_nothing_changes(self):
    """Behind a car that stops and leaves, the setting on: what openpilot does by itself, to the last digit."""
    self.r = r = Road(lambda road: 0.5)
    lead = {'x': 6.0, 'y': 0.0, 'car': True}
    self.standing(lead)
    for k in range(400):
      lead['v'] = 3.0 if 100 < k < 200 else 0.0
      r.step()
      self.assertEqual((r.on.published_a_target, r.on.published_should_stop, r.phase), (r.off.published_a_target, r.off.published_should_stop, Phase.wait))
    self.assertGreater(r.way, 3.0)
    self.assertEqual(set(r.told), {(False, False)})

  def test_a_forward_collision_alert_far_off_brakes_firmly(self):
    self.r = r = self.crawling()
    self.standing({'x': r.way + 20.0, 'y': 0.0})
    r.on.start_button.update, real = (lambda sm, dt, reset, fcw, plan, close: real(sm, dt, reset, True, plan, close)), r.on.start_button.update
    r.step()
    self.assertEqual(r.on.start_button.stop, start_button.FIRM)

  def test_a_forward_collision_alert_on_an_empty_road(self):
    for phase in (Phase.wait, Phase.crawl):
      with self.subTest(phase):
        r = self.crawling() if phase == Phase.crawl else Road(goes).step(1.0)
        real = r.on.start_button.update
        r.on.start_button.update = lambda sm, dt, reset, fcw, plan, close, real=real: real(sm, dt, reset, True, plan, close)
        r.press()
        if phase == Phase.crawl:
          self.assertEqual(r.on.start_button.stop, start_button.FIRM)
        r.step(5.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold if phase == Phase.crawl else Phase.wait))

  def test_openpilot_brakes_while_it_takes_over(self):
    for hard in (False, True):
      with self.subTest(hard):
        r = Road(goes).step(1.0)
        r.press()
        while r.phase != Phase.hand:
          r.step()
        plan = start_button.Plan(-2.0, False) if hard else start_button.Plan(-0.9, True)
        r.on.start_button.update = (lambda sm, dt, reset, fcw, _, close, plan=plan, real=r.on.start_button.update:
                                    real(sm, dt, reset, fcw, plan, close))
        r.step()
        self.assertEqual((r.phase, r.on.start_button.stop), (Phase.halt, start_button.FIRM if hard else start_button.SOFT))
        self.assertEqual(r.on.published_a_target <= -2.0, hard)
        self.assertEqual(r.on.published_a_target > 0.0, not hard)  # a mild request does not cut the soft stop's ramp short
        r.step(4.0)
        self.assertEqual((r.v, r.phase), (0.0, Phase.hold))

  def test_a_pedal_or_switching_off_ends_the_hold(self):
    for change in (lambda sm: setattr(sm['carState'], 'gasPressed', True), lambda sm: setattr(sm['carState'], 'brakePressed', True),
                   lambda sm: setattr(sm['controlsState'], 'longControlState', LongCtrlState.off)):
      r = self.crawling()
      r.around['points'] = ((9, 5.0, 0.5),)
      r.step(5.0)
      self.assertEqual(r.phase, Phase.hold)
      r.scene = change
      r.step()
      self.assertEqual((r.phase, r.on.start_plan), (Phase.wait, None))

  def test_silent_wheels_do_not_make_it_ask_for_more(self):
    for silent in (0.0, 0.3):
      with self.subTest(silent):
        r = Road().step(1.0)
        r.silent = silent
        r.press(8.0)
        self.assertLessEqual(max(a for v, a, p in r.log if p == Phase.crawl and v <= silent), start_button.SET_OFF + 1e-6)
        self.assertLess(max(v for v, _, _ in r.log), 0.75)
        self.assertEqual(r.v, 0.0)
        self.assertLess(r.way, 2.1)

  def test_a_car_crossing_during_the_crawl(self):
    r = self.crawling()
    for k in range(20):
      r.around['points'] = ((4, 9.0, 7.0 - 3.0*k*DT),)
      r.step()
    self.assertEqual(r.on.start_button.stop, start_button.FIRM)

  def test_the_driver_looks_away_during_the_crawl(self):
    r = Road().step(1.0)
    r.around['attentive'] = False
    r.step(0.5).press(3.0)
    self.assertEqual((r.way, r.phase), (0.0, Phase.hold))  # before it moved: it stays
    r = self.crawling()
    r.on.start_button.away = start_button.GLANCE
    r.around['attentive'] = False
    r.step()
    self.assertEqual((r.phase, r.on.start_button.stop), (Phase.halt, start_button.GENTLE))

  def test_right_after_engaging_at_rest(self):
    """The press that switches openpilot on is card's to leave out; the next one starts."""
    r = Road(goes)
    r.scene = lambda sm: setattr(sm['selfdriveState'], 'enabled', False) or setattr(sm['carControl'], 'longActive', False)
    r.step(1.0)
    r.scene = lambda sm: None
    r.step(DT)
    self.assertEqual((r.phase, r.way), (Phase.wait, 0.0))
    r.press(5.0)
    self.assertGreater(r.way, 5.0)

  def test_the_model_changes_its_mind_while_it_takes_over(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.phase != Phase.hand:
      r.step()
    r.model = lambda road: -0.1
    r.step(6.0)
    self.assertEqual((r.v, r.phase), (0.0, Phase.hold))

  def test_what_blocks_a_start(self):
    def lead(sm):
      sm['radarState'].leadOne = NS(**{**vars(sm['radarState'].leadOne), 'present': True, 'status': True, 'radar': True, 'dRel': 20.0})

    def camera(sm):
      sm['modelV2'].leadsV3[0].prob, sm['modelV2'].leadsV3[0].x = 0.9, [15.0]*6

    def brake(sm):
      sm['carState'].brakePressed = True

    def old(sm):
      sm.valid = {**sm.valid, 'radarState': False}

    cases = {'lead': {'scene': lead}, 'camera': {'scene': camera}, 'brake': {'scene': brake}, 'radar': {'scene': old},
             'driver': {'around': {'attentive': False}}, 'no_tracks': {'around': {'points': None}},
             'ahead': {'around': {'points': ((7, 6.0, -1.0),)}},
             'corner': {'around': {'corners': ((2.0, 1.0),)}}}
    for name, how in cases.items():
      with self.subTest(name):
        r = Road(goes)
        r.around.update(how.get('around', {}))
        r.scene = how.get('scene', r.scene)
        r.step(1.5).press(3.0)
        self.assertEqual((r.way, r.phase), (0.0, Phase.wait))
        r.scene = lambda sm: None
        r.around.update(attentive=True, points=(), corners=())
        self.assertEqual(r.step(3.0).way, 0.0)  # a refused press is forgotten

  def test_a_glance_at_the_button_does_not_block(self):
    r = Road(goes).step(1.0)
    r.around['attentive'] = False
    r.step(0.5).press()
    r.around['attentive'] = True
    r.step(4.0)
    self.assertGreater(r.way, 1.0)

  def test_closing_up_goes_first(self):
    r = Road(goes).step(1.0)
    r.on.close_up = NS(update=lambda *a: start_button.Plan(0.1, False))
    r.press(0.2)
    self.assertEqual((r.phase, r.on.published_a_target), (Phase.wait, 0.1))

  def test_it_starts_only_from_rest(self):
    r = Road(goes).step(1.0)
    r.v = 1.0
    r.press()
    self.assertEqual(r.phase, Phase.wait)

  def test_one_yes_or_a_yes_below_walking_pace_is_not_enough(self):
    for name, model in (('one frame', lambda road: 0.8 if road.v < 0.6 or 0.8 <= road.v < 0.83 else 0.0), ('slow', lambda road: 0.8 if road.v < 0.78 else 0.0)):
      with self.subTest(name):
        r = Road(lambda road, model=model: -0.1 if road.phase == Phase.halt or road.v < 0.1 else model(road)).step(1.0)
        r.press(8.0)
        self.assertNotIn(Phase.hand, [p for _, _, p in r.log])
        self.assertEqual(r.v, 0.0)

  def test_a_slow_car_gives_up_after_the_distance(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.phase != Phase.go:
      r.step()
    r.model = lambda road: 0.0
    while r.phase == Phase.go and r.k < 400:
      r.v = min(r.v, 0.6)
      r.step()
    self.assertEqual(r.phase, Phase.halt)
    self.assertLess(r.on.start_button.way, start_button.GIVE_UP_WAY + 0.7*DT)  # within a frame, at the 0.6 m/s it is held to

  def test_the_model_brakes_hard(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.v < 0.5:
      r.step()
    r.model = lambda road: -1.0
    r.step()
    self.assertEqual((r.phase, r.on.published_a_target), (Phase.halt, start_button.FIRM.accel))

  def test_something_steps_in(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.v < 0.7:
      r.step()
    r.around['points'] = ((9, 5.0, 0.5),)
    way = r.way
    r.step()
    self.assertEqual((r.on.published_a_target, r.phase), (start_button.FIRM.accel, Phase.halt))
    r.around['points'] = ()  # it does not go on by itself
    r.step(4.0)
    self.assertEqual((r.v, r.phase), (0.0, Phase.hold))
    self.assertLess(r.way - way, 1.0)

  def test_a_pedal_ends_it_at_once(self):
    for pedal in ('gasPressed', 'brakePressed'):
      with self.subTest(pedal):
        r = Road(goes).step(1.0)
        r.press(1.5)
        r.scene = lambda sm, pedal=pedal: setattr(sm['carState'], pedal, True)
        r.step()
        self.assertEqual((r.phase, r.on.start_plan), (Phase.wait, None))

  def test_only_the_published_request_changes(self):
    r = Road(goes).step(1.0)
    acted = 0
    for k in range(120):
      r.press() if k == 0 else r.step()
      self.assertEqual((r.off.output_a_target, r.off.output_should_stop), (r.on.output_a_target, r.on.output_should_stop))
      if r.on.start_plan is None:
        self.assertEqual((r.off.published_a_target, r.off.published_should_stop), (r.on.published_a_target, r.on.published_should_stop))
      else:
        acted += 1
    self.assertGreater(acted, 20)

  def test_presses_before_the_first_look_and_a_restarted_card(self):
    r = Road(goes)
    r.around['presses'] = 5
    self.assertEqual(r.step(3.0).way, 0.0)
    r.around['presses'] = None
    self.assertEqual(r.step(1.0).way, 0.0)
    r.around['presses'] = 0
    self.assertEqual(r.step(3.0).way, 0.0)
    r.on.start_button.presses = 7
    r.around['presses'] = 0  # restarted between two looks
    r.step()
    self.assertEqual(r.phase, Phase.wait)


class TestCrossing(unittest.TestCase):
  def test_a_car_on_its_way_across_counts_before_it_is_in_front(self):
    for y0, speed, hit in ((8.0, -3.0, True), (-8.0, 3.0, True), (8.0, 3.0, False), (8.0, 0.0, False), (14.0, -1.0, False)):
      with self.subTest(y0=y0, speed=speed):
        c, near = Crossing(), None
        for k in range(12):
          near = c.update(((1, 9.0, y0 + speed*k*DT),), k*DT)
        self.assertEqual(near, [9.0] if hit else [])


class TestSetting(unittest.TestCase):
  def setUp(self):
    self.params = Params()
    self.addCleanup(self.params.remove, start_button.PARAM)

  def test_off_by_default_and_only_for_this_car(self):
    self.assertEqual(self.params.get_default_value(start_button.PARAM), False)
    self.params.remove(start_button.PARAM)
    self.assertIsNone(StartPress.create(CP))
    self.assertIsNone(LongitudinalPlanner(CP).start_button)
    self.params.put_bool(start_button.PARAM, True, block=True)
    self.assertIsNotNone(StartPress.create(CP))
    self.assertIsNone(StartPress.create(NS(**{**vars(CP), 'openpilotLongitudinalControl': False})))
    self.assertIsNone(StartPress.create(NS(**{**vars(CP), 'carFingerprint': CAR.HYUNDAI_IONIQ_5})))

  def test_the_messages(self):
    steering, monitoring = messaging.new_message('oniqSteering', valid=True), messaging.new_message('driverMonitoringState', valid=True)
    steering.oniqSteering.startPress = 3
    self.assertEqual(steering.as_reader().oniqSteering.startPress, 3)
    state = monitoring.driverMonitoringState
    state.activePolicy = 'vision'
    self.assertFalse(is_attentive(state))  # no face
    state.visionPolicyState.faceDetected = True
    self.assertTrue(is_attentive(state))
    state.visionPolicyState.isDistracted = True
    self.assertFalse(is_attentive(state))
    state.activePolicy = 'wheeltouch'
    self.assertTrue(is_attentive(state))
    state.alertLevel = 'one'
    self.assertFalse(is_attentive(state))
    self.assertIsNone(start_button.around_reader()().presses)

  def test_selfdrived_hears_the_hold(self):
    tell, sm = start_button.hold_sender(), messaging.SubMaster(['oniqStart'])
    for holding, res in ((True, True), (True, False), (False, False)):
      for _ in range(40):
        tell(holding, res)
        time.sleep(0.02)
        sm.update(0)
        if sm.seen['oniqStart'] and (sm['oniqStart'].holding, sm['oniqStart'].resTaken) == (holding, res):
          break
      self.assertEqual((sm['oniqStart'].holding, sm['oniqStart'].resTaken, sm.valid['oniqStart']), (holding, res, True))

  def test_the_reader_hears_the_real_messages(self):
    services = ['oniqSteering', 'driverMonitoringState', 'radarTracks', 'oniqSide']
    read, pm = start_button.around_reader(), messaging.PubMaster(services)
    got = Around()
    for _ in range(40):
      msgs = {s: messaging.new_message(s, valid=True) for s in services}
      msgs['oniqSteering'].oniqSteering.startPress = 3
      msgs['driverMonitoringState'].driverMonitoringState.activePolicy = 'wheeltouch'
      track = msgs['radarTracks'].radarTracks.init('points', 1)[0]
      track.trackId, track.dRel, track.yRel = 7, 6.0, -1.0
      corner = msgs['oniqSide'].oniqSide.init('objects', 1)[0]
      corner.x, corner.y = 2.0, 1.0
      for s, m in msgs.items():
        pm.send(s, m)
      time.sleep(0.02)
      got = read()
      if got.presses is not None and got.points is not None and got.corners and got.attentive:
        break
    self.assertEqual(got, Around(3, True, ((7, 6.0, -1.0),), ((2.0, 1.0),)))


class TestFromTheButtonToThePlanner(unittest.TestCase):
  """The real Car and a planner built with the setting on, with the real messages between them."""
  def setUp(self):
    params = Params()
    params.put_bool(start_button.PARAM, True, block=True)
    self.addCleanup(params.remove, start_button.PARAM)
    before = {k: params.get(k) for k in ("CarParams", "CarParamsPersistent", "CarParamsCache", "CarParamsPrevRoute")}
    self.addCleanup(lambda: [params.remove(k) if v is None else params.put(k, v, block=True) for k, v in before.items()])
    real = CarInterface.get_non_essential_params(CAR.HYUNDAI_IONIQ_9)
    real.openpilotLongitudinalControl, real.pcmCruise = True, False
    self.CS = car.CarState.new_message(standstill=True)
    self.CS.cruiseState.available = True
    lost = NS(alert=False)
    ci = NS(CP=real, CS=NS(), CC=NS(steer_watch=lost, standstill_steer=None), update=lambda can: self.CS,
            apply=lambda CC, now: (car.CarControl.Actuators.new_message(), []))
    self.car = Car(CI=ci, RI=NS(update=lambda can: None))
    self.assertIsNotNone(self.car.start_press)
    self.car.sm = FakeSM()
    self.cycle()  # openpilot comes on
    self.car.v_cruise_helper.v_cruise_kph = self.car.v_cruise_helper.v_cruise_cluster_kph = 70.0

  def cycle(self, buttons=()):
    self.CS.buttonEvents = [car.CarState.ButtonEvent.new_message(type=b, pressed=p) for b, p in buttons]
    with mock.patch.object(card.messaging, 'drain_sock_raw', return_value=[messaging.new_message('can', 0).to_bytes()]):
      self.car.state_update()
    self.car.initialized_prev = True
    self.car.controls_update(self.CS, self.car.sm['carControl'])
    self.car.sm.frame += 1

  def test_a_press_moves_the_car(self):
    planner = LongitudinalPlanner(CP)
    self.assertIsNotNone(planner.start_button)
    planner.close_up = None
    others = messaging.PubMaster(['driverMonitoringState', 'radarTracks', 'oniqSide'])
    button = planner.start_button
    k = 0

    def until(done, press=None):
      """One planner frame for every five of card, until the messages have come through. The machine may be slow."""
      nonlocal k
      for n in range(400):
        for i in range(5):
          self.cycle(press if press and (n, i) == (0, 0) else ())
        for service in ('driverMonitoringState', 'radarTracks', 'oniqSide'):
          msg = messaging.new_message(service, valid=True)
          if service == 'driverMonitoringState':
            msg.driverMonitoringState.activePolicy = 'wheeltouch'
          others.send(service, msg)
        time.sleep(0.005)
        sm = frame(k, 0.0, 100.0)
        sm['radarState'].leadOne = sm['radarState'].leadTwo
        sm['modelV2'].leadsV3[0].prob = 0.0
        planner.update(sm)
        k += 1
        if done():
          return
      self.fail("nothing came through")
    until(lambda: button.presses == 0 and button.away == 0.0 and button.read().corners is not None)
    until(lambda: True, [(RES, True)])
    self.assertEqual((button.phase, planner.published_should_stop), (Phase.wait, True))
    until(lambda: button.active, [(RES, False)])
    until(lambda: planner.published_a_target >= start_button.SET_OFF - 1e-6)
    self.assertFalse(planner.published_should_stop)
    self.assertEqual(self.car.v_cruise_helper.v_cruise_kph, 70.0)


class FakeSM(dict):
  """card's inputs: openpilot on."""
  def __init__(self):
    super().__init__(carControl=car.CarControl.new_message(enabled=True), pandaStates=[], onroadEvents=[])
    self.frame, self.updated, self.logMonoTime = 1, dict.fromkeys(self, False), dict.fromkeys(self, 0)

  def update(self, timeout):
    pass

  def all_alive(self, services):
    return True
