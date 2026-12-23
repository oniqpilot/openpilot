"""Shape an existing no-lead model stop, only under openpilot longitudinal control.

Track the median odometer position of the model's first V_STOP crossing. Near rest model speed
under-reads, so latch the target before it collapses. Above V_EARLY only add a braking candidate.
Below V_TAPER ease the e2e request toward a speed-dependent taper, subject to a constant-deceleration
distance check. BOUND is a replay criterion, not a physical guarantee with actuator lag or target drift.
Never change stop flags, MPC or cruise candidates. Leave the final stopping state to LongControl.
"""
from collections import deque
from statistics import median
import math

import numpy as np

from openpilot.oniq.long.stop_params import stop_feature_enabled

PARAM = "SmoothModelStop"

V_STOP = 0.3  # m/s; the plan's stop: where its speed first falls below this
S_MAX = 60.0  # m; a planned stop farther than this is not acted on
PERSIST = 0.5  # s of a planned stop before acting
V_LATCH = 1.5  # m/s; below this the anchored target is kept, not re-read
AIM_SHORT = 0.4  # m; aim this far before the target (the opendbc glide rolls after)
BOUND = 0.5  # m; planning margin past the anchored target
V_EARLY = 2.0  # m/s; only add braking above this speed
V_TAPER = 1.4  # m/s; only ease the model request below this speed
MAX_EXTRA = 0.015  # m/s cumulative extra speed reduction per continuous plan
MAX_RELIEF = 0.15  # m/s^2 lighter than the current model request
DISTANCE_MARGIN = 0.10  # m; keep the rest of BOUND for lag and glide
END_DECEL = 0.10  # m/s^2 the taper ends on (opendbc smooth stop then holds the car)
G_PLAN = 0.5  # 1/s; the taper's slope (0.3 m/s: 0.25 m/s^2; 1 m/s: 0.6; joins a 0.8 even deceleration at 1.4 m/s)
G_MIN, G_MAX = 0.05, 1.5  # 1/s; the slope range a short taper may use
A_EARLY_FLOOR = -1.5  # m/s^2; the lower-only part never asks for more
APPLY_JERK = 1.0  # m/s^3; above V_TAPER, toward more braking
RELEASE_JERK = 1.0  # m/s^3; toward less braking
JUMP = 0.5  # m/s^2 stronger than the first taper frame
JUMP_CLOSER = 1.5  # m; reject an abrupt shift in the filtered stop point


def model_stop_distance(position_x, velocity_x) -> float | None:
  """Distance along the plan to where its speed first falls below V_STOP, or None (no stop planned)."""
  x, v = np.asarray(position_x, float), np.asarray(velocity_x, float)
  if len(x) < 2 or len(x) != len(v) or not (np.all(np.isfinite(x)) and np.all(np.isfinite(v))):
    return None
  idx = np.flatnonzero(v < V_STOP)
  if not len(idx):
    return None
  k = idx[0]
  if k == 0:
    return 0.0
  f = (v[k - 1] - V_STOP) / max(v[k - 1] - v[k], 1e-6)
  return float(x[k - 1] + f * (x[k] - x[k - 1]))


def taper_distance(v: float, g: float) -> float:
  """Distance to rest from v under a(v) = -(END_DECEL + g v)."""
  if v <= 0.0:
    return 0.0
  return (v - (END_DECEL / g) * math.log1p(g * v / END_DECEL)) / g


def taper_gain(v: float, distance: float) -> float | None:
  """The slope g that stops from v in `distance`, or None when it would need more than G_MAX (G_MIN when even that
  stops short)."""
  if distance <= 0.0 or taper_distance(v, G_MAX) > distance:
    return None
  if taper_distance(v, G_MIN) < distance:
    return G_MIN
  lo, hi = G_MIN, G_MAX  # taper_distance falls as g grows
  for _ in range(30):
    mid = 0.5 * (lo + hi)
    if taper_distance(v, mid) > distance:
      lo = mid
    else:
      hi = mid
  return hi


def profile_distance(v: float, a_c: float) -> float:
  """Distance to rest from v: even deceleration a_c down to where the G_PLAN taper asks a_c, then the taper."""
  v_k = min(v, (a_c - END_DECEL) / G_PLAN)
  return (v * v - v_k * v_k) / (2.0 * a_c) + taper_distance(v_k, G_PLAN)


def profile_accel(v: float, distance: float) -> float | None:
  """This frame's request of the profile that stops from v in `distance`, or None when even a G_MAX taper is too long."""
  if v <= 0.0 or distance <= 0.0:
    return None
  if taper_distance(v, G_PLAN) >= distance:  # already on the taper part, or too close for the planned one
    g = taper_gain(v, distance)
    return None if g is None else -(END_DECEL + g * v)
  lo, hi = END_DECEL + 1e-4, END_DECEL + G_PLAN * v  # profile_distance falls as a_c grows; at hi it is the taper alone
  for _ in range(40):
    mid = 0.5 * (lo + hi)
    if profile_distance(v, mid) > distance:
      lo = mid
    else:
      hi = mid
  return -hi


