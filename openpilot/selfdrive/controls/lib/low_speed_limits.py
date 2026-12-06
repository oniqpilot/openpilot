import math

import numpy as np

from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY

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
