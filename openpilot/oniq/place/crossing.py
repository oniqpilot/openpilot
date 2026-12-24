"""Watches the car cross a gap in the lane lines (an intersection) and says how it came out. It measures, never steers.

A crossing starts when both inner lane lines drop below LINE while openpilot steers and no blinker was on in the last
3 s. It ends when both are back, and is then measured in the lane the car is nearest to there: how far the car is from
its centre, and how far the car ahead had been when it passed the same spot.

The nearest lane is not always the one our lane leads to: on 2026-12-24 the car left a crossing on the line and settled
in the neighbouring lane, and a clean exit into a wrong lane is "fine" here. Do not steer by nearest_side.

Signs: metres, + right. Heading: rad, + right.
"""
import math
from collections import deque
from dataclasses import dataclass
from statistics import median
from typing import NamedTuple

from openpilot.oniq.place.lane import View

LINE = 0.5             # line probability
WIDTH = (2.2, 4.5)     # m, a believable lane
HALF_BODY = 0.99       # m, half the Ioniq 9 without mirrors
MIN_M, MAX_M = 6.0, 150.0
MAX_TURN = math.radians(25)
MIN_MPS = 2.0
BEFORE_S, BEFORE_SOLID_S = 3.0, 0.5   # lines had to be there for this much of the last seconds; near a stop line they flicker
JUST_S = 1.0           # and the last good frame is this recent: a crossing is watched from its start or not at all
QUIET_S = 3.0          # no blinker for this long before
SOLID_S = 0.5          # lines back for this long end the gap, a shorter return does not
JUDGE_S = 1.0          # then the exit is measured over this long
GIVE_UP_S = 30.0       # standing at a light inside the gap
MAX_STEP_S = 0.25      # a longer hole in the input drops the crossing
LEAD_X = (4.0, 45.0)
LEAD_NEAR = 4.0        # m along the road, a lead point counts for the exit
OFF_CENTRE = 0.5       # m, "on the line" needs more than this: less also shows up in crossings that were fine

LEFT, NONE, RIGHT = -1, 0, 1


class Frame(NamedTuple):
  t: float               # s
  v: float               # m/s, forward
  yaw_rate: float        # rad/s, + right
  active: bool           # openpilot steers
  blinker: int           # LEFT, NONE, RIGHT
  override: bool
  left: float            # m, inner lines at the car
  right: float
  left_prob: float
  right_prob: float
  lead: tuple[float, float] | None = None   # m ahead of the camera, m to the right
  view: View | None = None

  @property
  def solid(self) -> bool:
    return min(self.left_prob, self.right_prob) >= LINE and WIDTH[0] < self.right - self.left < WIDTH[1]

  @property
  def finite(self) -> bool:
    return all(math.isfinite(x) for x in (self.t, self.v, self.yaw_rate, self.left, self.right, self.left_prob, self.right_prob))


@dataclass
class Crossing:
  start: float
  length: float
  duration: float
  offset: float               # the car from the exit lane's centre
  width: float
  lead_offset: float | None   # the car ahead from the same centre, when it passed the same spot
  blinker: int                # first one shown from the start to the end of the judging
  override: bool
  outcome: str                # fine, onLine, lost: the car against the nearest lane, whatever the blinker did
  nearest_side: int           # on the line: where the centre of the nearest lane is, else NONE

  @property
  def end(self) -> float | None:
    return None if self.outcome == "lost" else self.start + self.duration