class SmoothModelStop:
  def __init__(self, enabled: bool = True):
    self.enabled = enabled  # may change while driving; off waits until the stop being shaped is over
    self.targets: deque[float] = deque()
    self.odo = 0.0
    self.reset()

  def reset(self):
    self.a = None
    self.extra = 0.0
    self.targets.clear()
    self.target = None  # odometer position of the model's stop point
    self.stock = False  # one-way back to stock for this stop
    self.e2e_start = None  # the e2e candidate on the replacement's first frame
    self.phase = "idle"
    self.reason = ""

  @classmethod
  def create(cls, CP, params=None, settings=None) -> 'SmoothModelStop | None':
    """settings: the values plannerd follows while driving; then built even when off, so it can be turned on."""
    if not CP.openpilotLongitudinalControl:
      return None
    if settings is not None:
      return cls(settings[PARAM])
    return cls() if stop_feature_enabled(PARAM, params) else None

  def _stand_down(self, reason: str):
    """One-way back to stock until the model no longer plans this stop."""
    self.a = None
    self.stock, self.reason, self.phase, self.e2e_start = True, reason, "idle", None

  def apply(self, planner, sm, candidates, reset_state: bool):
    """The planner's candidates with the e2e one replaced (at V_TAPER and below) or one more added. Call after the stock
    candidates are built and before min()."""
    from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
    from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
    if not self.enabled and self.phase == "idle" and not self.stock:  # a stop handed back to stock stays stock to its end
      self.reset()
      return candidates
    dt = planner.dt
    v = float(sm['carState'].vEgo)
    out = planner.output_a_target
    # V_STOP is a model threshold. PID can still be driving at that speed. Carry an existing taper
    # through the stop request until LongControl has taken over, but never start one here.
    stopping = sm['controlsState'].longControlState == LongCtrlState.stopping
    if (reset_state or v <= 0. or not math.isfinite(v) or not math.isfinite(out)
        or ((v <= V_STOP or stopping) and self.phase != "taper")
        or not sm.all_checks(["carState", "modelV2", "radarState"])):
      self.reset()
      return candidates

    self.odo += v * dt
    model, radar = sm['modelV2'], sm['radarState']
    s = model_stop_distance(model.position.x, model.velocity.x)
    if s is None or s > S_MAX:
      self.reset()
      return candidates
    if radar.leadOne.present or radar.leadTwo.present or planner.fcw:
      self._stand_down("fcw" if planner.fcw else "lead")
      return candidates
    if self.stock:
      return candidates

    i_e2e = next((i for i, c in enumerate(candidates) if c[1] == LongitudinalPlanSource.e2e), None)
    if i_e2e is None or not math.isfinite(candidates[i_e2e][0]) or candidates[i_e2e][0] >= 0:
      self.reset()
      return candidates
    a_e2e = candidates[i_e2e][0]
    if self.target is None or v > V_LATCH:
      if s <= 0:
        self._stand_down("no_distance")
        return candidates
      self.targets.append(self.odo + s)
      window = max(1, math.ceil(PERSIST / dt))
      if len(self.targets) > window:
        self.targets.popleft()
      if len(self.targets) < window:
        return candidates
      target = median(self.targets)
      if self.target is not None and target < self.target - JUMP_CLOSER:
        self._stand_down("target_jump")
        return candidates
      self.target = target
    remaining = self.target - self.odo
    if v > V_EARLY:  # lower only
      want = profile_accel(v, remaining - AIM_SHORT)
      if want is None:
        want = -v * v / (2.0 * max(remaining, 0.1))
      self.a = min(max(want, A_EARLY_FLOOR, out - APPLY_JERK * dt), out + RELEASE_JERK * dt)
      lowest = min(c[0] for c in candidates)
      self.a = max(self.a, lowest - 0.05, lowest - max(0., MAX_EXTRA - self.extra) / dt)
      self.extra += max(0., lowest - self.a) * dt
      self.phase, self.reason = "early", "early"
      return candidates + [(self.a, LongitudinalPlanSource.e2e, False)]

    if v > V_TAPER:
      self.phase, self.a = "coast", None
      return candidates
    a_rail = -v * v / (2.0 * max(remaining + DISTANCE_MARGIN, 0.05))
    want = min(-(END_DECEL + G_PLAN * v), a_rail)
    if remaining <= 0 or a_rail < a_e2e:
      self._stand_down("too_close")
      return candidates
    if self.e2e_start is None:
      self.e2e_start = a_e2e
    if a_e2e < self.e2e_start - JUMP or (self.a is not None and a_e2e < self.a - JUMP):
      self._stand_down("e2e_more")
      return candidates
    if stopping:
      # LongControl now ramps from its last PID output. Ease the plan back to raw e2e.
      want = min(want, out - APPLY_JERK * dt)
      if want <= a_e2e:
        self.reset()
        return candidates
    self.a = max(a_e2e, min(want, out + RELEASE_JERK * dt, a_e2e + MAX_RELIEF))
    self.phase, self.reason = "taper", "taper"
    shaped = list(candidates)
    shaped[i_e2e] = (self.a, candidates[i_e2e][1], candidates[i_e2e][2])
    return shaped
