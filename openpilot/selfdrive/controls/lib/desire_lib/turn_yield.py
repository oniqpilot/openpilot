"""Blinker turn desire setting (BlinkerTurnDesire)."""

BLINKER_TURN_DESIRE_PARAM = "BlinkerTurnDesire"
# The one default for BlinkerTurnDesire; params_keys.h and carrot_settings.json must match it (test_turn_yield checks).
BLINKER_TURN_DESIRE_DEFAULT = True


def blinker_turn_desire_enabled(params) -> bool:
  value = params.get(BLINKER_TURN_DESIRE_PARAM)
  return BLINKER_TURN_DESIRE_DEFAULT if value is None else bool(value)
