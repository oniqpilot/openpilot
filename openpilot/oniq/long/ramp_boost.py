"""Fade our acceleration boost on steep uphill ramps (param OniqRampBoostGate, default off).

The planner keeps the model's request and scales only what AccelBoost added on top of it:
out = model + (boosted - model) * k. k goes 1 -> 0 as the grade goes 4 % -> 8 % below 30 km/h and is back to 1 by
36 km/h. The result is never below the model's own request and never above the boosted one.
"""
import math

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL

PARAM = "OniqRampBoostGate"
GRADE_BP = [0.04, 0.08]  # rise over run: full boost up to the first, none from the second
SPEED_BP = [30. * CV.KPH_TO_MS, 36. * CV.KPH_TO_MS]  # the fade applies fully below the first and not at all above the second
SMOOTHING = 0.5  # s, time constant on k


def target_scale(pitch: float | None, v_ego: float) -> float:
  """Share of the boost to keep for this pitch (rad, nose up positive). No usable pitch keeps all of it."""
  if pitch is None or not math.isfinite(pitch) or not math.isfinite(v_ego):
    return 1.0
  fade = np.interp(math.tan(pitch), GRADE_BP, [0.0, 1.0]) * np.interp(v_ego, SPEED_BP, [1.0, 0.0])
  return float(1.0 - fade)


class RampBoostGate:
  def __init__(self, dt=DT_MDL):
    self.scale = FirstOrderFilter(1.0, SMOOTHING, dt, initialized=False)

  @classmethod
  def create(cls, CP, params=None) -> 'RampBoostGate | None':
    if not CP.openpilotLongitudinalControl:
      return None
    return cls() if (params or Params()).get_bool(PARAM) else None  # a missing or corrupt value reads off

  def apply(self, sm, a_model: float, a_boosted: float, reset_state: bool) -> float:
    if reset_state:
      self.scale.initialized = False  # the next value is this frame's target, so engaging on a ramp starts faded
    orientation = sm['carControl'].orientationNED
    pitch = orientation[1] if len(orientation) == 3 else None
    k = self.scale.update(target_scale(pitch, sm['carState'].vEgo))
    if k >= 1.0:
      return a_boosted
    return a_model + (a_boosted - a_model) * k
