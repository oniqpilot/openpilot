"""Longitudinal settings changed while driving (oniq/long/live.py): no step in the plan, nothing dropped in the middle
of what it is doing, no file read by the planner, and the same plan as before when nothing changes."""
import builtins
import time
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.alley import speed as alley_speed
from openpilot.oniq.garage import speed as garage_speed
from openpilot.oniq.long import early_decel, model_stop, speed_camera
from openpilot.oniq.long.live import long_settings
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM
from openpilot.oniq.long.tests.test_early_decel import lead
from openpilot.oniq.long.tests.test_early_decel import sm_of as lead_sm
from openpilot.oniq.long.tests.test_model_stop import model_msg, radar, stock_e2e
from openpilot.oniq.long.tests.test_model_stop import sm_of as model_sm
from openpilot.oniq.long.tests.test_speed_camera import message
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS, LongitudinalPlanner

CP = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5, carFingerprint="HYUNDAI_IONIQ_9")
CLOSER = "CloserLeadStop"
DEFAULTS = {FOLLOW_PARAM: False, OFFSET_PARAM: 0, model_stop.PARAM: False, speed_camera.PARAM: False, early_decel.PARAM: False, CLOSER: False,
            garage_speed.PARAM: False, alley_speed.PARAM: False}
EPS = 1e-6


class Sign:
  """The posted sign: a limit, how often it was asked for and how often it was skipped."""

  def __init__(self, limit):
    self.limit, self.reads, self.skips = limit, 0, 0

  def skip(self):
    self.skips += 1

  def update(self):
    self.reads += 1
    return self.limit


class Car:
  """A lagged car behind a planner whose settings can be changed, like plannerd's reader does."""

  def __init__(self, v0, limit=None, **on):
    self.live = NS(values={**DEFAULTS, **on})
    self.p = LongitudinalPlanner(CP, init_v=v0, live=self.live)
    self.p.road_speed_limit.sign = Sign(limit)
    self.p.long_pack = None
    self.x, self.v, self.a = 0., v0, 0.
    self.queue = [0.] * 5
    self.out, self.speeds = [], []

  def set(self, **changed):
    self.live.values = {**self.live.values, **changed}

  def step(self, sm):
    for pedal in ("gasPressed", "brakePressed"):  # the queue guard always reads them
      if not hasattr(sm['carState'], pedal):
        setattr(sm['carState'], pedal, False)
    self.p.update(sm)
    self.out.append(float(self.p.published_a_target))
    self.queue.append(self.out[-1])
    self.a += (self.queue.pop(0) - self.a) * DT_MDL / 0.25
    self.v = max(0., self.v + self.a * DT_MDL)
    self.x += self.v * DT_MDL
    self.speeds.append(self.v)

  def cruise(self, seconds, set_kph=90.):
    for _ in range(round(seconds / DT_MDL)):
      sm = lead_sm(lead(status=False), self.v, self.a)
      sm['carState'].vCruise = set_kph
      self.step(sm)

  def steps(self, start):
    return np.abs(np.diff(self.out[start - 1:]))


def cruise_step(v):
  return float(np.interp(v, J_CRUISE_BP, J_CRUISE_VALS)) * DT_MDL + EPS


