"""The alley limit: from the width of the way and the painted lanes, not on a road; the plan is only ever lowered, evenly."""
import math
from types import SimpleNamespace as NS

import numpy as np

from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.alley.speed import MAX_ACCEL, OVERRIDE, PARAM, Alley, AlleySpeed
from openpilot.oniq.garage.speed import JERK, LIMIT, MAX_DECEL
from openpilot.oniq.long.tests.test_live import DEFAULTS, Car, lead, lead_sm

CP = NS(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_9")
ALLEY = {'left': 2.6, 'right': 2.7, 'lines': (.02, .4, .3, .02)}
RAMP = {'left': 4.5, 'right': 3., 'lines': (.02, .6, .5, .02)}
ROAD = {'left': 6., 'right': 5., 'lines': (.8, .95, .95, .7)}


def shape(left, right, lines):
  return NS(roadEdges=[NS(y=[-left]*33), NS(y=[right]*33)], laneLineProbs=list(lines))


class Way:
  def __init__(self):
    self.alley = Alley()

  def go(self, metres, kph=20., pitch=0., **how):
    for _ in range(round(metres/(kph/3.6*DT_MDL))):
      self.alley.update(kph/3.6, pitch, shape(**how), DT_MDL)
    return self.alley.inside


class TestAlley(OpenpilotTestCase):
  def test_from_the_road_into_an_alley_and_out(self):
    w = Way()
    self.assertFalse(w.go(100, **ROAD))
    self.assertFalse(w.go(15, **ALLEY))
    self.assertTrue(w.go(30, **ALLEY))
    self.assertTrue(w.go(3, **ROAD))  # one wide place, like a crossing of alleys
    self.assertFalse(w.go(15, **ROAD))

  def test_not_on_a_road(self):
    for name, how, kph in (("wide", {**ALLEY, 'left': 4., 'right': 4.}, 20.),
                           ("a lane beside ours", {**ALLEY, 'lines': (.02, .4, .3, .5)}, 20.),
                           ("room for a lane on one side", {**ALLEY, 'left': 1., 'right': 5.2}, 20.),
                           ("one painted lane between kerbs", {**ALLEY, 'lines': (.02, .8, .8, .02)}, 20.),
                           ("faster than anyone enters an alley", ALLEY, 35.)):
      with self.subTest(name):
        w = Way()
        w.go(100, **ROAD)
        self.assertFalse(any(w.go(kph/3.6*DT_MDL, kph=kph, **how) for _ in range(600)))  # at no moment

  def test_painted_lanes_end_it_though_the_way_stays_narrow(self):
    for name, lines in (("a lane beside ours", (.02, .4, .3, .6)), ("our own lane", (.02, .95, .95, .02))):
      for shape_, pitch in ((ALLEY, 0.), (RAMP, -8.)):
        with self.subTest(name, pitch=pitch):
          w = Way()
          self.assertTrue(w.go(60, pitch=pitch, **shape_))
          self.assertFalse(w.go(20, pitch=pitch, **{**shape_, 'lines': lines}))

  def test_speeding_up_far_beyond_ends_it(self):
    w = Way()
    self.assertTrue(w.go(60, **ALLEY))
    self.assertTrue(w.go(20, kph=35., **ALLEY))
    self.assertFalse(w.go(20, kph=46., **ALLEY))

  def test_waiting_changes_nothing(self):
    for how in (ALLEY, ROAD):
      w = Way()
      before = w.go(60, **how)
      other = shape(**(ROAD if how is ALLEY else ALLEY))
      for _ in range(2000):
        w.alley.update(0., 0., other, DT_MDL)
      self.assertEqual(w.alley.inside, before)

  def test_a_steep_narrow_way_down_at_once_and_a_little_beyond(self):
    ramp = RAMP
    w = Way()
    w.go(50, **ramp)
    self.assertFalse(w.alley.inside)
    self.assertTrue(w.go(3, pitch=-8., **ramp))
    self.assertTrue(w.go(4, **ramp))
    self.assertFalse(w.go(3, **ramp))
    for name, pitch, how in (("wide road down", -8., ROAD), ("up", 8., ramp), ("gentle", -5., ramp)):
      with self.subTest(name):
        w = Way()
        w.go(50, **how)
        self.assertFalse(w.go(50, pitch=pitch, **how))

  def test_a_wide_steep_road_is_no_ramp_even_at_the_start(self):
    for width in (10.5, 12., 14.):
      for lines in (ROAD['lines'], (.02, .1, .1, .02)):
        with self.subTest(width=width, lines=lines):
          w = Way()
          self.assertFalse(any(w.go(.4, kph=30., pitch=-7., left=width/2, right=width/2, lines=lines) for _ in range(750)))

  def test_nothing_counts_before_the_way_has_been_seen_for_a_while(self):
    w = Way()
    self.assertFalse(w.go(9.5, pitch=-8., **RAMP))
    self.assertTrue(w.go(4, pitch=-8., **RAMP))

  def test_a_ramp_ends_where_the_way_widens(self):
    w = Way()
    self.assertTrue(w.go(30, pitch=-7., left=4., right=4., lines=RAMP['lines']))
    self.assertFalse(w.go(12, pitch=-7., left=7., right=7., lines=RAMP['lines']))
    self.assertFalse(any(w.go(1, pitch=-7., left=7., right=7., lines=RAMP['lines']) for _ in range(300)))

  def test_a_steep_narrow_road_at_road_speed_is_no_ramp(self):
    w = Way()
    self.assertFalse(any(w.go(1, kph=46., pitch=-8., **RAMP) for _ in range(200)))
    w = Way()
    self.assertTrue(w.go(30, kph=40., pitch=-8., **RAMP))
    self.assertFalse(w.go(1, kph=46., pitch=-8., **RAMP))

  def test_no_shape_no_alley(self):
    w = Way()
    self.assertTrue(w.go(60, **ALLEY))
    w.alley.update(5., 0., NS(roadEdges=[], laneLineProbs=[]), DT_MDL)
    self.assertFalse(w.alley.inside)


class AlleyCar(Car):
  """The planner's car in an alley, or on a road."""
  def __init__(self, kph, on=True, how=ALLEY, **settings):
    super().__init__(kph/3.6, **{PARAM: on, **settings})
    self.how = how
    for _ in range(200):
      self.p.alley.alley.update(5., 0., shape(**how), DT_MDL)

  def drive(self, seconds, set_kph=50., **state):
    for _ in range(round(seconds/DT_MDL)):
      sm = lead_sm(lead(status=False), self.v, self.a)
      sm['carState'].vCruise = set_kph
      sm['modelV2'].action.desiredAcceleration = state.get('model', 10.)
      sm['modelV2'].roadEdges, sm['modelV2'].laneLineProbs = shape(**self.how).roadEdges, shape(**self.how).laneLineProbs
      sm['carState'].gasPressed, sm['carState'].brakePressed = state.get('gas', False), state.get('brake', False)
      sm['carControl'] = NS(enabled=state.get('enabled', True), longActive=state.get('active', True),
                             orientationNED=[0., math.radians(state.get('pitch', 0.)), 0.])
      sm['radarState'].mdMonoTime = 0
      sm.logMonoTime.update(modelV2=0, radarState=0, carState=0)
      sm.all_checks = lambda *a, **k: state.get('fresh', True)
      self.step(sm)
    return self.v*3.6


class TestPlanner(OpenpilotTestCase):
  def test_twenty_and_gently(self):
    car, plain = AlleyCar(27.), AlleyCar(27., on=False)
    self.assertAlmostEqual(car.drive(12), LIMIT*3.6, delta=.7)
    self.assertGreater(plain.drive(12), 40.)
    self.assertGreaterEqual(min(car.out), -MAX_DECEL - 1e-6)
    self.assertLessEqual(car.steps(1).max(), JERK*DT_MDL + 1e-5)
    car, plain = AlleyCar(6.), AlleyCar(6., on=False)
    car.drive(6)
    plain.drive(6)
    self.assertLessEqual(max(car.out[20:]), MAX_ACCEL + 1e-6)
    self.assertGreater(max(plain.out), MAX_ACCEL + .2)

  def test_never_above_the_plan_without_it(self):
    for kph, pitch, set_kph in ((27., 0., 30.), (10., -8., 30.), (4., 0., 60.), (18., 0., 15.)):
      with self.subTest(kph=kph, pitch=pitch):
        car, plain = AlleyCar(kph), AlleyCar(kph, on=False)
        for _ in range(200):
          plain.v, plain.a, plain.x = car.v, car.a, car.x
          car.drive(DT_MDL, set_kph, pitch=pitch)
          plain.drive(DT_MDL, set_kph, pitch=pitch)
          self.assertLessEqual(car.out[-1], plain.out[-1] + 1e-6)

  def test_no_limit(self):
    for name, feed, state in (("road", {'how': ROAD}, {}), ("late messages", {}, {'fresh': False}), ("accelerator", {}, {'gas': True}),
                              ("brake", {}, {'brake': True}), ("not controlling", {}, {'active': False})):
      with self.subTest(name):
        car, plain = AlleyCar(27., **feed), AlleyCar(27., on=False)
        for c in (car, plain):
          c.drive(5, **state)
        self.assertEqual(car.out, plain.out)

  def test_the_accelerator_above_the_limit_turns_it_off_until_the_alley_ends(self):
    car = AlleyCar(27.)
    car.drive(.5, gas=True)
    car.drive(4)
    self.assertGreater(car.v, 30/3.6)
    car.v = 25/3.6
    car.how = ROAD
    car.drive(4)
    self.assertFalse(car.p.alley.overridden)
    slow = AlleyCar(15.)
    slow.drive(.5, gas=True)  # below the limit it is only a push, not a wish to go faster
    self.assertLess(slow.v, OVERRIDE)
    self.assertAlmostEqual(slow.drive(12), LIMIT*3.6, delta=.7)

  def test_the_accelerator_before_engaging_does_not_turn_it_off(self):
    car = AlleyCar(27.)
    car.drive(.5, gas=True, enabled=False, active=False)
    self.assertAlmostEqual(car.drive(12), LIMIT*3.6, delta=.7)

  def test_a_wide_steep_road_right_after_a_start_or_switching_on(self):
    wide = {'left': 6., 'right': 6., 'lines': ROAD['lines']}
    for name, kph in (("start", 0.), ("switched on", 36.)):
      with self.subTest(name):
        car, plain = AlleyCar(kph, on=name == "start", how=wide), AlleyCar(kph, on=False, how=wide)
        car.p.alley.alley = Alley()
        for c in (car, plain):
          c.drive(1, pitch=-8.)
        car.set(**{PARAM: True})
        for c in (car, plain):
          c.drive(20, pitch=-8.)
        self.assertEqual(car.out, plain.out)

  def test_a_ramp_that_opens_onto_a_road_lets_go_evenly(self):
    car = AlleyCar(27., how=RAMP)
    car.drive(4, pitch=-8.)
    self.assertLess(car.v, 23/3.6)
    car.how, start = {'left': 6., 'right': 6., 'lines': ROAD['lines']}, len(car.out)
    car.drive(2.5, pitch=-8.)
    self.assertFalse(car.p.alley.alley.inside)
    self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)
    self.assertGreater(car.drive(15, pitch=-8.), 40.)

  def test_ending_and_switching_make_no_step(self):
    for name, change in (("setting off", lambda c: c.set(**{PARAM: False})), ("out of the alley", lambda c: setattr(c, 'how', ROAD))):
      with self.subTest(name):
        car = AlleyCar(27.)
        car.drive(2.5)
        self.assertLess(car.out[-1], -.4)
        start = len(car.out)
        change(car)
        car.drive(2.)
        self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)

  def test_braking_nearly_to_a_stop_and_going_again_makes_no_larger_step(self):
    def largest(on, kph, warm, brake, go_kph, jerk):
      car = AlleyCar(kph, on=on)
      car.drive(warm)
      while car.v*3.6 > go_kph:
        car.drive(DT_MDL, model=brake)
      start = len(car.out)
      for accel in np.minimum(1.2, brake + jerk*DT_MDL*np.arange(1, 60)):
        car.drive(DT_MDL, model=accel)
      return np.diff(car.out[start - 1:]).max()

    rng = np.random.default_rng(5)
    for _ in range(30):
      case = (rng.uniform(20, 30), rng.uniform(1, 4), -rng.uniform(1., 3.5), rng.uniform(1.4, 9), rng.uniform(1., 8.))
      with self.subTest(case=case):
        self.assertLessEqual(largest(True, *case), largest(False, *case) + 1e-4)

  def test_a_start_from_rest_is_not_delayed(self):
    car, plain = AlleyCar(0.), AlleyCar(0., on=False)
    for c in (car, plain):
      c.drive(2, model=-2.)
      while c.v < 5/3.6:
        c.drive(DT_MDL, model=.9)
    self.assertEqual(car.out, plain.out)

  def test_only_on_this_car_and_off_by_default(self):
    self.assertIsNone(AlleySpeed.create(CP, None))
    self.assertIsNone(AlleySpeed.create(NS(openpilotLongitudinalControl=False, carFingerprint="HYUNDAI_IONIQ_9"), DEFAULTS))
    self.assertIsNone(AlleySpeed.create(NS(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_5"), DEFAULTS))
    self.assertFalse(Params().get_default_value(PARAM))
