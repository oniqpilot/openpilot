"""Between log messages and the estimator: build a Frame from capnp readers, fill a LaneCenterShadow message.

The daemon (live SubMaster) and the replay tool (logged events, stock or fork schema) both go through build_frame, so
the estimator sees the same fields either way. Field names used here are the same in the fork and stock schemas.
"""
import math

import numpy as np

from openpilot.oniq.lanecenter.estimator import Frame, Output
from openpilot.oniq.lanecenter.oem import OemLanes

SERVICE = "laneCenterShadow"
OFF = 0  # LaneChangeState.off


def enum_int(v) -> int:
  """A capnp enum as its number (pycapnp gives an enum object, a cached log a plain int)."""
  return int(getattr(v, "raw", v))


def _arr(xyzt, attr: str) -> np.ndarray:
  return np.asarray(list(getattr(xyzt, attr)), dtype=float)


def build_frame(model, t_model: float, cs=None, t_cs: float | None = None, cc=None, t_cc: float | None = None,
                cal=None, t_cal: float | None = None, oem: OemLanes | None = None, model_valid: bool = True) -> Frame:
  """model: modelV2; cs: carState; cc: carControl; cal: extrinsicsCalibration (its fork-log twin has the same fields).
  A missing input leaves the Frame's defaults, which the gate rejects (absent is not zero). Callers pass an input whose
  producer marked it invalid as missing, and model_valid=False for an invalid modelV2."""
  lines = list(model.laneLines)
  probs = list(model.laneLineProbs)
  stds = list(model.laneLineStds)
  if len(lines) >= 3 and len(probs) >= 3 and len(stds) >= 3:
    line_x, left_y, right_y = _arr(lines[1], "x"), _arr(lines[1], "y"), _arr(lines[2], "y")
    left_prob, right_prob, left_std, right_std = probs[1], probs[2], stds[1], stds[2]
  else:
    line_x = left_y = right_y = np.zeros(0)
    left_prob = right_prob = left_std = right_std = math.nan
  f = Frame(t=t_model, line_x=line_x, left_y=left_y, right_y=right_y, left_prob=float(left_prob),
            right_prob=float(right_prob), left_std=float(left_std), right_std=float(right_std),
            model_curvature=float(model.action.desiredCurvature),
            lane_change=enum_int(model.meta.laneChangeState) != OFF, oem=oem, model_valid=bool(model_valid))
  # each input on its own: a blinker or driver torque in a usable carState counts whatever carControl says
  if cs is not None and t_cs is not None:
    f.v_ego = float(cs.vEgo)
    f.steering_pressed = bool(cs.steeringPressed)
    f.blinker = bool(cs.leftBlinker or cs.rightBlinker)
    f.cs_age = t_model - t_cs
  if cc is not None and t_cc is not None:
    f.lat_active = bool(cc.latActive)
    f.cc_age = t_model - t_cc
  f.inputs_age = max(f.cs_age, f.cc_age)
  if cal is not None and t_cal is not None:
    f.cal_status = enum_int(cal.calStatus)
    f.cal_age = t_model - t_cal
    rpy = list(cal.rpyCalib)
    f.rpy = (float(rpy[0]), float(rpy[1]), float(rpy[2])) if len(rpy) == 3 else None
  return f


def _f32(x: float) -> float:
  return float(x) if math.isfinite(x) else math.nan


def fill(msg, out: Output, error: str = "") -> None:
  """Fill a LaneCenterShadow builder from an Output."""
  msg.version = 1
  msg.modelOffset = _f32(out.model_offset)
  msg.oemOffset = _f32(out.oem_offset)
  msg.eligible = out.eligible
  msg.reason = out.reason
  msg.window = out.window
  msg.estimate = out.estimate
  msg.estimateOem = out.estimate_oem
  msg.estimateStd = _f32(out.estimate_se)
  msg.estimateValid = out.estimate_valid
  msg.windows = out.windows
  msg.runs = out.runs
  msg.validSeconds = out.valid_seconds
  msg.proposedTrim = out.proposed_trim
  msg.appliedTrim = 0.0
  msg.resets = out.resets
  msg.error = error