class TestRoadSpeedLimit(OpenpilotTestCase):
  def test_off_speeds_up_to_the_set_speed_at_the_cruise_jerk_and_on_slows_again(self):
    car = Car(50 / 3.6, limit=50, **{FOLLOW_PARAM: True})
    car.cruise(10)
    self.assertAlmostEqual(car.v * 3.6, 50, delta=1)
    start = len(car.out)
    car.set(**{FOLLOW_PARAM: False})
    car.cruise(60)
    self.assertGreater(car.out[start], car.out[start - 1])  # from the first frame
    self.assertLessEqual(car.steps(start).max(), cruise_step(50 / 3.6))
    self.assertAlmostEqual(car.v * 3.6, 90, delta=1)
    plain = Car(50 / 3.6)  # the same speed-up without the feature, with the test car's own overshoot
    plain.cruise(60)
    self.assertLessEqual(max(car.speeds), max(plain.speeds) + 0.05)
    start = len(car.out)
    car.set(**{FOLLOW_PARAM: True})
    car.cruise(60)
    self.assertLess(car.out[start], car.out[start - 1])
    self.assertLessEqual(car.steps(start).max(), cruise_step(50 / 3.6))
    self.assertGreaterEqual(min(car.out[start:]), -0.5 - EPS)  # the cruise braking limit
    self.assertAlmostEqual(car.v * 3.6, 50, delta=1)

  def test_offset_moves_the_target_without_a_step(self):
    car = Car(50 / 3.6, limit=50, **{FOLLOW_PARAM: True})
    car.cruise(10)
    for offset, kph in ((30, 80), (-30, 20), (0, 50)):
      with self.subTest(offset=offset):
        start = len(car.out)
        car.set(**{OFFSET_PARAM: offset})
        car.cruise(60)
        self.assertAlmostEqual(car.v * 3.6, kph, delta=1)
        self.assertLessEqual(car.steps(start).max(), cruise_step(20 / 3.6))
    car.set(**{OFFSET_PARAM: 30})
    car.cruise(30, set_kph=60)
    self.assertLess(car.v * 3.6, 61)

  def test_the_sign_is_skipped_on_every_frame_it_is_off(self):
    car = Car(50 / 3.6, limit=50)
    sign = car.p.road_speed_limit.sign
    car.cruise(1)
    self.assertEqual((sign.reads, sign.skips), (0, 20))
    car.set(**{FOLLOW_PARAM: True})
    car.cruise(1)
    self.assertEqual((sign.reads, sign.skips), (20, 20))

  def test_the_socket_is_opened_when_the_planner_is_built_even_if_off(self):
    with patch("openpilot.oniq.navi.hud_sign._can_socket") as opened:
      LongitudinalPlanner(CP, live=NS(values=DEFAULTS))
      opened.assert_called_once()


def model_drive(change_in=None, start_on=True, d0=50., v0=30 / 3.6):
  """A stop at a line with no lead, turned off in the phase change_in. Below 1.4 m/s from the start the model asks for
  an even -0.8, which the taper eases. Returns (car, phases)."""
  car = Car(v0, **{model_stop.PARAM: start_on})
  late = v0 > 2.
  if not late:
    car.p.output_a_target = car.p.a_cruise = car.a = -0.7
    car.queue = [-0.7] * 5
  started, phases = False, []
  rad = radar()
  for _ in range(800):
    a_e2e, started = stock_e2e(car.v, d0 - car.x, started) if late else (-0.8, True)
    if change_in is not None and car.p.model_stop.phase == change_in:
      car.set(**{model_stop.PARAM: False, speed_camera.PARAM: False, early_decel.PARAM: False, CLOSER: False})
      change_in = None
    car.step(model_sm(model_msg(d0 - car.x, car.v, a_e2e, 0.15 if late and car.v < 1.5 else 0.), rad, car.v, car.a))
    phases.append(car.p.model_stop.phase)
    if car.v < 0.01 and car.a < 0:
      break
  assert change_in is None and car.v < 0.01
  return car, phases


class TestSmoothModelStop(OpenpilotTestCase):
  def test_off_while_shaping_finishes_that_stop(self):
    for phase, d0, v0 in (("early", 50., 30 / 3.6), ("coast", 50., 30 / 3.6), ("taper", 1.65, 1.35)):
      with self.subTest(phase=phase):
        always, phases = model_drive(d0=d0, v0=v0)
        self.assertIn(phase, phases)
        self.assertNotEqual(always.out, model_drive(start_on=False, d0=d0, v0=v0)[0].out)
        car, _ = model_drive(phase, d0=d0, v0=v0)
        self.assertEqual(car.out, always.out)
        for _ in range(3):  # at rest the stop is over
          car.step(model_sm(model_msg(0., 0., -0.1), radar(), 0.))
        self.assertEqual(car.p.model_stop.phase, "idle")
        car.x, car.v, car.a = 0., 30 / 3.6, 0.
        for _ in range(40):  # and the next one is stock
          car.step(model_sm(model_msg(40. - car.x, car.v, -0.8), radar(), car.v, car.a))
          self.assertEqual(car.p.model_stop.phase, "idle")

  def test_a_stop_handed_back_to_stock_stays_stock_through_off_and_on(self):
    car = Car(10., **{model_stop.PARAM: True})

    def frames(n, ahead=False):
      for _ in range(n):
        car.step(model_sm(model_msg(40. - car.x, car.v, -0.8), radar(lead_one=ahead), car.v, car.a))
    frames(20)
    self.assertNotEqual(car.p.model_stop.phase, "idle")
    car.set(**{model_stop.PARAM: False})
    frames(5, ahead=True)
    frames(5)
    car.set(**{model_stop.PARAM: True})
    frames(25)
    self.assertGreater(car.v, 1.)  # still the same stop
    self.assertTrue(car.p.model_stop.stock)
    self.assertEqual(car.p.model_stop.phase, "idle")

  def test_off_while_idle_is_stock_from_the_next_frame(self):
    car = Car(10., **{model_stop.PARAM: True})
    car.set(**{model_stop.PARAM: False, speed_camera.PARAM: False, early_decel.PARAM: False, CLOSER: False})
    stock = Car(10.)
    for c in (car, stock):
      for _ in range(60):
        c.step(model_sm(model_msg(40. - c.x, c.v, -0.8), radar(), c.v, c.a))
    self.assertEqual(car.out, stock.out)
    self.assertEqual(car.p.model_stop.phase, "idle")

  def test_on_in_the_middle_of_a_stop_moves_at_the_release_jerk(self):
    for speed in (6., 1.35):
      with self.subTest(speed=speed):
        car = Car(speed)
        car.p.output_a_target = car.p.a_cruise = -0.7
        car.queue, car.a = [-0.7] * 5, -0.7
        dist = speed ** 2 / 1.4 + 0.35
        for frame in range(80):
          if frame == 5:
            car.set(**{model_stop.PARAM: True})
          car.step(model_sm(model_msg(dist - car.x, car.v, -0.8), radar(), car.v, car.a))
          if car.v <= model_stop.V_STOP:
            break
        self.assertNotEqual(car.p.model_stop.phase, "idle")
        self.assertLessEqual(car.steps(6).max(), model_stop.RELEASE_JERK * DT_MDL + EPS)


