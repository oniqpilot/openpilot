"""What kind of place the road camera shows, from one tiny picture a second: car park, street by day or night, tunnel, covered entrance, underpass.

3,258 weights, plain numpy, well under a millisecond per picture. Trained offline on this car's drives (weights.npz, float32); only `garage`
and the two street scores are used. It is not trusted alone: place.py also wants the dark and a down ramp in this drive."""
from pathlib import Path

import numpy as np

CLASSES = ('garage', 'day_street', 'night_street', 'tunnel', 'covered_entrance', 'underpass')
STREETS = [CLASSES.index('day_street'), CLASSES.index('night_street')]
H, W = 18, 32
WIDTH, HEIGHT = 1344, 760
TEMPERATURE = .65
WEIGHTS = Path(__file__).with_name('weights.npz')
GAP = 1.5  # s; pictures further apart than this do not belong together


def _edges(size, parts):
  return np.round(np.linspace(0, size, parts + 1)).astype(int)


def _shrink(plane, rows, cols):
  total = np.add.reduceat(np.add.reduceat(plane.astype(np.uint32), rows[:-1], 0), cols[:-1], 1)
  area = np.diff(rows)[:, None] * np.diff(cols)[None]
  return total / (area if total.ndim == 2 else area[..., None])


def picture(buf):
  """The whole narrow road camera picture (NV12) as 18 by 32 RGB, every cell the mean of its area."""
  if (buf.width, buf.height) != (WIDTH, HEIGHT) or buf.stride < WIDTH or buf.uv_offset < buf.stride * HEIGHT:
    raise ValueError("unexpected narrow camera geometry")
  y = np.ndarray((HEIGHT, WIDTH), np.uint8, buf.data, strides=(buf.stride, 1))
  uv = np.ndarray((HEIGHT//2, WIDTH//2, 2), np.uint8, buf.data, offset=buf.uv_offset, strides=(buf.stride, 2, 1))
  y = 1.164 * (_shrink(y, _edges(HEIGHT, H), _edges(WIDTH, W)) - 16)
  u, v = (_shrink(uv, _edges(HEIGHT//2, H), _edges(WIDTH//2, W)) - 128).transpose(2, 0, 1)
  rgb = np.stack((y + 1.596*v, y - .392*u - .813*v, y + 2.017*u), -1)
  return np.clip(np.rint(rgb), 0, 255).astype(np.uint8)


def _conv(x, weight, bias):
  """3 by 3, stride 2, padding 1, then ReLU."""
  _, h, w = x.shape
  x = np.pad(x, ((0, 0), (1, 1), (1, 1)))
  rows, cols = (h + 1)//2, (w + 1)//2
  out = np.zeros((len(weight), rows, cols), np.float32)
  for i in range(3):
    for j in range(3):
      out += np.tensordot(weight[:, :, i, j], x[:, i:i + 2*rows - 1:2, j:j + 2*cols - 1:2], 1)
  return np.maximum(out + bias[:, None, None], 0)


class Scene:
  def __init__(self, path=WEIGHTS):
    with np.load(path) as f:
      self.weights = {k: f[k] for k in f.files}
    self.recent = []  # (s, picture), up to the last three

  def score(self, now, image):
    """The probability of each class for this picture, given the last three."""
    if self.recent and not 0 < now - self.recent[-1][0] <= GAP:
      self.recent = []
    before = np.mean([p for _, p in self.recent], 0).astype(np.uint8) if self.recent else image
    self.recent = (self.recent + [(now, image)])[-3:]
    x = np.concatenate((image, before), 2).transpose(2, 0, 1).astype(np.float32) / 255
    for layer in (0, 2, 4):
      x = _conv(x, self.weights[f'cnn.{layer}.weight'], self.weights[f'cnn.{layer}.bias'])
    x = x.reshape(len(x), 3, 2, 2).mean((1, 3))  # 3 by 4 cells to 1 by 2
    z = (self.weights['score.weight'] @ x.reshape(-1) + self.weights['score.bias']) / TEMPERATURE
    z = np.exp(z - z.max())
    return z / z.sum()
