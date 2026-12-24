"""Speed camera, car park and alley limits in the real planner at the same time, and closing up after them: one even plan, never above the plan without them."""
import math
import time
from types import SimpleNamespace as NS

import numpy as np

from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.alley import speed as alley_speed
from openpilot.oniq.alley.tests.test_alley import ALLEY, ROAD, shape
from openpilot.oniq.closeup.control import CloseUp, Motion, View
from openpilot.oniq.closeup.test_planner import CP as CLOSE_UP_CP
from openpilot.oniq.closeup.test_planner import DT, frame
from openpilot.oniq.garage import speed as garage_speed
from openpilot.oniq.garage.tests.test_garage import Feed
from openpilot.oniq.long import speed_camera
from openpilot.oniq.long.tests.test_live import DEFAULTS, Car, cruise_step, lead, lead_sm
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner

LIMITS = (speed_camera.PARAM, garage_speed.PARAM, alley_speed.PARAM)
LARGEST = max(speed_camera.JERK, garage_speed.JERK, garage_speed.CRAWL_JERK) * DT_MDL  # the limits' own steps


class Navi(dict):
  """The camera ahead, as the navigation reports it."""
  def __init__(self):
    super().__init__()
    self.valid = self.alive = {"oniqNavi": True}
    self.kph, self.distance = 0, 0.

  def update(self, timeout):
    now = time.monotonic_ns()
    self["oniqNavi"] = NS(enabled=True, version=1, error="", ts=now, controlStamp=now, sectionKph=0,
                          controlCamera=NS(valid=self.distance > 0, kph=self.kph, distance=self.distance, kind=1))


class LimitedCar(Car):
  def __init__(self, kph, on=LIMITS):
    super().__init__(kph/3.6, **dict.fromkeys(on, True))
    self.p.garage.sm, self.p.camera.navi = Feed(inside=False), Navi()
    self.how, self.pitch, self.acting = ROAD, 0., set()

  def drive(self, set_kph, model):
    sm = lead_sm(lead(status=False), self.v, self.a)
    sm['carState'].vCruise = set_kph
    sm['modelV2'].action.desiredAcceleration = model
    sm['modelV2'].roadEdges, sm['modelV2'].laneLineProbs = shape(**self.how).roadEdges, shape(**self.how).laneLineProbs
    sm['carState'].gasPressed = sm['carState'].brakePressed = False
    sm['carControl'] = NS(enabled=True, longActive=True, orientationNED=[0., math.radians(self.pitch), 0.])
    sm['radarState'].mdMonoTime = 0
    sm.logMonoTime.update(modelV2=0, radarState=0, carState=0)
    sm.all_checks = lambda *a, **k: True
    self.step(sm)
    self.p.camera.navi.distance = max(0., self.p.camera.navi.distance - self.v*DT_MDL)
    self.acting |= {n for n in ("camera", "garage", "alley") if (c := getattr(self.p, n).cap) is not None and abs(c - self.out[-1]) < 1e-6}


class TestLimitsTogether(OpenpilotTestCase):
  def scenes(self, seed):
    """Every second or so one of the places begins or ends: (seconds, what changes)."""
    rng = np.random.default_rng(seed)
    for _ in range(14):
      yield rng.uniform(.3, 6.), rng.choice(["garage", "alley", "camera", "ramp"]), rng

  def change(self, car, what, rng):
    if what == "garage":
      car.p.garage.sm["oniqGarage"].inside = not car.p.garage.sm["oniqGarage"].inside
    elif what == "alley":
      car.how = ROAD if car.how is ALLEY else ALLEY
    elif what == "camera":
      car.p.camera.navi.kph, car.p.camera.navi.distance = 30, rng.uniform(60., 500.)
    else:
      car.pitch = -8. if car.pitch == 0. else 0.

  def test_no_step_larger_than_the_limits_own_and_never_above_the_plan(self):
    seen = set()
    for seed in range(40):
      with self.subTest(seed=seed):
        kph = np.random.default_rng(seed).uniform(12., 45.)
        car, plain = LimitedCar(kph), LimitedCar(kph, on=())
        for seconds, what, rng in self.scenes(seed):
          self.change(car, what, rng)
          for _ in range(round(seconds/DT_MDL)):
            # the same frame from the same state, without the limits
            plain.v, plain.a, plain.x, before = car.v, car.a, car.x, float(car.p.output_a_target)
            plain.p.v_desired_filter.x, plain.p.a_cruise, plain.p.output_a_target = car.p.v_desired_filter.x, car.p.a_cruise, before
            up = max(LARGEST, cruise_step(car.v))
            car.drive(50., .8)
            plain.drive(50., .8)
            self.assertLessEqual(car.out[-1], plain.out[-1] + 1e-6)
            self.assertLessEqual(car.out[-1] - before, up + 1e-5)
            self.assertLessEqual(before - car.out[-1], max(LARGEST, before - plain.out[-1]) + 1e-5)  # more only where the plan itself does
        self.assertGreaterEqual(min(car.out), -speed_camera.MAX_DECEL - 1e-6)
        seen |= car.acting
    self.assertEqual(seen, {"camera", "garage", "alley"})

  def test_closing_up_does_not_notice_the_limits(self):
    """In an alley inside a car park: the last metre per second to rest and the creep after it are the same frame by frame."""
    clock, planners = [0], []
    for on in ((), LIMITS):
      p = LongitudinalPlanner(CLOSE_UP_CP, init_v=1.0, live=NS(values={**DEFAULTS, **dict.fromkeys(on, True)}))
      p.garage.sm, p.camera.navi = Feed(), Navi()
      for _ in range(200):
        p.alley.alley.update(5., 0., shape(**ALLEY), DT_MDL)
      p.close_up = CloseUp(lambda: View(1 + clock[0]*DT - .3, clock[0]//8, True), lambda: Motion(0., 1 + clock[0]*DT), clock=lambda: 1 + clock[0]*DT)
      planners.append(p)
    gap, crept = 8., 0
    for k in range(160):
      clock[0], v = k, 1. if k < 40 else 0.
      gap -= v*DT
      sm = frame(k, v, gap)
      sm['modelV2'].roadEdges, sm['modelV2'].laneLineProbs = shape(**ALLEY).roadEdges, shape(**ALLEY).laneLineProbs
      sm['carControl'] = NS(**{**vars(sm['carControl']), 'enabled': True, 'longActive': True, 'orientationNED': [0., 0., 0.]})
      for p in planners:
        p.update(sm)
      plain, limited = planners
      self.assertEqual((plain.published_a_target, plain.published_should_stop), (limited.published_a_target, limited.published_should_stop))
      crept += limited.close_up_plan is not None
    self.assertTrue(limited.alley.alley.inside)
    self.assertGreater(crept, 10)
