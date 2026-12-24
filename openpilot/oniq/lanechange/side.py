"""Is the lane beside us clear? The one answer every lane-change start asks (lever or torque).

2026-12-24: 1.0.26 could start toward a car, because it never read the corner radar, took missing data for an empty lane,
and forgot a car once no sensor saw it. A start needs `blocked()` to be None:
  - the blind-spot bit, a corner-radar object, a front-radar point or a model lead in that lane blocks it;
  - side data that is missing or old blocks it. Silence is not an empty lane;
  - what was last seen keeps blocking until we know it has gone: that same car seen driving off ahead, or falling behind for
    long enough. Nothing measures distance behind us, so something that just stops being seen blocks for VANISH_HOLD, and
    longer when its last place and speed say that it can still be beside us. The driver has to ask again after that
    (lever.py). It never starts a change by itself.

Distances: x ahead of the radar, y from our centre outward to the side asked about, v_rel positive when it drives away.
Compared with CarrotPilot a8506841a side_state.py: the same sources, but an object alongside (x = 0) counts, missing data
blocks, an unseen neighbour is held for 4 s instead of 2, and the gap ahead is 0.6 s instead of 0.3.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

import numpy as np

from openpilot.oniq.lanechange.corner import SLOTS

CAMERA_TO_RADAR = 1.52  # m, radard.RADAR_TO_CAMERA
DATA_FRESH_NS = 150_000_000   # five corner-radar periods, three front-radar ones

MISSING, BLINDSPOT, VEHICLE, STANDING = "missing", "blindspot", "vehicle", "standing"

VANISH_HOLD = 4.0   # s; a car went unseen for 3.4 s between the blind-spot bit and the corner radar (2026-12-23 14:30:39)
# A car level with our front doors is in no sensor's view: 5.5 s at 50 km/h, until we had slowed down enough for it to come out
# ahead again (2026-12-24 11:16:53). So it is followed on its last speed against our own. The error of that, front-radar tracks
# in the next lanes, 80 %: 1.4 m after 2 s, 4.4 after 4, 8.6 after 6, 19 after 10. By UNSEEN_MAX it says nothing any more.
UNSEEN_MAX = 10.0   # s
UNSEEN_ERROR = (1.0, 0.5, 0.15)  # m, m/s, m/s^2
LEFT_HOLD = 0.3     # s after it was seen driving off ahead
LEAVING = 0.5       # m/s; a farther reading alone can be the other radar on the same car
MISSING_HOLD = 1.0  # s after the data came back
FALLING_BACK = -2.0  # m/s; from here on we know it ends up behind us
CLEAR_BEHIND = 12.0  # m; the length of a bus
SAME_OBJECT = 0.35  # s between two sightings read as one object
SAME_X, SAME_Y, SAME_V = 3.0, 1.5, 3.0  # m, m, m/s off its course; the two radars differ by up to 2.4 m on one car
FOLLOW_X, FOLLOW_Y, FOLLOW_V = 1.0, 0.5, 1.0  # m, m, m/s off its course, one radar on one car
AHEAD_NS = 1_000_000_000  # so long in our lane that it cannot be at an angle any more: 20 degrees at 40 km/h is 3.8 m to the side
AHEAD_X, AHEAD_Y = 4.0, 0.5  # m, m between a radar return and the model's lead when it comes from the middle of that vehicle, not from its side
HALF_WIDTH = 1.25   # m; a bus. A return says nothing about how wide the vehicle is
CAR_LENGTH = 5.0    # m; a return this far ahead of a car's back end is that car, no other one fits there
ALONGSIDE = 1.5     # m ahead: up to here a moving return on the line itself is a car beside us, not the one ahead of us
UNSETTLED_X = 1.5   # m; the speed of a car just coming out from alongside jumps, 1.4 to 6.2 m/s in one list (2026-12-20 13:49:11)

LINE_PROB = 0.5
LINE_MEMORY = 2.0   # s a faded line is still trusted
LINE_DEFAULT = 1.4  # m, no line at all: rather too near than too far
LANE_WIDTH = 3.6
STANDING_FAR = 12.0  # m; a standing return beyond this is often a pole or a rail on a bend
EDGE_STD = 0.6      # a road edge surer than this tells a guard rail from a parked car


def fresh_radar(radar, valid: bool, age_ns: int):
  """radarTracks when it can be trusted, else None"""
  errors = radar.errors
  ok = valid and 0 <= age_ns <= DATA_FRESH_NS and not (errors.canError or errors.radarFault or errors.wrongConfig)
  return radar if ok else None


def fresh_corner(side, valid: bool, now_ns: int):
  """oniqSide when every one of its slots is recent and readable, else None"""
  if not valid or not 0 < side.sampleNs <= now_ns <= side.sampleNs + DATA_FRESH_NS or len(side.objects) > SLOTS:
    return None
  return side if all(np.isfinite((o.x, o.y, o.vRel)).all() for o in side.objects) else None


def unsafe_gap(d: float, v_rel: float, v_ego: float) -> bool:
  """Too near now, or soon. CarrotPilot's rule with twice its time gap ahead: 0.3 s let us in 6 m behind a car at our own
  49 km/h (2026-12-22 16:32:55)."""
  if not all(map(np.isfinite, (d, v_rel, v_ego))) or not -5 <= d < 160:
    return False
  if d <= 5:
    return True
  min_gap = max(6., min(12., 0.60 * v_ego))
  if v_rel < -0.5:
    ttc = np.interp(v_ego, [0., 15., 30.], [2., 3., 3.5])
    return bool(d / -v_rel < ttc or d + 1.5 * v_rel < min_gap)
  return d < min_gap and v_rel < 1.


@dataclass
class Lane:
  """The borders of the lane beside us. A line that fades keeps its last good shape for LINE_MEMORY."""
  left: bool
  _lines: dict[int, tuple[int, np.ndarray, np.ndarray]] = field(default_factory=dict)
  _edge: tuple[np.ndarray, np.ndarray] | None = None
  _model_ns: int = 0

  def _line(self, idx: int, now_ns: int, x: float) -> float | None:
    seen = self._lines.get(idx)
    if seen is None or not 0 <= now_ns - seen[0] <= LINE_MEMORY * 1e9:
      return None
    return float(np.interp(x, seen[1], seen[2]))

  def update(self, model, now_ns: int) -> None:
    self._edge = None
    if model is None:
      return
    self._model_ns = now_ns
    out = -1 if self.left else 1
    if len(model.laneLines) == 4 and len(model.laneLineProbs) == 4:
      for idx in ((1, 0) if self.left else (2, 3)):
        line = model.laneLines[idx]
        if model.laneLineProbs[idx] > LINE_PROB and len(getattr(line, "x", ())) == len(line.y) > 1:
          x, y = np.asarray(line.x, float), out * np.asarray(line.y, float)
          if np.isfinite(x).all() and np.isfinite(y).all() and (np.diff(x) > 0).all():
            self._lines[idx] = (now_ns, x, y)
    side = 0 if self.left else 1
    stds = getattr(model, "roadEdgeStds", ())
    if len(stds) == 2 and stds[side] < EDGE_STD:
      edge = model.roadEdges[side]
      x, y = np.asarray(getattr(edge, "x", ()), float), out * np.asarray(edge.y, float)
      if len(x) == len(y) > 1 and np.isfinite(x).all() and np.isfinite(y).all():
        self._edge = (x, y)

  def out_of(self, x: float, y: float, now_ns: int) -> bool:
    """Is a vehicle centred here wholly on our side of the line at its own distance? Only a line in this very model can tell."""
    inner = 1 if self.left else 2
    seen_now = inner in self._lines and self._lines[inner][0] == self._model_ns == now_ns
    near = self._line(inner, now_ns, x + CAMERA_TO_RADAR) if seen_now else None
    return near is not None and y + HALF_WIDTH < near

  def holds(self, x: float, y: float, standing: bool, now_ns: int) -> bool:
    at = x + CAMERA_TO_RADAR
    inner, outer = (1, 0) if self.left else (2, 3)
    near = self._line(inner, now_ns, at)
    if near is None:
      near = LINE_DEFAULT
    far = self._line(outer, now_ns, at)
    if far is None or far < near + 2.5:
      far = near + LANE_WIDTH
    if not standing:
      return near + 0.2 < y < far + 0.2
    # standing returns also come from rails and poles: well inside the lane only, not on the road edge, and far ones only
    # between two lines the model sees right now
    if x > STANDING_FAR and any(i not in self._lines or self._lines[i][0] != self._model_ns for i in (inner, outer)):
      return False
    if self._edge is not None and y > np.interp(at, *self._edge) - 0.4:
      return False
    return near + 0.5 < y < far - 0.3

  def on_line(self, x: float, y: float, now_ns: int) -> bool:
    """Level with us and just over our line: too near the line for holds(). Nearer than the line it can be a car behind us in
    our own lane, which the corner radar also puts at x=0."""
    near = self._line(1 if self.left else 2, now_ns, x + CAMERA_TO_RADAR)
    return x <= ALONGSIDE and 0 < y - (LINE_DEFAULT if near is None else near) <= 0.2


@dataclass
class Sighting:
  """Something in the lane that may still be there. Without a position: the blind-spot bit."""
  ns: int
  x: float | None = None
  y: float = 0.
  v_rel: float = 0.
  v_ego: float = 0.
  driven: float = 0.  # m, our own way until then
  on_line: bool = False
  later: Sighting | None = None  # where it was last seen on our side of the line; what it blocks does not change by that
  ahead_ns: int | None = None  # since when that has been all in our lane

  @property
  def falling_back(self) -> bool:
    return self.x is not None and self.v_rel <= FALLING_BACK

  def place(self, now_ns: int, driven: float) -> tuple[float, float]:
    """The rearmost and foremost x it can be at now, if it more or less kept its speed. Our own braking brings it back."""
    dt = (now_ns - self.ns) * 1e-9
    x = self.x + (self.v_ego + self.v_rel) * dt - (driven - self.driven)
    error = UNSEEN_ERROR[0] + UNSEEN_ERROR[1] * dt + UNSEEN_ERROR[2] * dt * dt
    return x - error, x + error

  def blocks(self, now_ns: int, driven: float) -> bool:
    """Can it still be beside us?"""
    dt = (now_ns - self.ns) * 1e-9
    if dt <= VANISH_HOLD and not self.falling_back:
      return True
    if self.x is None or dt > UNSEEN_MAX:
      return False
    hindmost, foremost = self.place(now_ns, driven)
    return foremost >= -CLEAR_BEHIND and (self.falling_back or hindmost <= CAR_LENGTH)

  def is_now(self, x: float, y: float, v_rel: float, now_ns: int) -> bool:
    """Is this what we see now at x? Only then does the way it goes tell us about this one."""
    dt = (now_ns - self.ns) * 1e-9
    if not 0 <= dt <= SAME_OBJECT:
      return False
    if self.x is None:
      return False  # the bit does not say where: a car seen now may be another one than the one still beside us
    if self.x > UNSETTLED_X and abs(v_rel - self.v_rel) > SAME_V:
      return False
    return -CAR_LENGTH <= x - self.x - self.v_rel * dt <= SAME_X and abs(y - self.y) <= SAME_Y

  def continues_at(self, x: float, y: float, v_rel: float, now_ns: int) -> bool:
    """Is this, for certain, what we see now at x? Place and speed both have to fit."""
    dt = (now_ns - self.ns) * 1e-9
    return (self.x is not None and 0 <= dt <= SAME_OBJECT and x > UNSETTLED_X and abs(v_rel - self.v_rel) <= FOLLOW_V
            and abs(x - self.x - self.v_rel * dt) <= FOLLOW_X and abs(y - self.y) <= FOLLOW_Y)


class SideWatch:
  """What we know about the lane on one side."""

  def __init__(self, left: bool):
    self.lane = Lane(left)
    self.left = left
    self._until_ns = 0
    self._why = ""
    self._unexplained: list[Sighting] = []  # last sightings of what we did not see leave, while it can be beside us
    self._lost_ns = 0  # when the last one stopped counting
    self._driven = 0.
    self._now_ns = 0

  def _hold(self, now_ns: int, seconds: float, why: str) -> None:
    until = now_ns + round(seconds * 1e9)
    if until >= self._until_ns:
      self._until_ns, self._why = until, why

  def update(self, now_ns: int, v_ego: float, blindspot: bool, missing: bool, objects: Iterable[tuple[float, float, float, bool]],
             new_model: bool = True) -> None:
    last_ns = self._now_ns or now_ns
    self._now_ns = now_ns
    if np.isfinite(v_ego):
      self._driven += v_ego * max(0, now_ns - last_ns) * 1e-9
    seen = [Sighting(now_ns)] if blindspot else []
    back, standing_back = 0.0, True  # s until everything falling back is behind us
    over_line: list[tuple[float, float, float, bool]] = []
    for x, y, v_rel, vision in objects:
      standing = abs(v_ego + v_rel) < 1.5 and not vision  # the model reports vehicles only
      on_line = False
      if self.lane.holds(x, y, standing, now_ns):
        known = [s for s in self._unexplained if s.is_now(x, y, v_rel, now_ns)]
      elif on_line := not standing and not vision and self.lane.on_line(x, y, now_ns):
        # it adds to what we remember in that lane and never stands for it: that can be another car
        known = [s for s in self._unexplained if s.on_line and s.is_now(x, y, v_rel, now_ns)]
      else:
        if not standing:
          over_line.append((x, y, v_rel, vision))
        continue
      self._unexplained = [s for s in self._unexplained if s not in known]
      if not unsafe_gap(x, v_rel, v_ego):
        if not known:
          continue
        if v_rel > LEAVING or not unsafe_gap(x - SAME_X, v_rel, v_ego):
          self._hold(now_ns, LEFT_HOLD, VEHICLE)
        else:  # still that car, not on its way out, and the other radar may have it too near
          seen.append(Sighting(now_ns, x, y, v_rel, v_ego, self._driven, on_line))
      else:
        if v_rel <= FALLING_BACK:
          back = max(back, min((max(x, 0.) + CLEAR_BEHIND) / -v_rel, VANISH_HOLD))
          standing_back &= standing
        if v_rel > FALLING_BACK or not standing:
          seen.append(Sighting(now_ns, x, y, v_rel, v_ego, self._driven, on_line))
    if new_model:
      self._forget_ahead(now_ns, over_line)
    if back:
      self._hold(now_ns, back, STANDING if standing_back else VEHICLE)
    if missing:
      self._hold(now_ns, MISSING_HOLD, MISSING)
    if blindspot:
      self._unexplained = [s for s in self._unexplained if s.x is not None]
    over = [s for s in self._unexplained if not s.blocks(now_ns, self._driven)]
    if any(not s.falling_back or now_ns - s.ns > UNSEEN_MAX * 1e9 for s in over):
      self._lost_ns = last_ns
    self._unexplained = [s for s in self._unexplained if s not in over] + seen

  def _forget_ahead(self, now_ns: int, over_line: list[tuple[float, float, float, bool]]) -> None:
    """Forget a car we remember in that lane when it is now the one ahead of us in ours: a radar saw it all the way there, and
    then for AHEAD_NS all on our side of the line in every model frame, where the model has the middle of a vehicle too
    (2026-12-24 12:11:08: we had moved in behind it, and could not go on to the next lane for 10 s)."""
    leads = [(x, y) for x, y, _, vision in over_line if vision]
    for s in list(self._unexplained):
      found = [Sighting(now_ns, x, y, v_rel) for x, y, v_rel, vision in over_line
               if not vision and (s.later or s).continues_at(x, y, v_rel, now_ns)]
      if not found:
        continue
      if all(self.lane.out_of(f.x, f.y, now_ns) and any(abs(x - f.x) <= AHEAD_X and abs(y - f.y) <= AHEAD_Y for x, y in leads)
             for f in found):
        s.ahead_ns = s.ahead_ns or now_ns
      else:
        s.ahead_ns = None
      s.later = min(found, key=lambda f: abs(f.x - (s.later or s).x))
      if s.ahead_ns is not None and now_ns - s.ahead_ns >= AHEAD_NS:
        self._unexplained.remove(s)

  def blocked(self, now_ns: int) -> str | None:
    """Why a change may not start now, None when the lane is clear."""
    held = [s for s in self._unexplained if s.blocks(now_ns, self._driven)]
    if held:
      return BLINDSPOT if any(s.x is None for s in held) else VEHICLE
    return self._why if now_ns <= self._until_ns else None

  def lost_since(self, ns: int) -> bool:
    """Since then something was last seen without our seeing where it went: time alone must not start a waiting change."""
    return bool(self._unexplained) or 0 < ns <= self._lost_ns


class SideGate:
  """Both sides, fed from the messages modeld already has. `required`: this car has the corner radar and the blind-spot
  sensor, so their silence blocks. On other cars only what is there can block."""

  def __init__(self, required: bool, has_blindspot: bool = True):
    self.required = required
    self.has_blindspot = has_blindspot
    self.sides = (SideWatch(True), SideWatch(False))
    self._model = None

  def __getitem__(self, left: bool) -> SideWatch:
    return self.sides[0 if left else 1]

  def update(self, now_ns: int, cs, *, model=None, radar=None, corner=None, carstate_valid: bool = True) -> None:
    v_ego = float(cs.vEgo)
    missing = not np.isfinite(v_ego) or (self.required and (
      radar is None or corner is None or not carstate_valid or not self.has_blindspot))
    objects = [(p.dRel, p.yRel, p.vRel, False) for p in radar.points] if radar is not None else []
    if corner is not None:
      objects += [(o.x, o.y, o.vRel, False) for o in corner.objects]
    if model is not None:
      objects += [(lead.x[0] - CAMERA_TO_RADAR, -lead.y[0], lead.v[0] - v_ego, True) for lead in getattr(model, "leadsV3", ())
                  if lead.prob > 0.5 and len(lead.x) and len(lead.y) and len(lead.v)]
    new_model, self._model = model is not None and model is not self._model, model  # modeld asks twice a frame, first with the last model
    for side, blindspot in zip(self.sides, (cs.leftBlindspot, cs.rightBlindspot), strict=True):
      side.lane.update(model, now_ns)
      sign = 1. if side.left else -1.
      side.update(now_ns, v_ego, bool(blindspot), missing, [(x, sign * y, v, vision) for x, y, v, vision in objects], new_model)
