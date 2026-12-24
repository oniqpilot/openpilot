"""Which lane we entered a crossing in, and what the model and the car's camera said about the lane we came out in.
Raw numbers for the log: whoever reads it decides what counts as a wrong lane. Nothing steers by them.

The entry lane is counted from the centre line among the lanes that go straight on (1 = beside it), from the paint colours
of the car's own camera and our lane changes: a left-turn lane that opens beside us does not change it. It is often
unknown: replayed over 60 labelled crossings 39 answers were right, 1 wrong, 20 missing.

Signs: metres, + right. Heading: rad, + right.
"""
import math
from collections import Counter, deque
from typing import NamedTuple

PAINT_ADDRESS, PAINT_BUS, PAINT_LEN = 0x362, 1, 32   # the front camera's lane lines
UNSURE, WHITE, YELLOW = 0, 1, 2
SURE = 2               # the camera's confidence, 0 to 3

CELL = 2.0             # m, colours are voted over this
RUN = 5                # cells with the same colours in a row before they count
CENTRE_RUN = 15        # a yellow line that turns another colour sooner was no centre line: 18 m of island edge once passed for one
LOST, LOST_M = 0.35, 8.0       # both inner lines below this for this far: a turn or a crossing, the count is void
SHIFT_FRAMES = 12      # a lane change is a line that jumps from one side to the other within these model frames
SHIFT_MPS = 1.5        # and only while moving

AHEAD_S = (0.5, 1.0, 2.0, 3.0) # the exit is measured from this long before it
KEEP_S = 6.0           # the longest of those, the judging after the exit, and room
YELLOW_FROM_S = 0.5    # a yellow line this soon after the start still belongs to the entry


class Paint(NamedTuple):
  """Colour of the lines beside the car: 0 unsure, 1 white, 2 yellow, 3 blue."""
  left: int
  right: int


def decode_paint(dat: bytes) -> Paint | None:
  if len(dat) != PAINT_LEN:
    return None
  return Paint(dat[6] & 0xF if dat[7] & 3 >= SURE else 0, dat[6] >> 4 if dat[7] >> 4 & 3 >= SURE else 0)


class View(NamedTuple):
  """The model's path and left road edge. Beside a painted centre line that edge is the far side of the road."""
  path_x: list[float]
  path_y: list[float]
  edge_x: list[float]
  edge_y: list[float]
  edge_std: float


