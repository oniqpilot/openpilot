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


def parse_offset_kph(raw: bytes) -> int:
  offset = int(raw)
  if not MIN_OFFSET_KPH <= offset <= MAX_OFFSET_KPH:
    raise ValueError("offset out of range")
  return offset


class RoadSpeedLimit:
  def __init__(self, sign, offset_kph: int, enabled: bool = True):
    self.sign = sign
    self.offset_kph = offset_kph
    self.enabled = enabled  # may change while driving

  @classmethod
  def create(cls, CP, params=None, settings=None):
    """settings: the values plannerd follows while driving; then built even when off, so it can be turned on."""
    if not supports_road_speed_limit(CP):
      return None
    if settings is not None:
      from openpilot.oniq.navi.hud_sign import HudSign
      HudSign.connect()
      return cls(HudSign(), settings[OFFSET_PARAM], settings[FOLLOW_PARAM])
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    if not params.get(FOLLOW_PARAM, return_default=True):
      return None
    from openpilot.oniq.navi.hud_sign import HudSign
    return cls(HudSign(), read_offset_kph(params))

  def cap(self, set_kph: float) -> float:
    if not self.enabled:
      self.sign.skip()
      return set_kph
    limit_kph = self.sign.update()
    if limit_kph is None:
      return set_kph
    floor_kph = min(MIN_ROAD_TARGET_KPH, limit_kph)
    return min(set_kph, max(floor_kph, limit_kph + self.offset_kph))
