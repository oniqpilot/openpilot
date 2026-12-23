from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd import locationd
from openpilot.selfdrive.locationd.locationd import HandleLogResult, LocationEstimator
from openpilot.selfdrive.locationd.models.constants import ObservationKind
from openpilot.selfdrive.locationd.models.pose_kf import PoseKalman, States

GYRO_BIAS = 2.5  # deg/s about the yaw axis, as measured on the car
CAMERA_ROT_STD = np.radians(0.15)
GRAVITY = 9.81


class Drive:
  """Feeds the estimator a constant yaw rate, with the camera reporting camera_yaw (deg/s, defaults to the truth)."""
  def __init__(self, bias_estimate=None, true_bias=GYRO_BIAS):
    self.true_bias = true_bias
    self.t = 10.0
    self.est = LocationEstimator(False)
    if bias_estimate is not None:
      x, P = PoseKalman.initial_x.copy(), PoseKalman.initial_P.copy()
      x[States.GYRO_BIAS] = [0.0, 0.0, np.radians(bias_estimate)]
      P[States.GYRO_BIAS, States.GYRO_BIAS] = np.eye(3) * np.radians(0.1)**2
      self.est.reset(None, x, P)

  def run(self, seconds, speed, steer, yaw, camera_yaw=None, camera_std=CAMERA_ROT_STD, gyro_on=True):
    camera_yaw = yaw if camera_yaw is None else camera_yaw
    for i in range(int(seconds * 100)):
      self.t += 0.01
      ts = int(self.t * 1e9)
      gyro = SimpleNamespace(which=lambda: "gyroUncalibrated", timestamp=ts, source="lsm6ds3trc",
                             gyroUncalibrated=SimpleNamespace(v=[-np.radians(yaw + self.true_bias), 0.0, 0.0]))
      accel = SimpleNamespace(which=lambda: "acceleration", timestamp=ts, source="lsm6ds3trc",
                              acceleration=SimpleNamespace(v=[GRAVITY, -speed * np.radians(yaw), 0.0]))
      if gyro_on:
        assert self.est.handle_log(self.t, "gyroscope", gyro) == HandleLogResult.SUCCESS
      assert self.est.handle_log(self.t, "accelerometer", accel) == HandleLogResult.SUCCESS
      if i % 5 == 0:
        self.est.handle_log(self.t, "carState", SimpleNamespace(vEgo=speed, steeringAngleDeg=steer))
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
    # the check compares with the raw gyro, so a wrong bias estimate cannot shut the camera out
    for error in (-10.0, 10.0):
      drive = Drive(GYRO_BIAS + error).run(5, 3.0, -400.0, 20.0, camera_yaw=0.0)
      assert abs(drive.run(30, 8.0, 0.0, 0.0).bias - GYRO_BIAS) < 0.4 * abs(error)

  def test_missed_turn_does_not_reject_the_gyro(self):
    # Drive asserts that every gyro sample is accepted; the camera is very sure of its zero here
    drive = Drive().run(10, 5.0, 0.0, 0.0).run(1, 1.3, -520.0, 13.0, camera_yaw=0.0)
    drive.run(8, 1.3, -520.0, 13.0, camera_yaw=0.0, camera_std=np.radians(0.02))
    assert abs(drive.yaw - 13.0) < 0.5

  def test_only_the_rotation_of_a_missed_turn_is_dropped(self):
    drive = Drive().run(10, 5.0, 0.0, 0.0)
    with patch.object(drive.est.kf, "predict_and_observe", wraps=drive.est.kf.predict_and_observe) as observe:
      drive.run(1, 1.3, -520.0, 13.0, camera_yaw=0.0)
    kinds = [call.args[1] for call in observe.call_args_list]
    # the first frames look back 0.1 s, before the turn
    assert kinds.count(ObservationKind.CAMERA_ODO_ROTATION) <= 3
    assert kinds.count(ObservationKind.CAMERA_ODO_TRANSLATION) == 20

  def test_old_gyro_samples_do_not_suppress_the_camera(self):
    drive = Drive().run(5, 1.3, -520.0, 13.0)
    with patch.object(drive.est.kf, "predict_and_observe", wraps=drive.est.kf.predict_and_observe) as observe:
      drive.run(2, 1.3, -520.0, 0.0, gyro_on=False)
    kinds = [call.args[1] for call in observe.call_args_list]
    assert kinds.count(ObservationKind.CAMERA_ODO_ROTATION) >= 36