class Navi(dict):
  """A live oniqNavi with one 50 km/h camera."""
  alive = valid = {"oniqNavi": True}

  def __init__(self):
    super().__init__(oniqNavi=message(500))

  def update(self, timeout):
    self["oniqNavi"].controlStamp = self["oniqNavi"].ts = time.monotonic_ns()


class CameraCar(Car):
  def __init__(self, on):
    super().__init__(90 / 3.6, **{speed_camera.PARAM: on})
    self.p.camera.navi = Navi()

  def approach(self, frames, start=500.):
    for _ in range(frames):
      self.p.camera.navi["oniqNavi"].controlCamera.distance = start - self.x
      sm = lead_sm(lead(status=False), self.v, self.a)
      sm['carState'].vCruise = 90.
      sm['carState'].gasPressed = False
      sm['carControl'] = NS(longActive=True, orientationNED=[])
      self.step(sm)


class TestSpeedCamera(OpenpilotTestCase):
  JERK_STEP = speed_camera.JERK * DT_MDL + EPS

  def test_off_while_braking_releases_at_its_jerk_and_ends(self):
    car = CameraCar(True)
    car.approach(100)
    self.assertLess(car.out[-1], -0.4)
    self.assertAlmostEqual(car.out[-1], car.p.camera.cap)
    start = len(car.out)
    car.set(**{speed_camera.PARAM: False})
    car.approach(100)
    self.assertGreater(car.out[start], car.out[start - 1])
    self.assertLessEqual(car.steps(start).max(), self.JERK_STEP)
    self.assertIsNone(car.p.camera.cap)
    self.assertGreater(car.out[-1], -0.05)

  def test_on_near_a_camera_brakes_at_its_jerk(self):
    car = CameraCar(False)
    car.approach(100)
    self.assertIsNone(car.p.camera.cap)
    start = len(car.out)
    car.set(**{speed_camera.PARAM: True})
    car.approach(60)
    self.assertLess(car.out[-1], -0.8)
    self.assertLessEqual(car.steps(start).max(), self.JERK_STEP)

  def test_off_and_on_again_during_the_release_goes_on_from_there(self):
    car = CameraCar(True)
    car.approach(100)
    start = len(car.out)
    car.set(**{speed_camera.PARAM: False})
    car.approach(6)
    self.assertIsNotNone(car.p.camera.cap)
    car.set(**{speed_camera.PARAM: True})
    car.approach(60)
    self.assertLess(car.out[-1], -0.4)
    self.assertLessEqual(car.steps(start).max(), self.JERK_STEP)


class LeadCar(Car):
  """Toward a stopped car 150 m ahead at 50 km/h, seen by the radar."""

  def __init__(self, on):
    super().__init__(50 / 3.6, **{early_decel.PARAM: on})

  def approach(self, frames):
    for _ in range(frames):
      sm = lead_sm(lead(150. - self.x, 0., self.v), self.v, self.a)
      sm['carState'].vCruise = 60.
      self.step(sm)


