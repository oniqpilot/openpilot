"""Cruise target cap for the Ioniq 9's posted stock-navigation sign."""

from openpilot.oniq.navi.hud_sign import HudSign

FOLLOW_PARAM = "FollowRoadSpeedLimit"
OFFSET_PARAM = "SpeedLimitOffsetKph"
MAX_OFFSET_KPH = 30


def supports_road_speed_limit(CP) -> bool:
  return CP.openpilotLongitudinalControl and getattr(CP, "carFingerprint", "") == "HYUNDAI_IONIQ_9"


def read_offset_kph(params) -> int:
  offset = params.get(OFFSET_PARAM, return_default=True)
  return offset if isinstance(offset, int) and 0 <= offset <= MAX_OFFSET_KPH else 0


class RoadSpeedLimit:
  def __init__(self, sign, offset_kph: int):
    self.sign = sign
    self.offset_kph = offset_kph

  @classmethod
  def create(cls, CP, params=None):
    if not supports_road_speed_limit(CP):
      return None
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    if not params.get(FOLLOW_PARAM, return_default=True):
      return None
    return cls(HudSign(), read_offset_kph(params))

  def cap(self, set_kph: float) -> float:
    limit_kph = self.sign.update()
    return min(set_kph, limit_kph + self.offset_kph) if limit_kph is not None else set_kph
