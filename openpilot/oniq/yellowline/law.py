"""The gentle push away from the yellow line that was simulated offline (2026-12-24). It is only written to the log: nothing steers by it."""
import math

HALF = .99 + .07     # m, half the body without mirrors and half a painted line
ENOUGH = .35         # m of room on the left that needs no push
KEEP_RIGHT = .30     # m of room that stays on the right
SHARE, MOST = .4, .15  # share of the needed curvature, and the most m/s2
SMOOTH = .6          # s
LEFT_BEND = -1 / 600  # 1/m, the model's request; left is negative


def room(distance: float | None) -> float:
  """From the body's side to the near edge of a line this far from the car's middle. NaN when there is none."""
  return math.nan if distance is None else distance - HALF


class Push:
  def __init__(self) -> None:
    self.drop()

  def drop(self) -> None:
    self.curvature = 0.
    self.last: float | None = None

  def step(self, t: float, v: float, bend: float, left: float, right: float) -> float:
    """Extra curvature, + right. left and right are the room 8 m ahead, NaN for unknown."""
    dt = 0. if self.last is None else t - self.last
    if not 0 <= dt <= 1.:
      self.drop()
      dt = 0.
    self.last = t
    want = 0.
    if bend < LEFT_BEND and math.isfinite(left) and math.isfinite(right):
      # not past the middle, and not into the room kept on the right
      metres = max(min(ENOUGH - left, (right - left) / 2, right - KEEP_RIGHT), 0.)
      reach = min(max(1.6 * v, 8.), 28.)
      want = min(SHARE * 2 * metres / reach**2, MOST / v**2)
    self.curvature += (1 - math.exp(-dt / SMOOTH)) * (want - self.curvature)
    return self.curvature
