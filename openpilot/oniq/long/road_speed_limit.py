"""Cruise target cap for the Ioniq 9's posted stock-navigation sign."""

FOLLOW_PARAM = "FollowRoadSpeedLimit"
OFFSET_PARAM = "SpeedLimitOffsetKph"
MIN_OFFSET_KPH = -30
MAX_OFFSET_KPH = 30
MIN_ROAD_TARGET_KPH = 10


def supports_road_speed_limit(CP) -> bool:
  return CP.openpilotLongitudinalControl and getattr(CP, "carFingerprint", "") == "HYUNDAI_IONIQ_9"


def read_offset_kph(params) -> int:
  offset = params.get(OFFSET_PARAM, return_default=True)
  return offset if type(offset) is int and MIN_OFFSET_KPH <= offset <= MAX_OFFSET_KPH else 0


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
    from openpilot.oniq.navi.hud_sign import HudSign
    return cls(HudSign(), read_offset_kph(params))

  def cap(self, set_kph: float) -> float:
    limit_kph = self.sign.update()
    if limit_kph is None:
      return set_kph
    floor_kph = min(MIN_ROAD_TARGET_KPH, limit_kph)
    return min(set_kph, max(floor_kph, limit_kph + self.offset_kph))
