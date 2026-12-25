"""The car park limit: recognised only down a ramp of this drive, in the dark, and off a road at once; the plan is only ever
lowered, evenly, and any doubt or a pedal gives it back."""
import math
import time
from types import SimpleNamespace as NS

import numpy as np

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.garage import garaged
from openpilot.oniq.garage.place import Place
from openpilot.oniq.garage.scene import CLASSES, HEIGHT, WIDTH, Scene, picture
from openpilot.oniq.garage.speed import AFTER, FOOT, JERK, LIMIT, MAX_DECEL, PARAM, SERVICE, GarageSpeed
from openpilot.oniq.long.tests.test_live import DEFAULTS, Car, lead, lead_sm
from openpilot.system.manager.process_config import managed_processes, oniq_garage

CP = NS(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_9")


class Drive:
  """place.py fed like garaged does: motion at 10 Hz, a picture a second."""
  def __init__(self, inside=False):
    self.place, self.now = Place(), 100.
    if inside:
      self.go(6, pitch=-8.)

  def go(self, seconds, kph=15., pitch=0., see='garage', score=.95, exposure=5.):
    for _ in range(seconds):
      for _ in range(10):
        self.place.move(kph/3.6, pitch, .1)
      self.now += 1.
      scores = np.full(len(CLASSES), (1 - score)/(len(CLASSES) - 1))
      scores[CLASSES.index(see)] = score
      self.place.see(self.now, kph/3.6, scores, exposure)
    return self.place.inside

  def road(self, seconds=30, **kw):
    return self.go(seconds, **{'kph': 25., 'see': 'day_street', 'exposure': .1, **kw})


class TestPlace(OpenpilotTestCase):
  def test_down_a_ramp_from_the_street(self):
    d = Drive()
    self.assertFalse(d.road())
    d.go(4, pitch=-8., see='covered_entrance')
    self.assertTrue(d.go(4, pitch=-8.))

  def test_not_from_pictures_alone(self):
    self.assertFalse(Drive().go(60))  # a start in a car park, but a yard at dusk can look the same

  def test_not_without_a_ramp(self):
    for name, how in (("dark road that looks like a car park", {}), ("tunnel or underpass slope", {'pitch': -3.}), ("up a ramp", {'pitch': 8.})):
      with self.subTest(name):
        d = Drive()
        d.road()
        self.assertFalse(d.go(60, **how))

  def test_not_on_a_steep_street(self):
    for name, how in (("by day", {'see': 'garage', 'exposure': .3}), ("at night", {'see': 'night_street', 'exposure': 10.}),
                      ("in a tunnel", {'see': 'tunnel', 'exposure': 5.}), ("too fast", {'kph': 35.})):
      with self.subTest(name):
        d = Drive()
        d.road()
        self.assertFalse(d.go(30, pitch=-7., **how))

  def test_not_long_after_the_ramp(self):
    d = Drive()
    d.road()
    d.go(5, pitch=-8., see='night_street')
    d.go(20, see='tunnel', kph=20.)
    self.assertFalse(d.go(20))

  def test_one_odd_picture_inside_does_not_end_it(self):
    d = Drive(inside=True)
    d.go(8)
    self.assertTrue(d.go(1, see='covered_entrance'))
    d.go(2, see='night_street')
    self.assertTrue(d.go(1))

  def test_out(self):
    for name, how, seconds in (("daylight, though it looks like a car park", {'exposure': .5}, 2), ("the street at night", {'see': 'night_street'}, 2),
                               ("faster than anyone drives inside", {'kph': 41.}, 1)):
      with self.subTest(name):
        d = Drive(inside=True)
        d.go(10)
        d.go(5, pitch=8.)
        self.assertFalse(d.go(seconds, **how))
        if name != "the street at night":
          self.assertFalse(d.go(60))  # a new ramp is needed

  def test_out_at_night_for_good(self):
    d = Drive(inside=True)
    d.go(10)
    d.go(5, pitch=8.)
    d.go(3, see='night_street', exposure=10.)
    self.assertFalse(d.go(60))

  def test_a_parked_car_that_sees_one_odd_picture_stays_inside(self):
    d = Drive(inside=True)
    d.go(10)
    d.go(60, kph=0., see='night_street')
    self.assertTrue(d.go(2))

  def test_a_hole_in_the_pictures_ends_it(self):
    d = Drive(inside=True)
    d.go(10)
    d.now += 2.
    self.assertFalse(d.go(1, see='tunnel'))
    self.assertTrue(d.go(1))
    d.now += 6.
    self.assertFalse(d.go(60))  # the car may have left: a new ramp is needed
    self.assertTrue(d.go(6, pitch=-8.))


class TestScene(OpenpilotTestCase):
  def test_picture_is_the_mean_colour_of_each_cell(self):
    stride, uv = WIDTH + 64, (WIDTH + 64)*(HEIGHT + 16)
    data = np.zeros(uv + stride*HEIGHT//2, np.uint8)
    data[:stride*HEIGHT] = 235
    data[:stride*HEIGHT//2] = 16  # the upper half black
    data[uv:] = 128
    image = picture(NS(width=WIDTH, height=HEIGHT, stride=stride, uv_offset=uv, data=data))
    self.assertEqual(image.shape, (18, 32, 3))
    self.assertTrue((image[:9] == 0).all() and (image[9:] == 255).all())
    with self.assertRaises(ValueError):
      picture(NS(width=1928, height=1208, stride=2048, uv_offset=0, data=data))

  def test_probabilities_and_a_fresh_start_after_a_hole(self):
    rng = np.random.default_rng(0)
    a, b = rng.integers(0, 255, (2, 18, 32, 3), dtype=np.uint8)
    scene = Scene()
    first = scene.score(1., b)
    self.assertAlmostEqual(float(first.sum()), 1., places=5)
    scene.score(2., a)
    self.assertFalse(np.allclose(scene.score(3., b), first))
    np.testing.assert_array_equal(scene.score(9., b), first)


class TestWatcher(OpenpilotTestCase):
  def test_motion_and_pictures_reach_the_place(self):
    calls = []
    place = NS(entitled=False, move=lambda *a: calls.append(a), see=lambda *a: calls.append(a))
    w = garaged.Watcher(NS(score=lambda t, image: 'scores'), place)
    w.move(10., 5., [0., math.radians(-8.), 0.])
    w.move(10.1, 5., [])
    w.move(20., 5., [])
    w.see(20., 5., None, 3.)
    self.assertEqual([round(c[2], 3) for c in calls[:3]], [0., .1, garaged.MAX_STEP])
    self.assertAlmostEqual(calls[0][1], -8.)
    self.assertEqual(calls[3], (20., 5., 'scores', 3.))



class Feed(dict):
  """A live oniqGarage. age: s since its picture."""
  def __init__(self, inside=True, age=.5):
    msg = messaging.new_message(SERVICE)
    super().__init__({SERVICE: msg.oniqGarage})
    self.valid, self.age, self[SERVICE].inside = {SERVICE: True}, age, inside

  def update(self, timeout):
    self[SERVICE].captureNs = int((time.monotonic() - self.age)*1e9)


class GarageCar(Car):
  """test_live's lagged car behind the real planner, with the car park answer and the slope of the road."""
  def __init__(self, kph, on=True, **feed):
    super().__init__(kph/3.6, **{PARAM: on})
    self.p.garage.sm = Feed(**feed)

  def drive(self, seconds, pitch=0., set_kph=30., **state):
    for _ in range(round(seconds/DT_MDL)):
      sm = lead_sm(lead(status=False), self.v, self.a)
      sm['carState'].vCruise = set_kph
      sm['modelV2'].action.desiredAcceleration = state.get('model', 10.)
      sm['carState'].gasPressed, sm['carState'].brakePressed = state.get('gas', False), state.get('brake', False)
      sm['carControl'] = NS(longActive=state.get('active', True), orientationNED=[0., math.radians(pitch), 0.])
      sm['radarState'].mdMonoTime = 0
      sm.logMonoTime.update(modelV2=0, radarState=0, carState=0)
      sm.all_checks = lambda *a, **k: state.get('fresh', True)
      self.step(sm)
    return self.v*3.6


class TestPlanner(OpenpilotTestCase):
  def test_twenty_on_the_level_and_slower_down_a_ramp(self):
    car = GarageCar(27.)
    self.assertAlmostEqual(car.drive(15), LIMIT*3.6, delta=.7)
    self.assertAlmostEqual(car.drive(8, pitch=-8.), FOOT*3.6, delta=.7)
    self.assertAlmostEqual(car.drive(15), LIMIT*3.6, delta=.7)
    self.assertGreaterEqual(min(car.out), -MAX_DECEL - 1e-6)
    self.assertLessEqual(car.steps(1).max(), JERK*DT_MDL + 1e-5)

  def test_never_above_the_plan_without_it(self):
    for kph, pitch, set_kph in ((27., 0., 30.), (10., -8., 30.), (5., 0., 60.), (18., -8., 15.)):
      with self.subTest(kph=kph, pitch=pitch):
        car, plain = GarageCar(kph), GarageCar(kph, on=False)
        for _ in range(200):
          plain.v, plain.a, plain.x = car.v, car.a, car.x
          car.drive(DT_MDL, pitch, set_kph)
          plain.drive(DT_MDL, pitch, set_kph)
          self.assertLessEqual(car.out[-1], plain.out[-1] + 1e-6)

  def test_no_limit(self):
    for name, feed, state in (("not inside", {'inside': False}, {}), ("old picture", {'age': 3.}, {}), ("late messages", {}, {'fresh': False}),
                              ("accelerator", {}, {'gas': True}), ("brake", {}, {'brake': True}), ("not controlling", {}, {'active': False})):
      with self.subTest(name):
        car, plain = GarageCar(27., **feed), GarageCar(27., on=False)
        for c in (car, plain):
          c.drive(5, **state)
        self.assertEqual(car.out, plain.out)

  def test_not_built_elsewhere(self):
    self.assertIsNone(GarageSpeed.create(CP, None))
    self.assertIsNone(GarageSpeed.create(NS(openpilotLongitudinalControl=False, carFingerprint="HYUNDAI_IONIQ_9"), DEFAULTS))
    self.assertIsNone(GarageSpeed.create(NS(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_5"), DEFAULTS))

  def test_letting_go_and_taking_over_make_no_step(self):
    for name, change in (("setting off", lambda c: c.set(**{PARAM: False})), ("left the car park", lambda c: setattr(c.p.garage, 'sm', Feed(inside=False)))):
      with self.subTest(name):
        car = GarageCar(27.)
        car.drive(2.5)
        self.assertLess(car.out[-1], -.4)
        start = len(car.out)
        change(car)
        car.drive(2.5)  # later the plan without the limit nears the set speed at its own, higher jerk
        self.assertGreater(car.out[-1], 0.)
        self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)
    car = GarageCar(27., on=False)
    car.drive(3)
    start = len(car.out)
    car.set(**{PARAM: True})
    car.drive(3)
    self.assertLess(car.out[-1], -.4)
    self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)

  def test_a_start_from_rest_is_not_delayed(self):
    for before in (0., .5, 1., 3.):  # s inside before the go
      with self.subTest(before=before):
        car, plain = GarageCar(0., inside=False), GarageCar(0., on=False)
        for c in (car, plain):
          c.drive(3 - before, model=-2.)
        car.p.garage.sm = Feed()
        for c in (car, plain):
          c.drive(before, model=-2.)
        self.assertIsNone(car.p.garage.cap)
        for c in (car, plain):
          c.drive(2, model=1.2)
        self.assertGreater(plain.v, 1.)
        self.assertEqual(car.out, plain.out)

  def test_a_limit_that_begins_at_a_crawl_does_not_hold_the_plan_back(self):
    car, plain = GarageCar(6., inside=False), GarageCar(6., on=False)
    for c in (car, plain):
      c.drive(1, model=0.)
    car.p.garage.sm = Feed()
    for c in (car, plain):
      for accel in np.arange(0., 1.2, 1.2*DT_MDL):  # quicker than JERK
        c.drive(DT_MDL, model=accel)
    self.assertGreater(plain.out[-1], 1.)
    self.assertEqual(car.out, plain.out)

  def test_a_stop_behind_the_limit_does_not_delay_the_next_start(self):
    car = GarageCar(24.)
    car.drive(1)
    self.assertLess(car.p.garage.cap, 0.)
    car.drive(6, model=-3.)
    self.assertLess(car.v, .1)
    plain = GarageCar(0., on=False)
    plain.drive(3, model=-3.)
    for c in (car, plain):
      c.drive(2, model=1.2)
    self.assertAlmostEqual(car.v, plain.v, delta=.05)

  def test_a_limit_left_over_at_a_standstill_is_dropped_at_once(self):
    car, plain = GarageCar(0.), GarageCar(0., on=False)
    for c in (car, plain):
      c.drive(1, model=-.5)
    car.p.garage.cap = -.5
    for c in (car, plain):
      c.drive(2, model=1.2)
    self.assertEqual(car.out, plain.out)

  def test_braking_nearly_to_a_stop_and_going_again_makes_no_larger_step(self):
    def largest(on, kph, pitch, warm, brake, go_kph, jerk):
      car = GarageCar(kph, on=on)
      car.drive(warm, pitch=pitch)
      while car.v*3.6 > go_kph:
        car.drive(DT_MDL, pitch=pitch, model=brake)
      start = len(car.out)
      for accel in np.minimum(1.2, brake + jerk*DT_MDL*np.arange(1, 60)):
        car.drive(DT_MDL, pitch=pitch, model=accel)
      return np.diff(car.out[start - 1:]).max()

    rng = np.random.default_rng(3)
    cases = [(25.9, -8., 2.5, -3.2, 7.6, 7.6), (24.65, -8., 3.28, -3.16, 7.18, 6.1), (23.96, -8., 3.23, -2.26, 4.95, 6.41)]
    cases += [(rng.uniform(20, 30), rng.choice([0., -8.]), rng.uniform(1, 4),
               -rng.uniform(1., 3.5), rng.uniform(1.4, 9), rng.uniform(1., 8.)) for _ in range(30)]
    for case in cases:
      with self.subTest(case=case):
        self.assertLessEqual(largest(True, *case), largest(False, *case) + 1e-4)

  def test_a_limit_left_over_at_a_crawl_lets_go_quickly(self):
    car = GarageCar(26.94)
    car.drive(2.74, pitch=-8.)
    while car.v*3.6 > 6.31:
      car.drive(DT_MDL, pitch=-8., model=-1.5)
    for accel in np.minimum(1.2, -1.5 + 9.44*DT_MDL*np.arange(1, 41)):
      car.drive(DT_MDL, pitch=-8., model=accel)
    self.assertGreater(car.v, 2.2)  # 2.3 m/s after 2 s; 2.1 when it lets go at JERK

  def test_a_pedal_ends_the_old_limit(self):
    for pedal in ("gas", "brake"):
      with self.subTest(pedal):
        car = GarageCar(30.)
        car.drive(1.6)
        self.assertLess(car.out[-1], -.7)
        car.drive(2, **{pedal: True})
        self.assertGreater(car.out[-1], 0.)
        start = len(car.out)
        car.drive(1)
        self.assertLess(car.out[-1], car.out[start - 1])
        self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)

  def test_taking_over_from_a_harder_braking_candidate_makes_no_step(self):
    car = GarageCar(30.)
    car.drive(.5)
    self.assertGreater(car.out[-1], -.5)
    car.drive(DT_MDL, model=-.8)
    self.assertAlmostEqual(car.out[-1], -.8, places=5)
    start = len(car.out)
    car.drive(.3)
    self.assertLess(car.out[-1], -.8)
    self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)

  def test_slow_until_the_whole_car_is_past_the_foot(self):
    car = GarageCar(20.)
    car.drive(12, pitch=-8.)
    self.assertAlmostEqual(car.v, FOOT, delta=.2)
    foot, start = car.x, len(car.out)
    while car.x - foot < AFTER - .3:
      car.drive(DT_MDL)
    self.assertGreater(car.x - foot, 4.)
    self.assertLess(max(car.out[start:]), .1)
    car.drive(2)
    self.assertGreater(car.out[-1], .3)

  def test_late_messages_let_go_evenly(self):
    car = GarageCar(27.)
    car.drive(2.5)
    start = len(car.out)
    car.drive(1, fresh=False)
    self.assertLessEqual(car.steps(start).max(), JERK*DT_MDL + 1e-5)


class TestProcess(OpenpilotTestCase):
  def test_runs_only_onroad_on_this_car_with_the_setting(self):
    params = Params()
    self.assertFalse(params.get_default_value(PARAM))
    params.put_bool(PARAM, True, block=True)
    self.assertTrue(oniq_garage(True, params, CP))
    self.assertFalse(oniq_garage(False, params, CP))
    self.assertFalse(oniq_garage(True, params, NS(openpilotLongitudinalControl=False, carFingerprint="HYUNDAI_IONIQ_9")))
    self.assertFalse(oniq_garage(True, params, NS(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_5")))
    params.put_bool(PARAM, False, block=True)
    self.assertFalse(oniq_garage(True, params, CP))
    self.assertEqual(managed_processes['garaged'].module, garaged.__name__)
