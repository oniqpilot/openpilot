"""What wants a turn lamp while driving, one model frame at a time (blinkerd). The lamp itself is decided by card's owner
(drive.py), which also yields to the driver's lever and stops on any bus fault: a trigger only says "this side, for this
reason, now".

The request interface for every feature (user decision D3 2026-12-18, PM addendum 1): a `Source` in SOURCES, keyed by its
reason code, reads the frame (`Frame`) and returns the side it wants this frame (LEFT, RIGHT or NONE). `Hold` turns that
raw answer into a want: on after the same side for `on_s`, kept until it has been something else for `off_s`. blinkerd
publishes every held want in oniqBlinker.wants; the owner lights a side only when all wants agree on it. A later feature
(ATC, overtake, system-initiated lane change: reason codes atc, overtake, autoLaneChange are reserved in custom.capnp)
adds its own Source here with its own Params toggle; nothing else changes.

Every source is gated on carControl.enabled: the lamp tells others what openpilot is about to do (enabled, not
latActive: latActive drops at standstill, and a turn lamp should stay on while waiting to turn).

  laneChange  modelV2.meta.laneChangeState laneChangeStarting, its direction, or a request that waits for its gap
              (oniqLaneGate.waitSide, OniqLaneChangeWait). In stock v1.0 a change starts only from the
              driver's own blinker, so the lamp is already the driver's when this fires and the owner yields to it (the
              lever was used); it adds a lamp only after a one-touch runs out mid-change, and is the hook for a
              system-initiated change later.
  turn        modelV2.meta.desirePrediction turnLeft / turnRight (the first two horizons) above TURN_ON, below
              TURN_MAX_MS.
  avoid       the planned path at 2 s against the lane centre (both inner lines confident, a sane lane width) beyond
              AVOID_ON_M, above AVOID_MIN_MS, outside a lane change or a predicted turn: the stock model steering around a
              parked car inside the lane.
  navi        oniqNavi.nextTurn (navid; Params OniqNavi) within max(NAVI_MIN_M, vEgo * NAVI_LEAD_S), capped at NAVI_MAX_M,
              until just past the turn point.
"""
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from openpilot.cereal import custom, log
from openpilot.selfdrive.modeld.constants import ModelConstants

NONE, LEFT, RIGHT = 0, 1, 2
Reason = custom.OniqBlinker.Reason

DT_MDL = 0.05
LANE_CHANGE_STARTING = log.LaneChangeState.laneChangeStarting
DIRECTIONS = {log.LaneChangeDirection.left: LEFT, log.LaneChangeDirection.right: RIGHT}

TURN_ON = 0.8          # desirePrediction probability, held 1 s: the 12-17/12-18 sweep (report §4; 0.5 / 0.5 s fired 3x as often)
TURN_MAX_MS = 50 / 3.6
TURN_HORIZONS = (0, 1)
AVOID_ON_M = 0.5       # m off the lane centre at 2 s; the 12-17/12-18 drives: |offset| p99 0.37 m, no episode at 0.5 (report §4)
AVOID_T = 2.0          # s along the plan
AVOID_MIN_MS = 15 / 3.6
LINE_PROB_MIN = 0.7
LANE_WIDTH = (2.5, 4.5)
NAVI_MIN_M, NAVI_MAX_M, NAVI_LEAD_S = 40.0, 200.0, 7.0
NAVI_PAST_M = -5.0     # nextTurn distance goes a little negative just after the point

T_IDXS = np.array(ModelConstants.T_IDXS)


class LaneChangeMeta(Protocol):
  @property
  def laneChangeDirection(self) -> "EnumValue": ...

  @property
  def laneChangeState(self) -> "EnumValue": ...


class EnumValue(Protocol):
  @property
  def raw(self) -> int: ...


class ModelFrame(Protocol):
  @property
  def meta(self) -> LaneChangeMeta: ...


@dataclass
class Frame:
  """What the sources read, taken from one model frame and the newest carState / carControl / oniqNavi."""
  model: ModelFrame | None  # navigation-only replay has no model
  v_ego: float
  engaged: bool
  navi: object | None = None  # oniqNavi, None when navid is not running or its message is stale
  wait_side: int | None = NONE  # oniqLaneGate.waitSide, None when stale


def changing(f: Frame) -> bool:
  return f.model is not None and f.model.meta.laneChangeState.raw == LANE_CHANGE_STARTING


def lane_change(f: Frame) -> int:
  if f.model is None:
    return NONE
  return DIRECTIONS.get(f.model.meta.laneChangeDirection.raw, NONE) if changing(f) else f.wait_side or NONE


def turn_probs(model) -> tuple[float, float]:
  dp = list(model.meta.desirePrediction)
  n = ModelConstants.DESIRE_LEN  # 8 per horizon (7 Desire enumerants and a pad)
  if len(dp) < n * (max(TURN_HORIZONS) + 1):
    return math.nan, math.nan
  left = max(dp[h * n + log.Desire.turnLeft] for h in TURN_HORIZONS)
  right = max(dp[h * n + log.Desire.turnRight] for h in TURN_HORIZONS)
  return float(left), float(right)


