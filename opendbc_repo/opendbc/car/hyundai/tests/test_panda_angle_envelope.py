"""The host keeps LFA_ALT inside the panda's angle envelope (safety_hyundai_canfd.h), so the panda never
refuses a normal command and hands steering back to the camera."""
import math

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.carcontroller import PANDA_ANGLE_SLIP_FACTOR, PANDA_ANGLE_STEER_RATIO, PANDA_ANGLE_WHEELBASE, \
  apply_steer_angle_limits_physics, clip_to_panda_angle_envelope
from opendbc.car.hyundai.values import CarControllerParams
from opendbc.car.vehicle_model import VehicleModel, calc_slip_factor

# safety_hyundai_canfd.h constants
PANDA_SLIP_FACTOR = -0.0005358728631328634
PANDA_STEER_RATIO = 16.02
PANDA_WHEELBASE = 3.13
PANDA_MAX_LAT = 3.0 + 9.81 * 0.06
STEER_ANGLE_MAX = 175


def panda_limits_can(v_min):
  """hyundai_canfd_angle_cmd_checks: (max change per frame, max angle) in 0.1 deg"""
  v = max(v_min - 1.0, 1.0)
  cf = 1.0 / (1.0 - PANDA_SLIP_FACTOR * v * v) / PANDA_WHEELBASE
  angle = math.degrees(PANDA_MAX_LAT / v ** 2 * PANDA_STEER_RATIO / cf)
  return int(angle / 100 * 10 + 1), min(int(angle * 10 + 1), 1750)


def host_max_angle(speed):
  v = max(speed, 1.0)
  return min(math.degrees(PANDA_MAX_LAT / v ** 2 * PANDA_STEER_RATIO * (1 - PANDA_SLIP_FACTOR * v * v) * PANDA_WHEELBASE),
             STEER_ANGLE_MAX)


def test_constants_are_the_panda_s_and_the_ioniq_9_s():
  assert (PANDA_ANGLE_SLIP_FACTOR, PANDA_ANGLE_STEER_RATIO, PANDA_ANGLE_WHEELBASE) == \
         (PANDA_SLIP_FACTOR, PANDA_STEER_RATIO, PANDA_WHEELBASE)
  CP = interfaces["HYUNDAI_IONIQ_9"].get_non_essential_params("HYUNDAI_IONIQ_9")
  assert CarControllerParams(CP).ANGLE_LIMITS.STEER_ANGLE_MAX == STEER_ANGLE_MAX
  assert CP.steerRatio == pytest.approx(PANDA_STEER_RATIO)
  assert CP.wheelbase == pytest.approx(PANDA_WHEELBASE)
  assert calc_slip_factor(VehicleModel(CP)) == pytest.approx(PANDA_SLIP_FACTOR, rel=1e-6)


@pytest.mark.parametrize("speed", [0.0, 0.5, 1.0, 3.0, 5.0, 8.0, 10.0, 13.7, 15.0, 20.0, 25.0, 30.0, 35.0])
@pytest.mark.parametrize("last", [-170.0, -20.0, 0.0, 3.3, 45.0, 170.0])
@pytest.mark.parametrize("target", [-500.0, -0.04, 0.06, 500.0])
def test_host_commands_stay_inside_the_panda_envelope(speed, last, target):
  max_delta_can, max_angle_can = panda_limits_can(speed)
  # the previous frame came out of the same clamp
  last = max(-host_max_angle(speed), min(host_max_angle(speed), last))
  cmd = clip_to_panda_angle_envelope(target, last, speed, STEER_ANGLE_MAX)
  # hyundaicanfd.py packs LKAS_ANGLE_CMD = -apply_angle with factor -0.1
  cmd_can, last_can = round(cmd * 10), round(last * 10)
  assert abs(cmd_can - last_can) <= max_delta_can
  assert abs(cmd_can) <= max_angle_can


def test_sustained_curve_at_20_ms_saturates_instead_of_being_refused():
  # The physics limiter alone allows ~61 deg at 20 m/s; the panda refuses anything above 34.1 deg there.
  speed, last = 20.0, 0.0
  max_delta_can, max_angle_can = panda_limits_can(speed)
  assert apply_steer_angle_limits_physics(40.0, 39.9, speed, 0.0, True, PANDA_WHEELBASE, PANDA_STEER_RATIO,
                                          STEER_ANGLE_MAX) * 10 > max_angle_can
  for _ in range(2000):
    physics = apply_steer_angle_limits_physics(40.0, last, speed, 0.0, True, PANDA_WHEELBASE, PANDA_STEER_RATIO,
                                               STEER_ANGLE_MAX)
    cmd = clip_to_panda_angle_envelope(physics, last, speed, STEER_ANGLE_MAX)
    assert abs(round(cmd * 10) - round(last * 10)) <= max_delta_can
    assert abs(round(cmd * 10)) <= max_angle_can
    last = cmd
  assert last == pytest.approx(host_max_angle(speed))


def test_engaging_above_the_host_max_angle_slews_down_instead_of_jumping():
  # Lateral was inactive holding 33.0 deg at 20 m/s (inside the panda's limit, above the host's 31.3 deg). The panda's
  # baseline is the measured 33.0 deg, so the first active command must stay within one step of it.
  speed, last = 20.0, 33.0
  max_delta_can, max_angle_can = panda_limits_can(speed)
  assert host_max_angle(speed) < last < max_angle_can / 10
  for _ in range(100):
    cmd = clip_to_panda_angle_envelope(33.0, last, speed, STEER_ANGLE_MAX)
    assert abs(round(cmd * 10) - round(last * 10)) <= max_delta_can
    assert abs(round(cmd * 10)) <= max_angle_can
    assert cmd <= last
    last = cmd
  assert last == pytest.approx(host_max_angle(speed))
