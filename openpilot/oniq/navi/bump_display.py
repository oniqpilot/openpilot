"""Display-only view of a speed bump reported by navigation."""
from dataclasses import dataclass

BUMP_SHOW_M = 300.0
BUMP_MAX_AGE_NS = 1_000_000_000
BY_CAMERA = "camera"  # BumpDisplay.source


@dataclass(frozen=True)
class BumpDisplay:
  distance: float
  slowing: bool = False
  source: str = "map"


def navi_bump(navi) -> BumpDisplay | None:
  if navi is None or not navi.enabled or navi.error:
    return None
  spot = navi.bump
  if not spot.valid or not 0.0 <= spot.distance <= BUMP_SHOW_M:
    return None
  if navi.guidance.valid and navi.guidance.state == 1 and not spot.onPath:
    return None
  return BumpDisplay(float(spot.distance))
