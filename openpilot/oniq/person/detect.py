"""People and two-wheelers in the middle 832 by 448 of the narrow road camera, read at half size (416 by 224)."""
import numpy as np

X0, Y0, W, H = 256, 150, 416, 224  # crop origin in the 1344 by 760 image, input size
KEEP = {0: 'p', 1: 'b', 3: 'm'}  # COCO person, bicycle, motorcycle
THRESHOLD = .3


def crop(buf):
  """NV12 to BGR. Luma is averaged 2 by 2, chroma already has half the resolution."""
  if (buf.width, buf.height) != (1344, 760) or buf.stride < 1344 or buf.uv_offset < buf.stride * 760:
    raise ValueError("unexpected narrow camera geometry")
  y = np.ndarray((2*H, 2*W), np.uint8, buf.data, offset=Y0*buf.stride + X0, strides=(buf.stride, 1)).astype(np.int32)
  y = (y[::2, ::2] + y[1::2, ::2] + y[::2, 1::2] + y[1::2, 1::2] + 2) >> 2
  uv = np.ndarray((H, W, 2), np.uint8, buf.data, offset=buf.uv_offset + Y0//2*buf.stride + X0, strides=(buf.stride, 2, 1))
  u, v = (uv.astype(np.int32)-128).transpose(2, 0, 1)
  luma = 298 * np.maximum(y - 16, 0) + 128
  return np.clip(np.stack((luma + 516*u, luma - 100*u - 208*v, luma + 409*v), -1) >> 8, 0, 255).astype(np.uint8)


def overlap(a, b):
  w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
  h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
  return w*h / ((a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - w*h + 1e-6)


def boxes(output, threshold=THRESHOLD):
  """[class, score, [x0, y0, x1, y1]] in full camera pixels, best first within a class."""
  found, offset = [], 0
  for stride in (8, 16, 32):
    cols = W // stride
    n = cols * (H // stride)
    layer = output[offset:offset+n]
    for c, name in KEEP.items():
      score = layer[:, 4] * layer[:, 5+c]
      for i in np.flatnonzero(score >= threshold):
        x, y = (layer[i, :2] + [i % cols, i // cols]) * stride
        w, h = np.exp(layer[i, 2:4]) * stride
        found.append((name, float(score[i]), [float(2*(x-w/2)+X0), float(2*(y-h/2)+Y0), float(2*(x+w/2)+X0), float(2*(y+h/2)+Y0)]))
    offset += n
  kept = []
  for box in sorted(found, key=lambda b: -b[1]):
    if not any(k[0] == box[0] and overlap(k[2], box[2]) > .5 for k in kept):
      kept.append(box)
  return kept