class CrossingWatch:
  """step() returns "start" when a crossing begins, a Crossing when one is over, else None."""

  def __init__(self) -> None:
    self.last: Frame | None = None
    self.recent: deque[tuple[float, bool, bool]] = deque()   # t, solid, active
    self.last_blinker = -math.inf
    self._idle()

  def _idle(self) -> None:
    self.gap: Frame | None = None
    self.x = self.y = self.heading = 0.0   # travelled in the frame of the gap's start
    self.length = 0.0
    self.back_since: float | None = None
    self.back_length = 0.0
    self.end: float | None = None
    self.exits: list[tuple[float, float, float, float, float]] = []   # x, y, heading, centre, width
    self.leads: list[tuple[float, float]] = []
    self.blinker, self.override = NONE, False

  def step(self, f: Frame) -> "str | Crossing | None":
    dt = f.t - self.last.t if self.last is not None else 0.0
    if not f.finite or not 0 <= dt <= MAX_STEP_S:
      self.last = f if f.finite else None
      self.recent.clear()
      self._idle()
      return None
    self.last = f
    out = self._cross(f, dt) if self.gap is not None else self._look(f)
    if f.blinker != NONE:
      self.last_blinker = f.t
    self.recent.append((f.t, f.solid, f.active))
    while self.recent[0][0] < f.t - BEFORE_S:
      self.recent.popleft()
    return out

  def _look(self, f: Frame) -> str | None:
    n = len(self.recent)
    if (max(f.left_prob, f.right_prob) < LINE and f.active and f.blinker == NONE and f.v > MIN_MPS and n and
        f.t - self.recent[0][0] > 0.8 * BEFORE_S and all(a for _, _, a in self.recent) and
        sum(s for _, s, _ in self.recent) * BEFORE_S >= n * BEFORE_SOLID_S and
        any(s and f.t - t <= JUST_S for t, s, _ in self.recent) and f.t - self.last_blinker > QUIET_S):
      self._idle()
      self.gap = f
      return "start"
    return None

  def _cross(self, f: Frame, dt: float) -> Crossing | None:
    assert self.gap is not None
    self.heading += f.yaw_rate * dt
    step = f.v * dt
    self.x += step * math.cos(self.heading)
    self.y += step * math.sin(self.heading)
    if self.end is None:
      self.length += abs(step)
    if f.lead is not None and LEAD_X[0] < f.lead[0] < LEAD_X[1]:
      c, s = math.cos(self.heading), math.sin(self.heading)
      self.leads.append((self.x + f.lead[0] * c - f.lead[1] * s, self.y + f.lead[0] * s + f.lead[1] * c))
    if self.blinker == NONE:
      self.blinker = f.blinker
    self.override |= f.override

    if not f.active:
      return self._finish(f, "lost")
    if self.length > MAX_M or abs(self.heading) > MAX_TURN or f.t - self.gap.t > GIVE_UP_S:
      self._idle()      # a turn, a road without lines, a long stop
      self.recent.clear()   # the next one needs its own good lines first
      return None
    if not f.solid:
      self.back_since = None
      if self.end is None:
        self.exits.clear()
    else:
      if self.back_since is None:
        self.back_since, self.back_length = f.t, self.length
      self.exits.append((self.x, self.y, self.heading, (f.left + f.right) / 2, f.right - f.left))
      if self.end is None and f.t - self.back_since >= SOLID_S - 1e-6:
        self.end, self.length = self.back_since, self.back_length   # not the way driven while making sure
    if self.end is not None and f.t - self.end >= JUDGE_S - 1e-6:
      if self.length < MIN_M:
        self._idle()
        return None
      return self._finish(f, None)
    return None

  def _finish(self, f: Frame, outcome: str | None) -> Crossing:
    assert self.gap is not None
    offset, width, lead = math.nan, math.nan, None
    if self.exits:
      offset, width = -median(e[3] for e in self.exits), median(e[4] for e in self.exits)
      x, y, heading, centre, _ = self.exits[len(self.exits) // 2]
      c, s = math.cos(heading), math.sin(heading)
      near = [-(px - x) * s + (py - y) * c for px, py in self.leads if abs((px - x) * c + (py - y) * s) < LEAD_NEAR]
      if len(near) >= 5:
        lead = median(near) - centre
    side = NONE
    if outcome is None:
      on_line = abs(offset) > OFF_CENTRE and abs(offset) + HALF_BODY > width / 2
      outcome, side = ("onLine", LEFT if offset > 0 else RIGHT) if on_line else ("fine", NONE)
    done = Crossing(self.gap.t, self.length, (self.end or f.t) - self.gap.t, offset, width, lead, self.blinker, self.override, outcome, side)
    self._idle()
    return done