class TestEarlyLeadDecel(OpenpilotTestCase):
  STEP = cruise_step(10.)  # the release uses the cruise jerk, larger at a lower speed; all of this is above 10 m/s

  def test_off_while_acting_releases_without_a_step(self):
    car = LeadCar(True)
    car.approach(60)
    self.assertTrue(car.p.early_decel.holding)
    self.assertAlmostEqual(car.out[-1], car.p.early_decel.a)
    self.assertLess(car.out[-1], -0.3)
    start = len(car.out)
    car.set(**{early_decel.PARAM: False, CLOSER: False})
    car.approach(60)
    self.assertGreater(car.out[start], car.out[start - 1])
    self.assertGreater(min(car.speeds), 10.)
    self.assertLessEqual(car.steps(start).max(), self.STEP)
    self.assertFalse(car.p.early_decel.holding)

  def test_on_waits_for_a_steady_lead_and_starts_without_a_step(self):
    car, stock = LeadCar(False), LeadCar(False)
    car.approach(40)
    stock.approach(48)
    car.set(**{early_decel.PARAM: True})
    car.approach(8)
    self.assertEqual(car.out, stock.out)  # PERSIST is 10 frames
    start = len(car.out)
    car.approach(30)
    self.assertTrue(car.p.early_decel.holding)
    # it starts from this frame's stock plan, so stock's own movement adds to its jerk, as for any new lead
    stock.approach(30)
    self.assertLessEqual(car.steps(start).max(), early_decel.EASE_JERK * DT_MDL + stock.steps(start).max() + EPS)

  def test_off_and_on_again_during_the_release_goes_on_from_there(self):
    car = LeadCar(True)
    car.approach(60)
    start = len(car.out)
    car.set(**{early_decel.PARAM: False, CLOSER: False})
    car.approach(3)
    self.assertTrue(car.p.early_decel.holding)
    car.set(**{early_decel.PARAM: True})
    car.approach(30)
    self.assertTrue(car.p.early_decel.holding)
    self.assertLessEqual(car.steps(start).max(), self.STEP)


class QueueCar(Car):
  """A steady radar lead that stands 30 m ahead, up to a stop close behind it. Slow enough for a gentle stop, which the closer gap needs."""

  def __init__(self, on, v0=3., gap=30.):
    super().__init__(v0, **{CLOSER: on})
    self.gap, self.now, self.state, self.gas = gap, 1_000_000_000, LongCtrlState.pid, False
    self.stopped = []

  def frame(self, d=None):
    self.now += 50_000_000
    v = self.v
    lead0 = lead(self.gap - self.x if d is None else d, 0., v)
    lead0.radarTrackId = 7
    sm = lead_sm(lead0, v, self.a)
    sm.logMonoTime = {'carState': self.now, 'modelV2': self.now, 'radarState': self.now}
    sm['radarState'].mdMonoTime = self.now
    sm['carState'].gasPressed, sm['carState'].brakePressed = self.gas, False
    sm['carState'].vCruise = 11.
    sm['selfdriveState'].personality = log.LongitudinalPersonality.aggressive
    sm['controlsState'].longControlState = LongCtrlState.off if self.gas else self.state
    self.step(sm)
    self.stopped.append(self.p.output_should_stop)

  def acting(self):
    return self.p.mpc.stop_offset > 0. or self.p.queue_brake != 0. or self.p.queue_hold_range is not None

  def until(self, condition, limit=600):
    for _ in range(limit):
      if condition(self):
        return
      self.frame()
    raise AssertionError("the scenario never got there")


