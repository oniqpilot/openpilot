"""Display-only view of the posted limit and the speed camera ahead, for the Hioniq app. Source: the factory navigation, as oniqNavi.

Neither value may reach a planner: the slowdown reads oniqNavi itself (oniq/long/speed_camera.py)."""
from dataclasses import dataclass

ROAD_MAX_AGE_NS = 1_000_000_000
CAMERA_SHOW_M = 1000.0
MAX_KPH = 127  # the sign fields are 7 bits; all ones is no value


@dataclass(frozen=True)
class CameraDisplay:
  distance: float  # m
  kph: int


def factory_limit(navi) -> int | None:
  """The limit (km/h) the car's own cluster shows, else the one in the navigation's status frame; None while the car sends blank.

  Never hda.limitKph or a camera's speed: those belong to a warning ahead, up to 2 km early, not to this road."""
  if navi is None or not navi.enabled or navi.error:
    return None
  for sign in (navi.clusterSign, navi.statusSign):
    if sign.valid and 0 < sign.kph < MAX_KPH:
      return int(sign.kph)
  return None


def camera_ahead(navi) -> CameraDisplay | None:
  """controlCamera, not camera: on the guided path, or confirmed by the navigation's own warning. A camera on a side road stays out."""
  if navi is None or not navi.enabled or navi.error:
    return None
  spot = navi.controlCamera
  if not spot.valid or not 0.0 <= spot.distance <= CAMERA_SHOW_M or not 0 < spot.kph < MAX_KPH:
    return None
  return CameraDisplay(float(spot.distance), int(spot.kph))
