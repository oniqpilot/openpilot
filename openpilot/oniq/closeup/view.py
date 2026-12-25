"""Is the space between us and the car ahead empty? People and two-wheelers in the narrow road camera, for the closing step (control.py).

The person observer's crop starts about 5 m in front of the bumper, so this uses nearly the whole picture instead, at a third of its size,
with the same model. The bonnet hides the road up to about 3.3 m in front of the bumper. Anything lower than about 0.6 m at 1 m, or
0.85 m right at the bumper, is not in the picture at all: a small child, a pet or a fallen object there is never seen."""
import numpy as np

from openpilot.oniq.person import detect

X0, Y0, SCALE = 48, 20, 3  # crop origin in the 1344 by 760 image; 1248 by 672 pixels become 416 by 224
FOCAL, CX, CY = 1141.5, 672, 380
CAMERA_TO_BUMPER = 1.7
THRESHOLD = .15  # low on purpose: a false box only leaves the car where it already stands
BONNET_ROW = 640  # a box that reaches this row is cut off by the bonnet, so its feet say nothing about the distance
BONNET_RANGE = 5.  # metres from the camera; whoever is cut off by the bonnet is nearer than this
BODY = 1.75  # metres; tall, so that the distance taken from the height of a box is not too short
SIDE = 1.8  # metres to each side of a straight line ahead: half the car and 0.8 m. control.BEND keeps our way inside it
BEHIND = 1.  # metres past the back of the car ahead that still count, for the error of the distance


def crop(buf):
  """NV12 to BGR, luma averaged 3 by 3."""
  if (buf.width, buf.height) != (1344, 760) or buf.stride < 1344 or buf.uv_offset < buf.stride * 760:
    raise ValueError("unexpected narrow camera geometry")
  h, w = detect.H, detect.W
  y = np.ndarray((SCALE*h, SCALE*w), np.uint8, buf.data, offset=Y0*buf.stride + X0, strides=(buf.stride, 1))
  y = y[::3].astype(np.uint16) + y[1::3] + y[2::3]  # whole rows first: that is how they lie in memory, and most of the time went here
  y = ((y[:, ::3] + y[:, 1::3] + y[:, 2::3]) // SCALE**2).astype(np.int32)
  uv = np.ndarray((380, 1344), np.uint8, buf.data, offset=buf.uv_offset, strides=(buf.stride, 1))
  uv, cols = uv[(Y0 + SCALE*np.arange(h) + 1)//2], (X0 + SCALE*np.arange(w) + 1)//2
  u, v = uv[:, 2*cols].astype(np.int32) - 128, uv[:, 2*cols + 1].astype(np.int32) - 128
  luma = 298 * np.maximum(y - 16, 0) + 128
  return np.clip(np.stack((luma + 516*u, luma - 100*u - 208*v, luma + 409*v), -1) >> 8, 0, 255).astype(np.uint8)


def boxes(output, threshold=THRESHOLD):
  """detect.boxes in this crop: [class, score, [x0, y0, x1, y1]] in full camera pixels."""
  origin = (detect.X0, detect.Y0, detect.X0, detect.Y0), (X0, Y0, X0, Y0)
  return [(c, s, [(q - a)*SCALE/2 + b for q, a, b in zip(box, *origin, strict=True)]) for c, s, box in detect.boxes(output, threshold)]


def place(box, rpy, height):
  """(distance from the camera, left edge, right edge) in metres. The nearer of two estimates: feet on the road, and body height."""
  x0, y0, x1, y1 = box
  z = FOCAL*BODY / max(y1 - y0, 1.)
  below = y1 - (CY - FOCAL*rpy[1])
  if y1 >= BONNET_ROW:
    z = min(z, BONNET_RANGE)
  elif below > 10:
    z = min(z, FOCAL*height/below)
  centre = CX + FOCAL*rpy[2]
  return z, (x0 - centre)/FOCAL*z, (x1 - centre)/FOCAL*z


def blocking(found, gap, rpy, height):
  """The nearest box between us and a lead `gap` metres from the bumper, as (class, score, distance from the bumper), or None."""
  near = []
  for kind, score, box in found:
    z, left, right = place(box, rpy, height)
    if z < CAMERA_TO_BUMPER + gap + BEHIND and left < SIDE and right > -SIDE:
      near.append((kind, score, z - CAMERA_TO_BUMPER))
  return min(near, key=lambda n: n[2], default=None)
