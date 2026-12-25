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
from openpilot.oniq.long import speed_camera
from openpilot.oniq.long.live import long_settings
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM
from openpilot.oniq.long.tests.test_early_decel import lead
from openpilot.oniq.long.tests.test_early_decel import sm_of as lead_sm
from openpilot.oniq.long.tests.test_model_stop import model_msg, radar
from openpilot.oniq.long.tests.test_model_stop import sm_of as model_sm
from openpilot.oniq.long.tests.test_speed_camera import message
from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS, LongitudinalPlanner

CP = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5, carFingerprint="HYUNDAI_IONIQ_9")
DEFAULTS = {FOLLOW_PARAM: False, OFFSET_PARAM: 0, speed_camera.PARAM: False, garage_speed.PARAM: False,
            alley_speed.PARAM: False}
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


class TestOneSnapshot(OpenpilotTestCase):
  def test_values_replaced_inside_a_frame_wait_for_the_next(self):
    car = Car(14.)
    now = car.p.settings

    def replace(*args):
      car.set(**{OFFSET_PARAM: 15, speed_camera.PARAM: True})
      return 70.
    car.p.road_speed_limit.cap = replace
    car.cruise(DT_MDL)
    self.assertIs(car.p.settings, now)
    self.assertEqual((car.p.road_speed_limit.offset_kph, car.p.camera.enabled), (0, False))
    car.cruise(DT_MDL)
    self.assertEqual((car.p.road_speed_limit.offset_kph, car.p.camera.enabled), (15, True))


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
    live.poll()
    sm = lead_sm(lead(status=False))
    sm['carState'].gasPressed = sm['carState'].brakePressed = False
    p.update(sm)
    self.assertFalse(p.road_speed_limit.enabled)
    self.assertEqual(p.road_speed_limit.offset_kph, 15)
    for param, feature in ((speed_camera.PARAM, p.camera), (garage_speed.PARAM, p.garage), (alley_speed.PARAM, p.alley)):
      for on in (False, True):
        params.put_bool(param, on, block=True)
        live.poll()
        p.follow_settings()
        self.assertIs(feature.enabled, on)

  def test_nothing_is_built_for_a_car_without_openpilot_longitudinal(self):
    p = LongitudinalPlanner(NS(openpilotLongitudinalControl=False, longitudinalActuatorDelay=0.5), live=long_settings(Params()))
    p.follow_settings()
    self.assertIsNone(p.road_speed_limit)
    self.assertIsNone(p.model_stop)
    self.assertIsNone(p.camera)
    self.assertIsNone(p.early_decel)
    self.assertIsNone(p.garage)
    self.assertIsNone(p.alley)
