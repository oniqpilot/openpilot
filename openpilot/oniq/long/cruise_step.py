"""Row 3: cruise +/- held moves the set speed in steps of 10 (Carrot, 12.16), not stock's 5.

Carrot a8506841a cruise.py:568-574 `_long_button_speed`: a held + goes to the next multiple of 10 above, a held - to the
next one below, in the driver's unit (km/h, or mph converted back to the stored km/h). `long_press_speed` is that
function; cruise.py calls it in place of stock's long-press step when CRUISE_STEP_10 is set. Stock's own long press
works in IMPERIAL_INCREMENT (1.6 km/h, mph rounded), whose 10-step grid would be 16 km/h, not 10 mph.
One change: Carrot rounds the selected-unit speed to 6 digits; stock stores the set speed rounded to 0.1 km/h
(cruise.py, round(v_cruise_kph, 1)), so a snapped 50 mph is stored as 80.5 km/h = 50.02 mph and a held - would snap back
to 50. Here a multiple of 10 counts as reached when the stored speed is within half that storage step (0.05 km/h) of
it: 80.5 km/h is 50 mph, 80.4 and 80.6 km/h are below and above it.
The short press keeps stock's one unit (Carrot CruiseSpeedUnitBasic 1). Stock's hold timing (CRUISE_LONG_PRESS, 0.5 s,
repeating) is kept; Carrot's CruiseButtonLongDelay, the presets CruiseSpeed1-5 and the paddle / gap-button modes
(CruiseButtonMode) are not ported.
"""
import math

from openpilot.common.constants import CV
from openpilot.oniq.long import flags

STORED_HALF_STEP_KPH = 0.05  # stock stores the set speed rounded to 0.1 km/h


def carrot_long_press(CP, params=None) -> bool:
  pack = flags.read(CP, params)
  return pack is not None and pack.has(flags.CRUISE_STEP_10)


def long_press_speed(v_cruise_kph: float, accel: bool, is_metric: bool) -> float:
  """The set speed after one held +/- step, km/h: the next multiple of 10 km/h or mph above (accel) or below."""
  factor = 1.0 if is_metric else CV.MPH_TO_KPH
  selected = v_cruise_kph / factor
  tol = STORED_HALF_STEP_KPH / factor
  if accel:
    return (math.floor((selected + tol) / 10) + 1) * 10 * factor
  return (math.ceil((selected - tol) / 10) - 1) * 10 * factor
