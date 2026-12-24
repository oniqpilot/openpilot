"""Finds the yellow line on our left in one strip of road, by plain rules. Any doubt gives None.

A strip is the road ahead laid out along the path the driving model plans (view.py): rows ahead, columns sideways, luma and blue. A line
we would drive beside stands upright in it. Offsets are in metres from the planned path, + right.
"""
from dataclasses import dataclass
import itertools

import numpy as np

STEP = .03
OFFSETS = np.arange(-3.6, 3.61, STEP)
SEEN = slice(30, 151)        # columns that must be in the picture for a row to count
NEAREST_LEFT = -.55          # a line to follow is left of this; our side is at -0.99
FARTHEST, RIGHTMOST = -3.0, 3.0
INNER = slice(10, len(OFFSETS) - 10)  # columns with room for the windows beside a stripe
ROWS_MIN, SHOWN_MIN = 6, 4   # rows in the picture, and rows that must show a stripe

YELLOW = .30                 # share of blue missing in the light the paint adds, less the same share of the asphalt beside it
STRAIGHT = .075              # m, spread of the stripe over the rows
JUMP, DRIFT = .12, .5        # m, and m/s: how far a reading may be from the line followed
NEED = 4                     # readings in a row before the line counts
HOLD = 1.0                   # s out of sight before the line is dropped


@dataclass(frozen=True)
class Stripe:
  offset: float    # m, its middle
  contrast: float  # brighter than the road on both sides, as a share of the road's light
  rows: float      # share of the rows that show it
  tint: float      # missing blue against the asphalt beside it: white near 0, yellow 0.3 to 1.2
  spread: float    # m
  light: float     # added light per row, 0-255

  @property
  def yellow(self) -> bool:
    return self.tint > YELLOW and self.light > 4


def _mean(total, a, b):
  """Mean over the columns a..b from each column of INNER, from running sums."""
  first, last = INNER.start, INNER.stop
  return (total[:, first + b + 1:last + b + 1] - total[:, first + a:last + a]) / (b - a + 1)


def _beside(total, near, far):
  """The road on one side, luma and blue. Two windows, so that the second line of a pair does not hide the first: the darker counts."""
  luma, other = _mean(total[0], *near), _mean(total[0], *far)
  darker = luma < other
  return np.where(darker, luma, other), np.where(darker, _mean(total[1], *near), _mean(total[1], *far))


def stripes(strip) -> list[Stripe]:
  """Every upright stripe of paint width, left to right. strip: rows ahead, columns sideways, (luma, blue)."""
  strip = strip[strip.any(2)[:, SEEN].mean(1) > .6]
  if len(strip) < ROWS_MIN:
    return []
  total = np.zeros((2, len(strip), len(OFFSETS) + 1), np.float32)
  np.cumsum(strip.transpose(2, 0, 1), 2, np.float32, total[:, :, 1:])
  paint = _mean(total[0], -2, 2)
  left, left_blue = _beside(total, (-6, -4), (-9, -5))
  right, right_blue = _beside(total, (4, 6), (5, 9))
  road = np.maximum(np.median(strip[:, ::4, 0], 1, keepdims=True), 12)
  above = (paint - np.maximum(left, right)) / road
  on = above > .12
  near = on.copy()
  for d in (1, 2):
    near[:, d:] |= on[:, :-d]
    near[:, :-d] |= on[:, d:]
  rows = near.mean(0)
  contrast = np.convolve(np.clip(above, 0, 1.5).mean(0), np.ones(3) / 3, 'same')
  offsets = OFFSETS[INNER]

  out = []
  for i in np.flatnonzero((offsets >= FARTHEST) & (offsets <= RIGHTMOST) & (contrast >= .05) & (rows >= .4)):
    w = slice(max(i - 5, 0), i + 6)
    if contrast[i] < contrast[w].max():
      continue
    r = np.flatnonzero(on[:, w].any(1))
    if len(r) < SHOWN_MIN:
      continue
    j = np.argmax(above[r][:, w], 1) + w.start
    x = offsets[j]
    blue = (total[1, r, j + INNER.start + 3] - total[1, r, j + INNER.start - 2]) / 5
    asphalt, asphalt_blue = (left[r, j] + right[r, j]) / 2, (left_blue[r, j] + right_blue[r, j]) / 2
    light = float((paint[r, j] - asphalt).sum())
    missing = light - float((blue - asphalt_blue).sum())
    tint = missing / max(light, 1e-3) - float(asphalt.mean() - asphalt_blue.mean()) / max(float(asphalt.mean()), 1)
    out.append(Stripe(float(np.average(x, weights=above[r, j])), float(contrast[i]), float(rows[i]), tint, float(x.std()), light / len(r)))
  return out


def crossing(found: list[Stripe]) -> bool:
  """The stripes of a pedestrian crossing."""
  if sum(s.yellow and -2.9 < s.offset < 1.2 for s in found) >= 4:
    return True
  x = sorted(s.offset for s in found if s.contrast > .15)
  return sum(.3 < b - a < 1.1 for a, b in itertools.pairwise(x)) >= 4 and sum(s.yellow for s in found) >= 3


def nearest_left(found: list[Stripe]) -> Stripe | None:
  """The nearest clear stripe on our left, whatever its colour."""
  return max((s for s in found if s.offset <= NEAREST_LEFT + .15 and s.contrast > .10), key=lambda s: s.offset, default=None)


def nearest_right(found: list[Stripe]) -> Stripe | None:
  return min((s for s in found if s.offset > .6 and s.contrast > .10 and s.rows >= .85 and s.spread < .05), key=lambda s: s.offset, default=None)


class Reader:
  """Follows one line from picture to picture."""

  def __init__(self) -> None:
    self.drop()

  def drop(self) -> None:
    self.line: float | None = None
    self.last = 0.
    self.count = self.nearer = 0

  def _lock(self, offset: float, t: float) -> None:
    self.line, self.last, self.count, self.nearer = offset, t, 1, 0

  def step(self, t: float, found: list[Stripe]) -> float | None:
    """The line's offset at time t (s), or None for unknown."""
    lines = [] if crossing(found) else [s for s in found if s.yellow and s.spread < STRAIGHT and s.offset <= NEAREST_LEFT]
    if self.line is not None and t - self.last > HOLD:
      self.drop()
    if not lines:
      return None
    if self.line is None:
      # a new line must itself be the nearest stripe of any colour: a kerb or a railing lies behind the lane's own line
      s = nearest_left(found)
      if s in lines and s.contrast >= .12 and s.rows >= .6:
        self._lock(s.offset, t)
      return None
    # a second yellow line nearer to us, three times running: follow that one, unknown until it is confirmed
    second = [s.offset for s in lines if self.line + .15 < s.offset < self.line + .45 and s.contrast > .12]
    self.nearer = self.nearer + 1 if second else 0
    if self.nearer >= 3:
      self._lock(max(second), t)
      return None
    offset = min((s.offset for s in lines), key=lambda x: abs(x - self.line))
    if abs(offset - self.line) > JUMP + DRIFT * (t - self.last):
      return None
    self.line += .5 * (offset - self.line)
    self.last = t
    self.count += 1
    return self.line if self.count >= NEED else None