class TestCloserLeadStop(OpenpilotTestCase):
  def test_off_during_the_approach_finishes_that_stop(self):
    for what, reached in (("offset", lambda c: c.p.mpc.stop_offset == 1.5), ("brake", lambda c: c.p.queue_brake < -0.05)):
      with self.subTest(what=what):
        always, car = QueueCar(True), QueueCar(True)
        # the queue guard needs a closer start than the plan itself ever leaves
        if what == "brake":
          for c in (always, car):
            c.gap, c.v, c.p.v_desired_filter.x = 6., 2., 2.
        car.until(reached)
        for _ in car.out:
          always.frame()
        self.assertTrue(car.acting())
        car.set(**{CLOSER: False})
        frames = 0
        while car.acting() and car.v > 0.01 and frames < 600:
          self.assertTrue(car.p.closer_stop)
          car.frame()
          always.frame()
          self.assertEqual((car.out[-1], car.stopped[-1]), (always.out[-1], always.stopped[-1]))
          frames += 1
        self.assertGreater(frames, 3)

  def test_off_waits_at_a_standstill_and_applies_once_moving(self):
    car = QueueCar(True)
    car.gap = 4.
    car.v = 0.
    car.frame()
    car.set(**{CLOSER: False})
    for _ in range(20):
      car.v = 0.
      car.frame()
      self.assertTrue(car.p.closer_stop)
    car.v, car.gap = 3., 40.
    car.p.queue_brake = 0.
    car.frame()
    self.assertFalse(car.p.closer_stop)
    self.assertTrue(car.p.queue_stop)  # the queue guard does not depend on the switch

  def test_the_queue_guard_stays_on_when_the_switch_goes_off_while_driving(self):
    # Merge check for feature/stop-gap-2m: the guard depends on the aggressive personality only.
    on, off, changed = QueueCar(True, v0=1.5, gap=3.6), QueueCar(False, v0=1.5, gap=3.6), QueueCar(True, v0=1.5, gap=60.)
    changed.frame()
    changed.set(**{CLOSER: False})
    changed.frame()
    self.assertFalse(changed.p.closer_stop)
    for car in (on, off, changed):
      for i in range(20):
        car.v = 1.5
        car.frame(5. - 0.075 * i)
      self.assertLess(car.p.queue_brake, -0.3)

  def test_a_queue_hold_is_not_let_go(self):
    car = QueueCar(True, v0=0.5, gap=3.5)
    for _ in range(10):  # the radar lead is confirmed
      car.v = 0.5
      car.frame(3.5)
    car.p.queue_hold_range = 3.5  # held, as after a stop request that the base plan dropped
    car.p.queue_brake = 0.
    car.set(**{CLOSER: False})
    for _ in range(20):
      car.v = 0.5
      car.frame(3.5)
      self.assertTrue(car.stopped[-1])
      self.assertTrue(car.p.closer_stop)

  def test_gas_lets_the_change_through_and_clears_the_queue(self):
    car = QueueCar(True)
    car.until(lambda c: c.p.mpc.stop_offset == 1.5)
    car.set(**{CLOSER: False})
    car.gas = True
    car.frame()
    self.assertFalse(car.p.closer_stop)
    self.assertEqual((car.p.mpc.stop_offset, car.p.queue_brake), (0., 0.))

  def test_off_while_idle_is_stock(self):
    car, stock = QueueCar(True, gap=120.), QueueCar(False, gap=120.)
    car.p.mpc.stop_offset = 0.
    car.set(**{CLOSER: False})
    for c in (car, stock):
      for _ in range(300):
        c.frame()
    self.assertEqual(car.out, stock.out)

  def test_on_during_an_approach_moves_the_gap_in_slowly(self):
    stock, car = QueueCar(False), QueueCar(False)
    for c in (stock, car):
      for _ in range(60):
        c.frame()
    start = len(car.out)
    self.assertGreater(car.gap - car.x, 15.)
    car.set(**{CLOSER: True})
    for c in (stock, car):
      for _ in range(300):
        c.frame()
    self.assertTrue(car.p.closer_stop)
    self.assertLess(car.gap - car.x, stock.gap - stock.x - 0.5)  # it did stop closer
    rest = next(i for i, v in enumerate(car.speeds) if i > start and v < 0.01)  # at rest shouldStop holds the car, not the plan
    self.assertLessEqual(np.abs(np.diff(car.out[start - 1:rest])).max(), 0.05)


class TestOneSnapshot(OpenpilotTestCase):
  def test_values_replaced_inside_a_frame_wait_for_the_next(self):
    car = QueueCar(False, v0=14., gap=200.)
    now = car.p.settings

    def replace(*args):
      car.set(**{OFFSET_PARAM: 15, CLOSER: True})
      return 70.
    car.p.road_speed_limit.cap = replace
    car.frame()
    self.assertIs(car.p.settings, now)
    self.assertEqual((car.p.road_speed_limit.offset_kph, car.p.closer_stop), (0, False))
    car.frame()
    self.assertEqual((car.p.road_speed_limit.offset_kph, car.p.closer_stop), (15, True))


