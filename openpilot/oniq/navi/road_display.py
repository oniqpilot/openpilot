"""Display-only view of the posted limit and the speed camera ahead, for the Hioniq app. Source: the factory navigation, as oniqNavi.

Neither value may reach a planner: the slowdown reads oniqNavi itself (oniq/long/speed_camera.py)."""
from dataclasses import dataclass

ROAD_MAX_AGE_NS = 1_000_000_000
CAMERA_SHOW_M = 1000.0
MAX_KPH = 127  # all ones in the 7-bit cluster sign: no value


@dataclass(frozen=True)
class CameraDisplay:
  distance: float  # m
  kph: int


def factory_limit(navi) -> int | None:
  """The limit (km/h) the car's own cluster shows (clusterSign, 0x1FA); None while the cluster shows none.

  Not statusSign: oniqNavi cannot tell a cluster that is blank from one that is lost, and a blank one must win.
  Never hda.limitKph or a camera's speed: those belong to a warning ahead, up to 2 km early, not to this road."""
  if navi is None or not navi.enabled or navi.error:
    return None
  sign = navi.clusterSign
  return int(sign.kph) if sign.valid and 0 < sign.kph < MAX_KPH else None


def camera_ahead(navi) -> CameraDisplay | None:
  """controlCamera, not camera: on the guided path, or confirmed by the navigation's own warning.

  Without a destination a camera on a side road can still pass, when its speed equals that warning's."""
  if navi is None or not navi.enabled or navi.error:
    return None
  spot = navi.controlCamera
  if not spot.valid or not 0.0 <= spot.distance <= CAMERA_SHOW_M or not 0 < spot.kph < MAX_KPH:
    return None
  return CameraDisplay(float(spot.distance), int(spot.kph))