def turn(f: Frame) -> int:
  if f.model is None or f.v_ego > TURN_MAX_MS:
    return NONE
  left, right = turn_probs(f.model)
  if left >= TURN_ON and left > right:
    return LEFT
  if right >= TURN_ON and right > left:
    return RIGHT
  return NONE


def avoid_offset(model) -> float:
  """planned path minus the lane centre at AVOID_T, + right (modelV2 y), or nan without two confident inner lines"""
  try:
    px, py = np.asarray(model.position.x, dtype=float), np.asarray(model.position.y, dtype=float)
    lines, probs = model.laneLines, list(model.laneLineProbs)
    if len(px) != len(T_IDXS) or len(py) != len(T_IDXS) or len(lines) != 4 or len(probs) != 4:
      return math.nan
    if min(probs[1], probs[2]) < LINE_PROB_MIN:
      return math.nan
    x = float(np.interp(AVOID_T, T_IDXS, px))
    y = float(np.interp(AVOID_T, T_IDXS, py))
    left = float(np.interp(x, np.asarray(lines[1].x, dtype=float), np.asarray(lines[1].y, dtype=float)))
    right = float(np.interp(x, np.asarray(lines[2].x, dtype=float), np.asarray(lines[2].y, dtype=float)))
  except (AttributeError, TypeError, ValueError):
    return math.nan
  if not (LANE_WIDTH[0] <= right - left <= LANE_WIDTH[1]) or not math.isfinite(y):
    return math.nan
  return y - (left + right) / 2


def avoid(f: Frame) -> int:
  if f.v_ego < AVOID_MIN_MS or lane_change(f) != NONE or turn(f) != NONE:
    return NONE
  off = avoid_offset(f.model)
  if not math.isfinite(off) or abs(off) < AVOID_ON_M:
    return NONE
  return RIGHT if off > 0 else LEFT


def navi_distance(navi) -> tuple[int, float]:
  if navi is None or not navi.nextTurn.valid:
    return NONE, math.nan
  side = LEFT if navi.nextTurn.direction.raw == custom.OniqNavi.Direction.left else RIGHT
  return side, float(navi.nextTurn.distance)


def navi(f: Frame) -> int:
  side, dist = navi_distance(f.navi)
  if side == NONE:
    return NONE
  lead = min(max(NAVI_MIN_M, f.v_ego * NAVI_LEAD_S), NAVI_MAX_M)
  return side if NAVI_PAST_M <= dist <= lead else NONE


@dataclass(frozen=True)
class Source:
  reason: int          # custom.OniqBlinker.Reason
  param: str           # Params bool that switches it on (default off)
  read: Callable[[Frame], int]
  on_s: float          # the same side this long before it is wanted
  off_s: float         # kept this long after the raw answer changes


SOURCES = (
  Source(Reason.laneChange, "OniqBlinkerLaneChange", lane_change, 0.0, 0.5),
  Source(Reason.turn, "OniqBlinkerTurn", turn, 1.0, 1.0),
  Source(Reason.avoid, "OniqBlinkerAvoid", avoid, 0.5, 1.0),
  Source(Reason.navi, "OniqBlinkerNavi", navi, 0.0, 0.5),
)


class Hold:
  """raw side per frame -> wanted side: on after `on_s` of one side, off after `off_s` of anything else"""

  def __init__(self, on_s: float, off_s: float):
    self.on_frames, self.off_frames = round(on_s / DT_MDL), round(off_s / DT_MDL)
    self.side, self.candidate, self.count, self.away = NONE, NONE, 0, 0

  def update(self, raw: int) -> int:
    if raw != NONE and raw == self.candidate:
      self.count += 1
    else:
      self.candidate, self.count = raw, (1 if raw != NONE else 0)
    if self.side != NONE and raw != self.side:
      self.away += 1
      if self.away > self.off_frames:
        self.side, self.away = NONE, 0
    else:
      self.away = 0
    if self.side == NONE and raw != NONE and self.count > self.on_frames:
      self.side = raw
    return self.side

  def reset(self) -> None:
    self.side, self.candidate, self.count, self.away = NONE, NONE, 0, 0


class Triggers:
  """the enabled sources and their holds; step() -> [(side, reason)] wanted this frame"""

  def __init__(self, enabled: set[int]):
    self.enabled = enabled
    self.holds = {s.reason: Hold(s.on_s, s.off_s) for s in SOURCES}
    self.waited = False  # the lane change want is a kept request's, not a running change's

  def step(self, f: Frame) -> list[tuple[int, int]]:
    out = []
    for s in SOURCES:
      hold = self.holds[s.reason]
      if s.reason not in self.enabled or not f.engaged:
        hold.reset()
        continue
      raw = s.read(f)
      if s.reason == Reason.laneChange:
        if raw != NONE:
          self.waited = not changing(f)
        elif self.waited and f.wait_side == NONE:
          hold.reset()  # that request is over, and card must not take its lamp any more; a stale gate says nothing
      side = hold.update(raw)
      if side != NONE:
        out.append((side, s.reason))
    return out
