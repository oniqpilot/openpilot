from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from opendbc.car.structs import car
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd import locationd
from openpilot.selfdrive.locationd.locationd import HandleLogResult, LocationEstimator
from openpilot.selfdrive.locationd.models.constants import ObservationKind
from openpilot.selfdrive.locationd.models.pose_kf import PoseKalman, States

GYRO_BIAS = 2.5  # deg/s about the yaw axis, as measured on the car
CAMERA_ROT_STD = np.radians(0.15)
GRAVITY = 9.81
CP = SimpleNamespace(steerRatio=16.02, wheelbase=3.13)  # Ioniq 9, whose learned steer ratio is 17.3
GearShifter = car.CarState.GearShifter


class Drive:
  """Feeds the estimator a constant yaw rate, with the camera reporting camera_yaw (deg/s, defaults to the truth)."""
  def __init__(self, bias_estimate=None, true_bias=GYRO_BIAS):
    self.true_bias = true_bias
    self.gyro_rejected = 0
    self.t = 10.0
    self.est = LocationEstimator(False, CP)
    if bias_estimate is not None:
      x, P = PoseKalman.initial_x.copy(), PoseKalman.initial_P.copy()
      x[States.GYRO_BIAS] = [0.0, 0.0, np.radians(bias_estimate)]
      P[States.GYRO_BIAS, States.GYRO_BIAS] = np.eye(3) * np.radians(0.1)**2
      self.est.reset(None, x, P)

  def run(self, seconds, speed, steer, yaw, camera_yaw=None, camera_std=CAMERA_ROT_STD, gyro_error=0.0, gear=GearShifter.drive):
    camera_yaw = yaw if camera_yaw is None else camera_yaw
    for i in range(int(seconds * 100)):
      self.t += 0.01
      ts = int(self.t * 1e9)
      gyro = SimpleNamespace(which=lambda: "gyroUncalibrated", timestamp=ts, source="lsm6ds3trc",
                             gyroUncalibrated=SimpleNamespace(v=[-np.radians(yaw + self.true_bias + gyro_error), 0.0, 0.0]))
      accel = SimpleNamespace(which=lambda: "acceleration", timestamp=ts, source="lsm6ds3trc",
                              acceleration=SimpleNamespace(v=[GRAVITY, -speed * np.radians(yaw), 0.0]))
      self.gyro_rejected += self.est.handle_log(self.t, "gyroscope", gyro) != HandleLogResult.SUCCESS
      assert self.est.handle_log(self.t, "accelerometer", accel) == HandleLogResult.SUCCESS
      if i % 5 == 0:
        self.est.handle_log(self.t, "carState", SimpleNamespace(vEgo=speed, steeringAngleDeg=steer, gearShifter=gear))
        odometry = SimpleNamespace(timestampEof=ts, trans=[speed, 0.0, 0.0], transStd=[0.05] * 3,
                                   rot=[0.0, 0.0, np.radians(camera_yaw)], rotStd=[camera_std] * 3)
        assert self.est.handle_log(self.t, "cameraOdometry", odometry) == HandleLogResult.SUCCESS
    return self

  @property
  def bias(self):
    return np.degrees(self.est.kf.x[States.GYRO_BIAS][2])

  @property
  def yaw(self):
    return np.degrees(self.est.kf.x[States.ANGULAR_VELOCITY][2])


