"""Cuts the strip of road 5.6 to 10.4 m ahead out of the narrow camera's picture, laid out along the model's planned path."""
import numpy as np

from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.oniq.yellowline.reader import OFFSETS

SIZE = (1344, 760)
INTRINSICS = DEVICE_CAMERAS[("mici", "os04c10")].narrow_road.intrinsics
BOTTOM = 690                          # rows below show the car's own bonnet
AHEAD = np.arange(5.6, 10.41, .3)     # m along the path
AT = 8.                               # m along the path where offsets are read
PATH_X = np.arange(0, 13, .1)
SHORTEST = 12.                        # m, a shorter plan has no path to lay out along


def layout(path_x, path_y, rpy, height):
  """Picture coordinates of the strip: columns, rows, and which of them are in the picture."""
  y = np.interp(PATH_X, path_x, path_y)
  heading = np.arctan(np.gradient(y, PATH_X))
  along = np.append(0, np.cumsum(np.hypot(np.diff(PATH_X), np.diff(y))))
  x, y, heading = (np.interp(AHEAD, along, q)[:, None] for q in (PATH_X, y, heading))
  gx, gy = x - OFFSETS * np.sin(heading), y + OFFSETS * np.cos(heading)
  points = np.stack([gx.ravel(), gy.ravel(), np.full(gx.size, height)])
  u, v, w = INTRINSICS @ view_frame_from_device_frame @ rot_from_euler(rpy) @ points
  px, py = u / w, v / w
  inside = (px >= 0) & (px < SIZE[0] - 1) & (py >= 0) & (py < BOTTOM)
  return px[inside].astype(int), py[inside].astype(int), inside


def strip(buf, where):
  """The strip (rows ahead, sideways, (luma, blue)), 0 outside the picture. Luma is the mean of red and green, blue as in rgb."""
  if (buf.width, buf.height) != SIZE or buf.stride < SIZE[0] or buf.uv_offset < buf.stride * SIZE[1]:
    raise ValueError("unexpected narrow camera geometry")
  px, py, inside = where
  data = np.frombuffer(buf.data, np.uint8)
  luma = 298 * np.maximum(data[py * buf.stride + px].astype(np.int32) - 16, 0) + 128
  chroma = buf.uv_offset + (py // 2) * buf.stride + (px // 2) * 2
  u, v = data[chroma].astype(np.int32) - 128, data[chroma + 1].astype(np.int32) - 128
  red, green, blue = (np.clip(c >> 8, 0, 255) for c in (luma + 409*v, luma - 100*u - 208*v, luma + 516*u))
  out = np.zeros((inside.size, 2), np.float32)
  out[inside, 0], out[inside, 1] = (red + green) / 2, blue
  return out.reshape(len(AHEAD), len(OFFSETS), 2)
