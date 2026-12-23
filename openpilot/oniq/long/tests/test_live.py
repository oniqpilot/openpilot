"""Longitudinal settings changed while driving (oniq/long/live.py): no step in the plan, nothing dropped in the middle
of what it is doing, no file touched by the planner, and the same plan as before when nothing changes."""
import builtins
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import model_stop
from openpilot.oniq.long.live import long_settings
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM
from openpilot.oniq.long.tests.test_early_decel import lead
from openpilot.oniq.long.tests.test_early_decel import sm_of as lead_sm
from openpilot.oniq.long.tests.test_model_stop import model_msg, radar, stock_e2e
from openpilot.oniq.long.tests.test_model_stop import sm_of as model_sm
from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS, LongitudinalPlanner

CP = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5, carFingerprint="HYUNDAI_IONIQ_9")
DEFAULTS = {FOLLOW_PARAM: False, OFFSET_PARAM: 0, model_stop.PARAM: False}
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
      car.set(**{model_stop.PARAM: False})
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
    car.set(**{model_stop.PARAM: False})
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


def scenario(p):
  """Cruise, a radar lead far ahead, then a model stop with no lead; the same inputs whatever the planner answers."""
  out = []
  for i in range(700):
    v = max(0.4, 14. - 0.02 * i)
    if i < 450:
      sm = lead_sm(lead(max(8., 140. - 0.3 * i), 0., v, status=i > 60), v)
      sm['carState'].vCruise = 90.
    else:
      sm = model_sm(model_msg(max(1., 40. - 0.2 * (i - 450)), v, -0.6), radar(), v)
    sm['selfdriveState'].personality = log.LongitudinalPersonality.standard
    p.update(sm)
    out.append((float(p.published_a_target), bool(p.output_should_stop), str(p.mpc.source), *p.a_desired_trajectory.tolist()))
  return out


class TestReader(OpenpilotTestCase):
  def planner(self, live):
    p = LongitudinalPlanner(CP, init_v=14., live=live)
    if p.road_speed_limit is not None:
      p.road_speed_limit.sign = Sign(50)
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

  def test_update_touches_no_file(self):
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
    p.update(lead_sm(lead(status=False)))
    self.assertFalse(p.road_speed_limit.enabled)
    self.assertEqual(p.road_speed_limit.offset_kph, 15)
    self.assertTrue(p.model_stop.enabled)

  def test_nothing_is_built_for_a_car_without_openpilot_longitudinal(self):
    p = LongitudinalPlanner(NS(openpilotLongitudinalControl=False, longitudinalActuatorDelay=0.5), live=long_settings(Params()))
    p.follow_settings()
    self.assertIsNone(p.road_speed_limit)
    self.assertIsNone(p.model_stop)
