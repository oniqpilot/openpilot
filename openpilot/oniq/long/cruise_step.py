"""Row 3: cruise +/- held moves the set speed in steps of 10 (Carrot, 12.16), not stock's 5.

Carrot a8506841a cruise.py:568-574 `_long_button_speed`: a held + goes to the next multiple of 10 above, a held - to the
next one below, in the driver's unit. Stock `_update_v_cruise_non_pcm` with a long-press delta of 10 does the same: a
partial interval snaps to the multiple (ceil / floor), an exact one moves a full 10 (tests/test_cruise_step.py checks
both against each other). The short press keeps stock's 1 (Carrot CruiseSpeedUnitBasic 1). Stock's hold timing
(CRUISE_LONG_PRESS, 0.5 s, repeating) is kept; Carrot's CruiseButtonLongDelay, the presets CruiseSpeed1-5 and the
paddle / gap-button modes (CruiseButtonMode) are not ported.
"""
from openpilot.oniq.long import flags

STOCK_STEP = 5
CARROT_STEP = 10


def long_press_step(CP, params=None) -> int:
  pack = flags.read(CP, params)
  return CARROT_STEP if pack is not None and pack.has(flags.CRUISE_STEP_10) else STOCK_STEP
