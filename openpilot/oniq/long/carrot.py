"""Carrot's speed-target pieces that read only stock inputs, copied from Carrot a8506841a (and 12.16 b5f3039cd where the
user's values differ). Each function cites its source; bodies are kept as written there, names unchanged where they were
free functions, methods turned into functions with their `self.` settings passed in.
"""
import math
from enum import Enum

import numpy as np

from openpilot.common.constants import CV

NO_LIMIT_KPH = 250.0  # Carrot's "no constraint" speed (carrot_serv.py:2004-2015, curve_speed.py NO_LIMIT_KPH)


# ---- settings: 12.16 params_keys.h defaults (the values the 427 long segments were driven with) --------------------

AUTO_NAVI_SPEED_CTRL_END = 7.        # AutoNaviSpeedCtrlEnd (s): reach the camera speed this long before the camera
AUTO_NAVI_SPEED_DECEL_RATE = 1.2     # AutoNaviSpeedDecelRate 120 * 0.01 (m/s^2)
AUTO_NAVI_SPEED_SAFETY_FACTOR = 1.05  # AutoNaviSpeedSafetyFactor 105 * 0.01
AUTO_NAVI_SPEED_BUMP_SPEED = 35.     # AutoNaviSpeedBumpSpeed (km/h)
AUTO_NAVI_SPEED_BUMP_TIME = 1.       # AutoNaviSpeedBumpTime (s)
AUTO_NAVI_SPEED_BUMP_END_DISTANCE = 2.  # AutoNaviSpeedBumpEndDistance 200 * 0.01 (m)
AUTO_CURVE_SPEED_FACTOR = 1.2        # AutoCurveSpeedFactor 120 * 0.01 (vision curve sensitivity)
AUTO_CURVE_SPEED_LOWER_LIMIT = 30.   # AutoCurveSpeedLowerLimit (km/h)
VEHICLE_NAVI_CURVE_SPEED_FACTOR = 1.0  # VehicleNaviCurveSpeedFactor 100 (Carrot default; 12.16 has no key: 1.0)
VEHICLE_NAVI_CURVE_CTRL_END = 3.     # VehicleNaviCurveCtrlEnd (s), Carrot default
SCHOOL_ZONE_KPH = 30.                # carrot_serv.py:684-685
# CruiseMaxVals0-6 / 100 (m/s^2). 12.16 (params_keys.h:319-325): 1 is 160; Carrot a8506841a has 200. 12.16 is what the
# user drove (12.7 changed it), so 12.16.
CRUISE_MAX_VALS_1216 = (1.6, 1.6, 1.6, 1.3, 1.1, 0.95, 0.8)
# carrot_functions.py:58
A_CRUISE_MAX_BP_CARROT = [0., 10 * CV.KPH_TO_MS, 40 * CV.KPH_TO_MS, 60 * CV.KPH_TO_MS, 80 * CV.KPH_TO_MS, 110 * CV.KPH_TO_MS, 140 * CV.KPH_TO_MS]
MY_ECO_MODE_FACTOR = 0.9   # carrot_functions.py:137
MY_SAFE_MODE_FACTOR = 0.8  # carrot_functions.py:138
MY_HIGH_MODE_FACTOR = 1.2  # carrot_functions.py:200


class DrivingMode(Enum):  # Carrot driving_mode.py:10-17
  Eco = 1
  Safe = 2
  Normal = 3
  High = 4

  def __str__(self):
    return self.name


def get_driving_mode_accel_factor(driving_mode: DrivingMode, eco_factor: float = MY_ECO_MODE_FACTOR,
                                  safe_factor: float = MY_SAFE_MODE_FACTOR) -> float:
  """carrot_functions.py:36-43 get_driving_mode_factors, the accel factor only (the following-time factor needs the MPC,
  which stock v1.0 does not open to us)."""
  if driving_mode == DrivingMode.Eco:
    return eco_factor
  if driving_mode == DrivingMode.Safe:
    return safe_factor
  return 1.0


def get_carrot_accel(v_ego: float, driving_mode: DrivingMode, cruise_max_vals=CRUISE_MAX_VALS_1216) -> float:
  """carrot_functions.py:245-251 CarrotPlanner.get_carrot_accel: the accel ceiling at this speed. The vehicle-navi
  fork-ahead limit (0.8 near an exit) is not ported: it needs VehicleNaviJunctionAssist, off in 12.16."""
  factor = MY_HIGH_MODE_FACTOR if driving_mode == DrivingMode.High else get_driving_mode_accel_factor(driving_mode)
  return float(np.interp(v_ego, A_CRUISE_MAX_BP_CARROT, cruise_max_vals) * factor)


def calculate_current_speed(left_dist, safe_speed_kph, safe_time, safe_decel_rate):
  """carrot_serv.py:472-487 CarrotServ.calculate_current_speed: the highest speed now from which braking at
  safe_decel_rate still reaches safe_speed_kph safe_time before the spot. km/h."""
  safe_speed = safe_speed_kph / 3.6
  safe_dist = safe_speed * safe_time
  decel_dist = left_dist - safe_dist

  if decel_dist <= 0:
    return safe_speed_kph

  # v_i^2 = v_f^2 + 2ad
  temp = safe_speed**2 + 2 * safe_decel_rate * decel_dist  # 공식에서 감속 적용

  if temp < 0:
    speed_mps = safe_speed
  else:
    speed_mps = math.sqrt(temp)
  return max(safe_speed_kph, min(250, speed_mps * 3.6))


def speed_bump_control_active(distance):
  """carrot_serv.py:546-547 _speed_bump_control_active."""
  return distance > AUTO_NAVI_SPEED_BUMP_END_DISTANCE