class EntryLane:
  """The lane from the centre line. `at_least` says the true one may be further right."""

  def __init__(self) -> None:
    self.odometer = 0.0
    self.left, self.right = Counter[int](), Counter[int]()   # this cell's colours: counts, the car may stand here for long
    self.cell = 0
    self.reset()

  def reset(self) -> None:
    self.forget()
    self.lines: deque[tuple[float, float, float]] = deque(maxlen=SHIFT_FRAMES + 1)   # left, right, speed
    self.lost_since: float | None = None

  def forget(self) -> None:
    self.lane: int | None = None
    self.at_least = False
    self.yellow_run = self.kerb_run = 0
    self.yellow_cells = 0   # like yellow_run, but unsure cells in between do not start it again
    self.unproven = False   # the count rests on a yellow line that has not lasted CENTRE_RUN yet
    self.disputed = False   # such a line ended early: the kerb is no answer either, both sides of an alley are yellow

  def paint(self, paint: Paint) -> None:
    cell = int(self.odometer // CELL)
    if cell != self.cell:
      self._vote()
      self.cell = cell
    self.left[paint.left] += 1
    self.right[paint.right] += 1

  def _clear_votes(self) -> None:
    self.left.clear()
    self.right.clear()

  def _vote(self) -> None:
    if not self.left:
      return
    left, right = self.left.most_common(1)[0][0], self.right.most_common(1)[0][0]
    self._clear_votes()
    if self.unproven and left not in (UNSURE, YELLOW):
      self.forget()
      self.disputed = True
    self.yellow_run = self.yellow_run + 1 if left == YELLOW else 0
    if left != UNSURE:
      self.yellow_cells = self.yellow_cells + 1 if left == YELLOW else 0
    self.kerb_run = self.kerb_run + 1 if left == WHITE and right == YELLOW else 0
    if self.yellow_run >= RUN:
      self.unproven |= self.lane != 1
      self.lane, self.at_least = 1, False
    elif self.kerb_run >= RUN and self.lane is None and not self.disputed:   # the kerb is on our right and no centre line on our left
      self.lane, self.at_least = 2, True
    if self.yellow_cells >= CENTRE_RUN:
      self.unproven = False

  def drive(self, step: float, speed: float, left: float, right: float, prob: float) -> None:
    """One model frame: metres driven since the last one, speed, inner lines at the car, the better one's probability."""
    self.odometer += abs(step)
    if prob >= LOST:
      self.lost_since = None
    elif self.lost_since is None:
      self.lost_since = self.odometer
    if self.lost_since is not None and self.odometer - self.lost_since >= LOST_M:
      self.forget()
      self._clear_votes()
    self.lines.append((left, right, speed))
    if len(self.lines) > SHIFT_FRAMES:
      self._shift()

  def _shift(self) -> None:
    left0, right0, speed0 = self.lines[0]
    left, right, _ = self.lines[-1]
    to_right = right0 < 0.95 and right > 1.5 and right - right0 > 1.0 and left > -1.0
    to_left = left0 > -0.95 and left < -1.5 and left0 - left > 1.0 and right < 1.0
    if not (to_right or to_left) or speed0 <= SHIFT_MPS:
      return
    self.lines.clear()                     # the same jump must not be seen again, at any speed
    self._clear_votes()                    # they belong to the lane we left
    self.yellow_run = self.yellow_cells = self.kerb_run = 0
    if self.lane is None:
      return
    if to_right:
      self.lane += not self.at_least       # "2 or more" stays that
    elif self.at_least or self.lane == 1:
      self.lane, self.at_least = None, False
    else:
      self.lane -= 1


class Seen(NamedTuple):
  t: float
  x: float
  y: float
  heading: float
  view: View | None


class ExitView:
  """The last seconds of our own way and what the model drew, to be measured once the exit is known."""

  def __init__(self) -> None:
    self.reset()

  def reset(self) -> None:
    self.x = self.y = self.heading = 0.0
    self.seen: deque[Seen] = deque()

  def drive(self, t: float, step: float, turned: float, view: View | None) -> None:
    self.heading += turned
    self.x += step * math.cos(self.heading)
    self.y += step * math.sin(self.heading)
    self.seen.append(Seen(t, self.x, self.y, self.heading, view))
    while self.seen[0].t < t - KEEP_S:
      self.seen.popleft()

  def _at(self, t: float) -> Seen | None:
    best = min(self.seen, key=lambda s: abs(s.t - t), default=None)
    return best if best is not None and abs(best.t - t) <= 0.1 else None

  def from_left_edge(self, exit_t: float) -> list[tuple[float, float]]:
    """For each of AHEAD_S: how far right of the model's left road edge its path meets the exit, and that edge's std.
    nan where it did not reach that far or the time is gone."""
    out, end = [], self._at(exit_t)
    for ahead in AHEAD_S:
      s = self._at(exit_t - ahead)
      if end is None or s is None or s.view is None:
        out.append((math.nan, math.nan))
        continue
      v = s.view
      out.append((across(s, end, v.path_x, v.path_y) - across(s, end, v.edge_x, v.edge_y), v.edge_std))
    return out


def across(s: Seen, end: Seen, xs: list[float], ys: list[float]) -> float:
  """Where a line drawn at s passes the plane through `end`, metres right of it. nan if it stops short."""
  c, n, ce, ne = math.cos(s.heading), math.sin(s.heading), math.cos(end.heading), math.sin(end.heading)
  last: tuple[float, float] | None = None
  for x, y in zip(xs, ys, strict=False):
    dx, dy = s.x + x * c - y * n - end.x, s.y + x * n + y * c - end.y
    forward, right = dx * ce + dy * ne, -dx * ne + dy * ce
    if forward >= 0:
      if last is None or forward == last[0]:
        return right
      return last[1] + (right - last[1]) * -last[0] / (forward - last[0])
    last = forward, right
  return math.nan


class Lanes(NamedTuple):
  """What goes into the log with a crossing."""
  lane: int              # 0 unknown
  at_least: bool
  exit: list[tuple[float, float]]
  left_yellow: float     # s from the exit to the first sure yellow line on our left, negative before it, nan for none
  left_sure: int         # camera frames from the exit until now with a sure colour on our left
  left_yellow_n: int     # and how many of those said yellow: a yellow crosswalk gives about half a second of them


class LaneLog:
  """Fed with every model frame and every camera paint frame; begin() and finish() bracket a crossing."""

  def __init__(self) -> None:
    self.entry, self.exit = EntryLane(), ExitView()
    self._begin(math.inf)

  def _begin(self, t: float) -> None:
    self.started = t
    self.at_start = (self.entry.lane or 0, self.entry.at_least)
    self.yellow_at = math.nan
    self.lefts: deque[tuple[float, int]] = deque()   # sure colours on our left in the last seconds

  def reset(self) -> None:
    self.entry.reset()
    self.exit.reset()
    self._begin(math.inf)

  def paint(self, t: float, dat: bytes) -> None:
    paint = decode_paint(dat)
    if paint is None:
      return
    self.entry.paint(paint)
    if paint.left:
      self.lefts.append((t, paint.left))
    while self.lefts and self.lefts[0][0] < t - KEEP_S:
      self.lefts.popleft()
    if paint.left == YELLOW and math.isnan(self.yellow_at) and t > self.started + YELLOW_FROM_S:
      self.yellow_at = t

  def drive(self, t: float, dt: float, v: float, yaw_rate: float, left: float, right: float, prob: float, view: View | None) -> None:
    self.entry.drive(v * dt, v, left, right, prob)
    self.exit.drive(t, v * dt, yaw_rate * dt, view)

  def begin(self, t: float) -> None:
    """A crossing starts: the count is taken now, it is void once the lines have been gone for a while."""
    self._begin(t)

  def finish(self, exit_t: float | None) -> Lanes:
    """exit_t None: it never came out."""
    if exit_t is None:
      return Lanes(*self.at_start, [(math.nan, math.nan)] * len(AHEAD_S), math.nan, 0, 0)
    after = [colour for t, colour in self.lefts if t >= exit_t]
    return Lanes(*self.at_start, self.exit.from_left_edge(exit_t), self.yellow_at - exit_t, len(after), after.count(YELLOW))
