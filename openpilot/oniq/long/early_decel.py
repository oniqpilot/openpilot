"""Early lead decel (oniq): with a radar-matched lead the car is closing on, start a light, even deceleration early
instead of the stock planner's late, firm one. One more planner candidate, lower only.

What stock 1.0 does (closed-loop scenarios through the long MPC, smooth-stop-v2 report): with a stopped car 150 m ahead at
50 km/h it first accelerates toward the set speed (up to +0.6 m/s^2), starts braking at a time-to-collision of about 7 s
and peaks at 1.7 m/s^2 (60 km/h, 200 m: 1.9). On the 12-18 / 12-19 alpha-long drives the same shape shows: about
-0.6 m/s^2 at TTC 8-20 s, then -1.5 at TTC 3-5 s. The driver (12-19 gold drive) brakes about -0.4 from TTC 20 s down.

The candidate is the constant deceleration that brings the closing speed down to HANDOFF_CLOSING by the time the gap is
the stock MPC's own following distance (STOP_DISTANCE + t_follow * vLead) plus HANDOFF_GAP:
    a = -(closing^2 - HANDOFF_CLOSING^2) / (2 * (dRel - d_follow - HANDOFF_GAP))
Started early, a constant deceleration does not grow (the stock plan's late peak is what it removes); the last
HANDOFF_CLOSING of closing speed is left to the stock planner, which ends a stop lightly (about -0.3 at 0.3 m/s), so the
stop end that smooth stop shapes is unchanged. Bounded to [A_FLOOR, 0] (more than A_FLOOR is the stock planner's to
ask for), moved down at most EASE_JERK while the plan still accelerates and APPLY_JERK when braking, released at the
stock cruise jerk. It starts from this frame's lowest stock candidate or the goal, whichever is lighter (no step, and never
a deeper request inherited from an earlier plan), and while stock is lower anyway it does not stay below the goal.

Lower only: min() over the candidates, so on the frame it runs the plan is never above stock's and never a stop request.
Across frames the lowered output feeds the planner's state, so the stock candidates can plan more later than they would
have; a gap and a TTC that are never smaller were checked in closed loop (approach_sim.py, the report's approach section),
not proven.

Acts only on a lead the radar matched (radarState.leadOne.radar), seen for PERSIST s of engaged frames without a jump
in distance, closing faster than HANDOFF_CLOSING, within MAX_DISTANCE and within ACT_TIME of the target gap; a
vision-only lead is stock's alone (a far vision lead is where a phantom would come from).
Param `EarlyLeadDecel` (BOOL, default 1), followed while driving (oniq/long/live.py), and only with openpilot
longitudinal. Turned off while acting it releases as if the lead were gone; turned on it starts with a new PERSIST.
"""
import math

import numpy as np

from openpilot.oniq.long.stop_params import stop_feature_enabled

PARAM = "EarlyLeadDecel"

STOP_DISTANCE = 6.0  # m, long_mpc.STOP_DISTANCE (the MPC's gap to a stopped lead)
HANDOFF_CLOSING = 2.0  # m/s of closing speed left for the stock planner to finish
HANDOFF_GAP = 4.0  # m beyond the MPC's following distance where that hand-over is aimed
A_FLOOR = -1.0  # m/s^2; never asks for more than this (stock asks for more when it must)
APPLY_JERK = 0.5  # m/s^3; most braking added per second
EASE_JERK = 1.0  # m/s^3; while the plan still accelerates, how fast that acceleration is taken away
MAX_DISTANCE = 150.0  # m; radar lead farther than this is ignored
ACT_TIME = 15.0  # s; (dRel - target gap) / closing above this: too early to act
PERSIST = 0.5  # s of a steady radar lead before acting
JUMP = 5.0  # m; a dRel change bigger than this in one frame is a new lead (persistence restarts)


def t_follow(personality) -> float:
  from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import get_T_FOLLOW
  return get_T_FOLLOW(personality)


def target(d_rel: float, v_lead: float, closing: float, follow: float) -> float | None:
  """The early deceleration (<= 0) for this lead, or None when it does not act."""
  room = d_rel - (STOP_DISTANCE + follow * max(v_lead, 0.0)) - HANDOFF_GAP
  if closing <= HANDOFF_CLOSING or room <= 1.0 or d_rel > MAX_DISTANCE:
    return None
  if room / closing > ACT_TIME:
    return None
  return max(A_FLOOR, -(closing ** 2 - HANDOFF_CLOSING ** 2) / (2.0 * room))


class EarlyLeadDecel:
  def __init__(self, enabled: bool = True):
    self.enabled = enabled
    self.seen = 0.0  # s the current radar lead has been steady
    self.last_d = math.nan
    self.a = 0.0  # the candidate's output (jerk-limited state)
    self.holding = False  # the candidate is in the plan (acting, or releasing)
    self.last = {}

  @classmethod
  def create(cls, CP, params=None, settings=None) -> 'EarlyLeadDecel | None':
    """settings: the values plannerd follows while driving; then built even when off, so it can be turned on."""
    if not CP.openpilotLongitudinalControl:
      return None
    if settings is not None:
      return cls(settings[PARAM])
    return cls() if stop_feature_enabled(PARAM, params) else None

  def _radar_lead(self, lead, dt: float):
    ok = bool(lead.present) and bool(lead.radar) and all(math.isfinite(x) for x in (lead.dRel, lead.vLead, lead.vRel))
    if not ok or (math.isfinite(self.last_d) and abs(lead.dRel - self.last_d) > JUMP):
      self.seen = 0.0
    else:
      self.seen += dt
    self.last_d = lead.dRel if ok else math.nan
    return ok and self.seen >= PERSIST

  def apply(self, planner, sm, candidates, reset_state: bool):
    """The planner's candidates, with this one added while it acts or releases. planner.a_cruise is this frame's."""
    from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
    from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS
    dt = planner.dt
    lead = sm['radarState'].leadOne
    if reset_state or not self.enabled:  # longitudinal off (e.g. gas override) or turned off: persistence restarts once it is back on
      self.seen, self.last_d = 0.0, math.nan
      steady = False
    else:
      steady = self._radar_lead(lead, dt)
    goal = None
    if steady:
      goal = target(lead.dRel, lead.vLead, -lead.vRel, t_follow(sm['selfdriveState'].personality))
    lowest = min(a for a, _, _ in candidates)
    j_release = float(np.interp(sm['carState'].vEgo, J_CRUISE_BP, J_CRUISE_VALS))
    if goal is not None:
      if not self.holding or lowest <= self.a < goal:
        # Never inherit an overridden plan. While stock brakes harder we can also unwind stale braking
        # immediately without changing the winning candidate. The goal already includes A_FLOOR.
        self.a = max(lowest, goal)
      apply_jerk = EASE_JERK if self.a > 0.0 else APPLY_JERK
      self.a = min(self.a + j_release * dt, max(goal, self.a - apply_jerk * dt))
      self.holding = True
    elif self.holding and not reset_state:
      self.a += j_release * dt  # release at the cruise jerk
      self.holding = self.a < lowest  # dropped once it is no longer below every other candidate (no step)
    else:
      self.holding = False
    self.last = {'goal': goal, 'a': self.a if self.holding else None, 'steady': steady}
    if self.holding:
      return candidates + [(self.a, LongitudinalPlanSource.lead0, False)]
    return candidates
