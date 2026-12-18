"""Params `OniqLongPack` (INT, default 0): which longitudinal features run. One bit per feature, the driving mode in
bits 8-10. 0, a negative value, or only unknown bits: nothing runs, and the planner and cruise helper are stock.

Read once when plannerd / controlsd start (next drive after a change), and only with openpilot longitudinal
(CarParams.openpilotLongitudinalControl, alpha long). Roadmap rows in brackets.
"""
from dataclasses import dataclass

from openpilot.oniq.long.carrot import DrivingMode

PARAM = "OniqLongPack"

ACCEL_PROFILE = 1 << 0      # [6] Carrot CruiseMaxVals: accel ceiling per speed (12.16 values)
VISION_CURVE = 1 << 1       # [7] Carrot vision curve slowdown (AutoCurveSpeedFactor 120, floor 30 km/h)
# 1 << 2 is kept free for [21], the 12.16 blinker turn cap: it reads modelV2.meta.desire, which stock v1.0 does not have
# (a turn desire needs row 20 first)
CRUISE_STEP_10 = 1 << 3     # [3] cruise +/- held: steps of 10 (stock: 5)
NAVI_CAMERA = 1 << 4        # [10] factory-navi speed camera; section enforcement
NAVI_BUMP_SCHOOL = 1 << 5   # [11] factory-navi speed bump; school zone
NAVI_RAMP_CURVE = 1 << 6    # [8] factory-navi IC/JC ramp curves (12.16 default on)
NAVI_CURVE = 1 << 7         # [8] factory-navi other freeway curves (12.16 default off)
FEATURES = (ACCEL_PROFILE | VISION_CURVE | CRUISE_STEP_10 | NAVI_CAMERA | NAVI_BUMP_SCHOOL | NAVI_RAMP_CURVE |
            NAVI_CURVE)
NAVI = NAVI_CAMERA | NAVI_BUMP_SCHOOL | NAVI_RAMP_CURVE | NAVI_CURVE
PLANNER = FEATURES & ~CRUISE_STEP_10
MODE_SHIFT, MODE_MASK = 8, 0x7  # [5] 0 none, 1 eco, 2 safe, 3 normal, 4 high (Carrot DrivingMode); scales ACCEL_PROFILE


@dataclass(frozen=True)
class Pack:
  bits: int
  mode: DrivingMode

  def has(self, bit: int) -> bool:
    return bool(self.bits & bit)


def parse(value) -> Pack | None:
  """None when nothing runs. A driving mode turns the accel profile on (the mode only scales it)."""
  try:
    value = int(value or 0)
  except (TypeError, ValueError):
    return None
  if value <= 0:
    return None
  bits = value & FEATURES
  raw_mode = (value >> MODE_SHIFT) & MODE_MASK
  mode = DrivingMode(raw_mode) if raw_mode in (m.value for m in DrivingMode) else DrivingMode.Normal
  if raw_mode in (m.value for m in DrivingMode):
    bits |= ACCEL_PROFILE
  return Pack(bits, mode) if bits else None


def read(CP, params=None) -> Pack | None:
  """The pack for this drive, or None (no openpilot longitudinal, param 0 or unreadable)."""
  if not CP.openpilotLongitudinalControl:
    return None
  if params is None:
    from openpilot.common.params import Params
    params = Params()
  try:
    return parse(params.get(PARAM))
  except Exception:  # an unreadable param is "off", never a crash in plannerd / controlsd
    return None