class TestLocationdTightTurn(OpenpilotTestCase):
  def test_camera_missing_a_garage_turn_keeps_the_bias(self):
    # full lock at walking speed: the gyro reads the turn, the camera a standing car
    for direction in (1, -1):
      drive = Drive().run(10, 5.0, 0.0, 0.0)
      assert abs(drive.bias - GYRO_BIAS) < 0.3
      drive.run(8, 1.3, -520.0 * direction, 13.0 * direction, camera_yaw=0.0)
      assert abs(drive.bias - GYRO_BIAS) < 0.3
      drive.run(2, 4.5, 0.0, 0.0)
      assert abs(drive.yaw) < 0.3

  def test_bias_is_learned_from_a_camera_that_sees_the_turn(self):
    assert abs(Drive().run(10, 4.0, -300.0, 20.0).bias - GYRO_BIAS) < 0.4

  def test_camera_is_always_used_outside_tight_slow_turns(self):
    # a wrong bias the filter is sure of: the camera corrects it exactly as without the check, however large the error.
    # The real bias is over the check's threshold here, so only the turn and speed conditions keep the camera in.
    true_bias = 8.0
    for speed, steer in ((0.0, 520.0), (5.0, 0.0), (5.0, 80.0), (15.0, 100.0)):
      for error in (-10.0, 10.0):
        with self.subTest(speed=speed, steer=steer, error=error):
          drive = Drive(true_bias + error, true_bias).run(30, speed, steer, 0.0)
          with patch.object(locationd, "TIGHT_TURN_STEER_ANGLE", float("inf")):
            unchecked = Drive(true_bias + error, true_bias).run(30, speed, steer, 0.0)
          assert drive.bias == unchecked.bias
          assert abs(drive.bias - true_bias) < 0.4 * abs(error)

  def test_wrong_bias_recovers_after_a_tight_turn(self):
    for error in (-10.0, 10.0):
      drive = Drive(GYRO_BIAS + error).run(5, 3.0, -400.0, 23.0, camera_yaw=0.0)
      assert abs(drive.run(30, 8.0, 0.0, 0.0).bias - GYRO_BIAS) < 0.4 * abs(error)

  def test_large_real_bias_is_learned_within_a_tight_turn(self):
    drive = Drive(true_bias=8.0).run(30, 3.0, -400.0, 23.0)
    assert abs(drive.bias - 8.0) < 0.5
    drive.gyro_rejected = 0
    drive.run(10, 5.0, 0.0, 0.0, camera_std=np.radians(0.02))
    assert drive.gyro_rejected == 0

  def test_faulty_gyro_does_not_shut_out_a_good_camera(self):
    drive = Drive().run(10, 5.0, 0.0, 0.0).run(5, 1.3, -520.0, 13.0)
    drive.gyro_rejected = 0
    drive.run(1, 1.3, -520.0, 13.0, camera_std=np.radians(0.02)).gyro_rejected = 0
    drive.run(1, 1.3, -520.0, 13.0, camera_std=np.radians(0.02), gyro_error=30.0)
    assert drive.gyro_rejected == 100
    assert abs(drive.yaw - 13.0) < 0.5

  def test_missed_turn_does_not_reject_the_gyro(self):
    drive = Drive().run(10, 5.0, 0.0, 0.0).run(1, 1.3, -520.0, 13.0, camera_yaw=0.0)
    drive.gyro_rejected = 0
    drive.run(8, 1.3, -520.0, 13.0, camera_yaw=0.0, camera_std=np.radians(0.02))
    assert drive.gyro_rejected == 0
    assert abs(drive.yaw - 13.0) < 0.5
    # a gyro that disagrees with the wheel too is still rejected
    drive.run(1, 1.3, -520.0, 13.0, camera_yaw=0.0, camera_std=np.radians(0.02), gyro_error=30.0)
    assert drive.gyro_rejected == 100

  def test_missed_turn_in_reverse(self):
    drive = Drive().run(10, 5.0, 0.0, 0.0).run(8, 1.3, -520.0, -13.0, camera_yaw=0.0, gear=GearShifter.reverse)
    assert abs(drive.bias - GYRO_BIAS) < 0.3
    assert self.rotations_used(camera_yaw=-13.0, gear=GearShifter.reverse) == 20

  def test_only_the_rotation_of_a_missed_turn_is_dropped(self):
    assert self.rotations_used(camera_yaw=0.0) == 0
    assert self.rotations_used(camera_yaw=13.0) == 20
    assert self.rotations_used(camera_yaw=25.0) == 20  # more than the wheel says is not a missed turn

  def test_wheel_model_error_does_not_drop_a_good_camera(self):
    # the fastest full-lock turn: the wheel says 55.9 deg/s, the car turns 49.4
    drive = Drive().run(10, 5.0, 0.0, 0.0).run(5, 4.8, -520.0, 49.35)
    drive.gyro_rejected = 0
    with patch.object(drive.est.kf, "predict_and_observe", wraps=drive.est.kf.predict_and_observe) as observe:
      drive.run(2, 4.8, -520.0, 49.35, camera_std=np.radians(0.02))
    assert [call.args[1] for call in observe.call_args_list].count(ObservationKind.CAMERA_ODO_ROTATION) == 40
    assert drive.gyro_rejected == 0

  def test_wheel_model_error_does_not_reject_the_gyro(self):
    # neither the sure but wrong camera nor the error of the wheel's yaw rate may count against a healthy gyro
    drive = Drive().run(10, 5.0, 0.0, 0.0).run(5, 4.8, -520.0, 49.35)
    drive.gyro_rejected = 0
    drive.run(2, 4.8, -520.0, 49.35, camera_yaw=20.0, camera_std=np.radians(0.02))
    assert drive.gyro_rejected == 0

  def test_camera_from_before_the_turn_is_used(self):
    # the observation is 0.1 s older than the frame, the wheel must be too
    drive = Drive().run(10, 5.0, 0.0, 0.0)
    with patch.object(drive.est.kf, "predict_and_observe", wraps=drive.est.kf.predict_and_observe) as observe:
      drive.run(0.05, 1.3, -520.0, 13.0, camera_yaw=0.0)
    assert [call.args[1] for call in observe.call_args_list].count(ObservationKind.CAMERA_ODO_ROTATION) == 1

  def rotations_used(self, camera_yaw, gear=GearShifter.drive):
    drive = Drive().run(10, 5.0, 0.0, 0.0)
    drive.run(1, 1.3, -520.0, -13.0 if gear == GearShifter.reverse else 13.0, gear=gear)  # past the turn-in
    with patch.object(drive.est.kf, "predict_and_observe", wraps=drive.est.kf.predict_and_observe) as observe:
      drive.run(1, 1.3, -520.0, -13.0 if gear == GearShifter.reverse else 13.0, camera_yaw=camera_yaw, gear=gear)
    kinds = [call.args[1] for call in observe.call_args_list]
    assert kinds.count(ObservationKind.CAMERA_ODO_TRANSLATION) == 20
    return kinds.count(ObservationKind.CAMERA_ODO_ROTATION)