def scenario(p):
  """Cruise, a radar lead far ahead, then a model stop with no lead; the same inputs whatever the planner answers."""
  out = []
  for i in range(700):
    v = max(0.4, 14. - 0.02 * i)
    if i < 450:
      sm = lead_sm(lead(max(8., 140. - 0.3 * i), 0., v, status=i > 60), v)
      sm['carState'].vCruise = 90.
      sm['modelV2'].roadEdges, sm['modelV2'].laneLineProbs = [], []
    else:
      sm = model_sm(model_msg(max(1., 40. - 0.2 * (i - 450)), v, -0.6), radar(), v)
    sm['selfdriveState'].personality = log.LongitudinalPersonality.standard
    sm['carState'].gasPressed = 300 <= i < 320
    sm['carControl'] = NS(longActive=True, orientationNED=[])
    now = 1_000_000_000 + i * 50_000_000
    sm.logMonoTime = {'carState': now, 'modelV2': now, 'radarState': now}
    if i < 450:
      sm['radarState'].mdMonoTime = now
      sm['radarState'].leadOne.radarTrackId = 7
      sm['selfdriveState'].personality = log.LongitudinalPersonality.aggressive
    sm['carState'].brakePressed = False
    p.update(sm)
    out.append((float(p.published_a_target), bool(p.output_should_stop), str(p.mpc.source), *p.a_desired_trajectory.tolist()))
  return out


class TestReader(OpenpilotTestCase):
  def planner(self, live):
    p = LongitudinalPlanner(CP, init_v=14., live=live)
    if p.road_speed_limit is not None:
      p.road_speed_limit.sign = Sign(50)
    if p.camera is not None:
      p.camera.navi = Navi()
    return p

  def test_same_plan_as_read_once_when_nothing_changes(self):
    params = Params()
    for on in (True, False):
      with self.subTest(on=on):
        for key, default in DEFAULTS.items():
          params.put(key, on if type(default) is bool else 5, block=True)
        live = long_settings(params)
        live.poll()
        self.assertEqual(scenario(self.planner(live)), scenario(self.planner(None)))

  def test_update_reads_no_file(self):
    params = Params()
    live = long_settings(params)
    p = self.planner(live)
    scenario(p)
    refuse = AssertionError("file access in update()")
    with patch.object(builtins, "open", side_effect=refuse), patch("os.stat", side_effect=refuse), patch("pathlib.Path.open", side_effect=refuse), \
         patch.object(Params, "get", side_effect=refuse), patch.object(Params, "get_bool", side_effect=refuse):
      for key, value in live.values.items():
        live.values = {**live.values, key: not value if type(value) is bool else 10}
        scenario(p)

  def test_the_planner_follows_a_written_param(self):
    params = Params()
    params.put_bool(FOLLOW_PARAM, True, block=True)
    live = long_settings(params)
    p = self.planner(live)
    params.put_bool(FOLLOW_PARAM, False, block=True)
    params.put(OFFSET_PARAM, 15, block=True)
    params.put_bool(model_stop.PARAM, True, block=True)
    live.poll()
    sm = lead_sm(lead(status=False))
    sm['carState'].gasPressed = sm['carState'].brakePressed = False
    p.update(sm)
    self.assertFalse(p.road_speed_limit.enabled)
    self.assertEqual(p.road_speed_limit.offset_kph, 15)
    self.assertTrue(p.model_stop.enabled)
    for param, feature in ((speed_camera.PARAM, p.camera), (early_decel.PARAM, p.early_decel), (garage_speed.PARAM, p.garage),
                           (alley_speed.PARAM, p.alley)):
      for on in (False, True):
        params.put_bool(param, on, block=True)
        live.poll()
        p.follow_settings()
        self.assertIs(feature.enabled, on)
    for on in (True, False):
      params.put_bool(CLOSER, on, block=True)
      live.poll()
      p.follow_settings()
      p.follow_closer_stop(False, False)
      self.assertEqual((p.closer_stop, p.queue_stop), (on, True))  # the queue guard does not depend on the switch

  def test_nothing_is_built_for_a_car_without_openpilot_longitudinal(self):
    p = LongitudinalPlanner(NS(openpilotLongitudinalControl=False, longitudinalActuatorDelay=0.5), live=long_settings(Params()))
    p.follow_settings()
    self.assertIsNone(p.road_speed_limit)
    self.assertIsNone(p.model_stop)
    self.assertIsNone(p.camera)
    self.assertIsNone(p.early_decel)
    self.assertIsNone(p.garage)
    self.assertIsNone(p.alley)
