import time
from itertools import pairwise
from types import SimpleNamespace as NS
import unittest

from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long.speed_camera import SpeedCameraSlowdown, desired_accel


def message(distance=400):
  return NS(enabled=True, version=1, error="", ts=1, controlStamp=1, sectionKph=0,
            controlCamera=NS(valid=True, kph=50, distance=distance, kind=1))


class TestSpeedCamera(unittest.TestCase):
  def test_approach_and_release(self):
    for distance, speed in ((400, 80), (25, 100)):
      controller = SpeedCameraSlowdown(None)
      nav = message(distance)
      v, a = speed / 3.6, 0.0
      while nav.controlCamera.distance > 0:
        goal = desired_accel(nav, 1, v)
        next_a = controller.step(goal, a, 0.05)
        self.assertLessEqual(abs(next_a - a), 0.050001)
        self.assertGreaterEqual(next_a, -1.2)
        a = next_a
        v += a * 0.05
        nav.controlCamera.distance -= v * 0.05
        if distance == 400 and nav.controlCamera.distance < 50:
          self.assertLessEqual(v * 3.6, 50)
      if distance == 25:
        self.assertGreater(v * 3.6, 95)
      self.assertAlmostEqual(controller.step(None, a, 0.05), a + 0.05)
      self.assertIsNone(controller.step(None, -2, 0.05))

  def test_far_camera_does_not_hold_the_speed(self):
    """2026-12-24 23:36: set 70, sign 50 + 15, held at 49 from 739 m before a camera nobody could see yet."""
    for distance in (2000, 850, 401):
      self.assertGreater(desired_accel(message(distance), 1, 49 / 3.6), 0.5)
      self.assertGreaterEqual(desired_accel(message(distance), 1, 64 / 3.6), 0.0)
    self.assertLess(desired_accel(message(200), 1, 64 / 3.6), -0.4)

  def approach(self, speed, cruise, distance, kph=50):
    """(distance left, speed, accel) with a car that follows at once and a cruise that asks for up to 1.5 m/s2."""
    controller, nav, v, a, rows = SpeedCameraSlowdown(None), message(distance), speed / 3.6, 0.0, []
    nav.controlCamera.kph = kph
    while nav.controlCamera.distance > 0:
      self.assertLess(len(rows), 10_000, "never reaches the camera")
      cap = controller.step(desired_accel(nav, 1, v), a, 0.05)
      a = min(a + 0.05, 1.5, cruise / 3.6 - v, cap)
      v += a * 0.05
      nav.controlCamera.distance -= v * 0.05
      rows.append((nav.controlCamera.distance, v * 3.6, a))
    return rows

  def test_slows_once_gently_and_in_time(self):
    for speed, cruise, distance, kph in ((39, 65, 870, 50), (65, 65, 2000, 50), (80, 80, 2000, 50), (110, 110, 2000, 60),
                                         (65, 65, 390, 50), (40, 60, 240, 30)):
      with self.subTest(speed=speed, distance=distance, kph=kph):
        rows = self.approach(speed, cruise, distance, kph)
        self.assertLessEqual(max(v for d, v, _ in rows if d < 80), kph)
        self.assertGreater(min(a for _, _, a in rows), -0.55)
        braking = [(d, a) for d, _, a in rows if a < 0]
        self.assertLess(max(abs(a - b) for (_, a), (_, b) in pairwise(braking)), 0.026)  # 0.5 m/s3
        self.assertLess(braking[0][0], (max(v for _, v, _ in rows) / 3.6) ** 2 + 100)  # at COMFORT_DECEL the room is less than v^2 + 85

  def test_near_camera_does_not_speed_up_only_to_brake(self):
    for speed, cruise, distance, kph in ((25, 45, 240, 30), (0, 65, 390, 50), (45, 65, 390, 50), (56, 65, 390, 50), (40, 60, 240, 30)):
      with self.subTest(speed=speed, distance=distance, kph=kph):
        rows = self.approach(speed, cruise, distance, kph)
        self.assertLessEqual(max(v for _, v, _ in rows), max(speed, kph) + 0.1)
        if speed < kph:
          self.assertGreater(min(a for _, _, a in rows), -0.05)

  def test_a_camera_ahead_does_not_hold_back_the_start(self):
    controller = SpeedCameraSlowdown(None)
    goal = desired_accel(message(1500), 1, 5)
    self.assertGreater(controller.step(goal, 0.3, 0.05), 1.5)

  def test_stale_and_invalid(self):
    for key, value in (("controlStamp", 0), ("error", "bad"), ("version", 2), ("enabled", False)):
      nav = message()
      setattr(nav, key, value)
      self.assertIsNone(desired_accel(nav, 1, 20))
    self.assertIsNone(desired_accel(message(), 400_000_000, 20))
    self.assertIsNone(desired_accel(message(0), 1, 20))

  def test_section_and_stronger_braking(self):
    nav = message(0)
    nav.sectionKph = 60
    self.assertEqual(desired_accel(nav, 1, 20), -1.2)
    self.assertGreater(desired_accel(nav, 1, 15), 0)
    nav.sectionKph = 0
    self.assertIsNone(desired_accel(nav, 1, 20))
    self.assertIsNone(SpeedCameraSlowdown.create(NS(openpilotLongitudinalControl=False)))


class TestPlanner(OpenpilotTestCase):
  def test_setting_and_candidate(self):
    from openpilot.common.params import Params
    from openpilot.oniq.long.tests.test_model_stop import LongitudinalPlanner, model_msg, radar, sm_of
    from openpilot.system.manager.process_config import oniq_navi

    cp = NS(openpilotLongitudinalControl=True, carFingerprint="HYUNDAI_IONIQ_9", longitudinalActuatorDelay=0.5)
    params = Params()
    key = "SpeedCameraSlowdown"
    self.assertTrue(params.get_default_value(key))
    params.put_bool(key, False, block=True)
    self.assertIsNone(SpeedCameraSlowdown.create(cp))
    self.assertFalse(oniq_navi(True, params, cp))
    params.put_bool(key, True, block=True)
    self.assertTrue(oniq_navi(True, params, cp))
    planner = LongitudinalPlanner(cp, init_v=20)
    self.assertIsNotNone(planner.camera)
    nav = message(150)

    class Feed(dict):
      alive = valid = {"oniqNavi": True}

      def update(self, timeout):
        nav.controlStamp = nav.ts = time.monotonic_ns()

    planner.camera.navi = Feed(oniqNavi=nav)
    sm = sm_of(model_msg(1000, 20, 1.), radar(), 20)
    sm["carState"].vCruise = 100.
    sm["carState"].gasPressed = False
    sm["carState"].brakePressed = False
    sm["carControl"] = NS(longActive=True, orientationNED=[])
    sm.logMonoTime["radarState"] = 0
    planner.update(sm)
    self.assertAlmostEqual(planner.output_a_target, -0.05)
    sm["modelV2"] = model_msg(1000, 20, -2.)
    planner.update(sm)
    self.assertLessEqual(planner.output_a_target, -2.)
    sm["carState"].gasPressed = True
    planner.update(sm)
    self.assertIsNone(planner.camera.cap)
    sm["carState"].gasPressed = False
    sm["carControl"].longActive = False
    planner.update(sm)
    self.assertIsNone(planner.camera.cap)
