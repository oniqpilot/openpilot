"""Only report paired plain-red heads. Box coordinates are in the 416 by 192 band."""
import numpy as np

SIDE_MAX = 200  # px between a head and our direction; at a wide crossing our second head hangs 189 px off (2026-12-24)


def crop(buf):
  if (buf.width, buf.height) != (1344, 760) or buf.stride < 1344 or buf.uv_offset < buf.stride * 760:
    raise ValueError("unexpected narrow camera geometry")
  y = np.ndarray((192, 416), np.uint8, buf.data, offset=144*buf.stride + 464, strides=(buf.stride, 1)).astype(np.int32)
  uv = np.ndarray((96, 208, 2), np.uint8, buf.data, offset=buf.uv_offset + 72*buf.stride + 464, strides=(buf.stride, 2, 1))
  u, v = (uv.astype(np.int32)-128).repeat(2, 0).repeat(2, 1).transpose(2, 0, 1)
  luma = 298 * np.maximum(y - 16, 0) + 128
  return np.clip(np.stack((luma + 516*u, luma - 100*u - 208*v, luma + 409*v), -1) >> 8, 0, 255).astype(np.uint8)


def boxes(output):
  offset = 0
  for stride in (8, 16, 32):
    cols = 416 // stride
    n = cols * (192 // stride)
    layer = output[offset:offset+n]
    for i in np.flatnonzero(layer[:, 4] * layer[:, 5:].max(axis=1) >= .50):
      row = layer[i]
      x, y = (row[:2] + [i % cols, i // cols]) * stride
      w, h = np.exp(row[2:4]) * stride
      yield x-w/2, y-h/2, x+w/2, y+h/2, int(row[5:].argmax()), float(row[4] * row[5:].max())
    offset += n


def direction(x, y, yaw):
  """Our direction in the band: the model's path 30 m ahead. Standing, the path is shorter than 5 m, and straight ahead has to do."""
  j = min(range(len(x)), key=lambda i: abs(x[i]-30))
  return 208 + 1141.5 * (yaw + (y[j]/x[j] if x[j] >= 5 else 0.))


def paired(image, candidates, center):
  if not np.isfinite(center) or abs(center - 208) > 165:
    return False
  heads = []
  for x, y, u, v, state, _score in candidates:
    if state in (1, 2, 3, 4):
      return False
    if state != 0 or not (0 <= x < u <= 416 and 0 <= y < v <= 192):
      continue
    w = u - x
    if abs((x + u)/2 - center) > SIDE_MAX or w < max(16, 1.8*(v-y)):
      continue
    b, g, r = image[int(y):int(v)+1, int(x):int(u)+1].astype(np.int16).transpose(2, 0, 1)
    if ((g > 110) & (g-r > 25) & (g-b > 10)).sum() >= 2:
      return False
    if ((r > 150) & (r-g > 90) & (r-b > 60)).sum() >= 4:
      heads.append(((x+u)/2, (y+v)/2, w))
  return any(abs(x-a) > max(w, d) and abs(y-b) <= .6*max(w, d) for x,y,w in heads for a,b,d in heads)
