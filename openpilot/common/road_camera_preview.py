"""Shared parking admission and projection for road-camera aiming previews."""

import math

from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.transformations import euler2rot_single
from openpilot.selfdrive.locationd.calibrationd import PITCH_LIMITS, RPY_INIT, is_calibration_valid


FRAME_TIMEOUT = 4
UNRECOGNIZED_NOTICE = "차량이 인식되지 않아 정차 여부를 확인할 수 없습니다. 정차한 상태에서만 사용하세요"
WIDE_UNAVAILABLE = "광각 영상이 없습니다"
WIDE_NOTICE = "광각은 참고용 — 위치 맞춤은 주 카메라 기준"


def horizon_y(center_y, focal_length, pitch):
  return center_y - focal_length * math.tan(pitch)


def calibrated_rpy(calibration):
  rpy = tuple(calibration.rpyCalib)
  if calibration.calStatus == "calibrated" and len(rpy) == 3 and all(map(math.isfinite, rpy)) and is_calibration_valid(rpy):
    return rpy
  return None


def camera_guide_geometry(camera, rpy, pitch_limits=PITCH_LIMITS, aspect_ratio=None):
  """Return guide positions in image-height units, with x spanning the image."""
  focal = camera.focal_length / camera.height
  horizon = None
  if rpy is not None:
    nx, ny, nz = view_frame_from_device_frame @ euler2rot_single(rpy)[:, 2]
    if abs(ny) > 1e-6:
      aspect = camera.width / camera.height if aspect_ratio is None else aspect_ratio
      offset = aspect * nx / (2 * ny)
      current = 0.5 - focal * nz / ny
      horizon = [float(current + offset), float(current - offset)]
  return {
    "top": horizon_y(0.5, focal, pitch_limits[1]),
    "bottom": horizon_y(0.5, focal, pitch_limits[0]),
    "target": horizon_y(0.5, focal, RPY_INIT[1]),
    "horizon": horizon,
  }


def guide_geometry(sensor, rpy, device_type="mici"):
  camera = DEVICE_CAMERAS.get((device_type, sensor), DEVICE_CAMERAS["mici", "os04c10"]).fcam
  return camera_guide_geometry(camera, rpy)
