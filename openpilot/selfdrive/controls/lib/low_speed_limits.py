import math

import numpy as np

from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY, CV

# Downhill: the Hyundai long PID tracks only the speed error, so gravity adds to the command until the car has
# run ahead of the plan. Route 9 ramp (2026-12-07 02:50:46, -7.5 deg): aTarget 1.9, aEgo up to 3.0 m/s^2.
# Gravity is taken off the acceleration ceiling, phased in between -2 and -4 deg (pitch: nose down is negative).
DOWNHILL_PITCH_BP = [math.radians(-4.0), math.radians(-2.0)]
DOWNHILL_GRAVITY_SHARE = [1.0, 0.0]
# Keeps a pull-away from a standstill possible on a steep ramp, where gravity exceeds the whole ceiling.
DOWNHILL_MIN_ACCEL = 0.3


def limit_accel_downhill(accel_max: float, pitch: float) -> float:
  if not math.isfinite(pitch):
    return accel_max
  share = float(np.interp(pitch, DOWNHILL_PITCH_BP, DOWNHILL_GRAVITY_SHARE))
  if share <= 0.0:
    return accel_max
  limited = accel_max - ACCELERATION_DUE_TO_GRAVITY * math.sin(-pitch) * share
  return max(limited, min(accel_max, DOWNHILL_MIN_ACCEL))


# Low speed with nothing lower than the set speed (apartment complex, route 9 02:50: no road limit, set 60) the
# planner climbed toward 60 while the model planned 22-33 km/h. Below 40 km/h the cruise target is capped at the
# model's top planned speed (modelV2.action.desiredVelocity) x1.2, never below 30 km/h and never above the set
# speed. On route 9 the spec's x1.1 / 20 km/h slowed 5 of 11 public-road green-light launches; x1.2 / 30 slowed one.
LOW_SPEED_MODEL_MAX_KPH = 40.
LOW_SPEED_MODEL_GAIN = 1.2
LOW_SPEED_MODEL_MIN_KPH = 30.


def limit_cruise_to_model_speed(v_cruise: float, v_ego: float, model_v: float) -> float:
  # Speeds in m/s, true (not cluster) speed.
  if v_ego * CV.MS_TO_KPH >= LOW_SPEED_MODEL_MAX_KPH or not math.isfinite(model_v):
    return v_cruise
  return min(v_cruise, max(model_v * LOW_SPEED_MODEL_GAIN, LOW_SPEED_MODEL_MIN_KPH * CV.KPH_TO_MS))
