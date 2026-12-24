"""The longitudinal settings plannerd follows while driving."""
from openpilot.oniq.alley import speed as alley_speed
from openpilot.oniq.garage import speed as garage_speed
from openpilot.oniq.long import early_decel, model_stop, speed_camera
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM, parse_offset_kph, read_offset_kph
from openpilot.oniq.long.stop_params import stop_feature_enabled
from openpilot.oniq.settings.live import LiveSettings, parse_bool

STOP_FEATURES = (model_stop.PARAM, speed_camera.PARAM, early_decel.PARAM, "CloserLeadStop", garage_speed.PARAM, alley_speed.PARAM)


def long_settings(params) -> LiveSettings:
  return LiveSettings(params, {
    FOLLOW_PARAM: (lambda: bool(params.get(FOLLOW_PARAM, return_default=True)), parse_bool),
    OFFSET_PARAM: (lambda: read_offset_kph(params), parse_offset_kph),
    **{key: (lambda key=key: stop_feature_enabled(key, params), parse_bool) for key in STOP_FEATURES},
  })
