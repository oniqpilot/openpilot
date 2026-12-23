"""Shorter stopped gap behind a radar lead, first approach only.

The planner stops where the first of two things stops it: the long MPC (STOP_DISTANCE 6 m) or the driving model, whose
own stop behind a car lands at a similar range and whose shouldStop latches every lead stop. Shortening one alone leaves
the other in charge, so while this acts both answer to the same number:
- the MPC's lead obstacle moves ahead by `offset` (its comfort distance and its soft limit shift together);
- the model's stop is handed to the lead MPC, as CarrotPilot's `acc` mode does with a lead, but only while the model's
  stop point is one the lead explains.
Acts only for a steady radar lead at rest (or nearly), and only while the car still rolls: `offset` never grows below
MIN_SPEED, so a car at rest never starts a second approach. A moving lead has offset 0 and the plan is the base plan.
"""
import math

import numpy as np

MPC_GAP = 6.0  # m, long_mpc.STOP_DISTANCE
MPC_ROOM = 1.0  # m; the MPC aims this far inside the target, so its time headway does not end the approach early
MIN_SPEED = 0.6  # m/s; below this the offset is never raised
MAX_RANGE = 25.0  # m
LEAD_SPEED = [0.4, 1.2]  # m/s; full offset below, none above
RISE, FALL = 2.0, 3.0  # m/s; how fast the offset comes and goes
VISION_SHORT = 1.0  # m; the camera putting the lead this much nearer than radar: radar may see an axle, not the bumper
PERSIST = 0.3  # s of one steady radar lead
JUMP = 0.6  # m from the extrapolated range: a new object
STOP_LAG = 0.5  # s; request to brake, for the stop profile
PROFILE_ON = 0.12  # m/s^2; coast until the stop at the target needs this much
PROFILE_MAX = 1.0  # m/s^2
MODEL_GAP = 7.0  # m; a model stop point farther than this before the lead is for something else
MODEL_JUMP = 1.5  # m; the model's stop point moving this much nearer than before is something else
MODEL_HARD = 0.6, 0.9  # m/s^2, 1/s; model braking beyond this line is not its usual lead stop (archive: 0.1 + 0.65 v)


class LeadStopGap:
  def __init__(self, target: float):
    self.target = target
    self.full = max(0.0, MPC_GAP + MPC_ROOM - target) if target < MPC_GAP else 0.0
    self.reset()

  def reset(self):
    self.offset = 0.0
    self.seen = 0.0
    self.last = None  # (dRel, vRel)
    self.model_ok = False
    self.odo = 0.0
    self.model_point = None
    self.braking = False

  def _steady(self, lead, dt):
    ok = bool(lead.present and lead.radar) and all(math.isfinite(x) for x in (lead.dRel, lead.vLead, lead.vRel)) and lead.dRel > 0.
    if not ok or self.last is None or abs(lead.dRel - (self.last[0] + self.last[1] * dt)) > JUMP:
      if ok and self.last is not None and lead.dRel < self.last[0] + self.last[1] * dt - JUMP:
        self.offset = 0.0  # something nearer: the base plan at once
      self.seen = 0.0
    else:
      self.seen += dt
    self.last = (lead.dRel, lead.vRel) if ok else None
    return ok and self.seen >= PERSIST

  def update(self, lead, v_ego: float, model_stop: float | None, vision_gap: float | None, active: bool, dt: float) -> float:
    if not active:
      self.reset()
      return 0.0
    self.odo += v_ego * dt
    steady = self._steady(lead, dt)
    if vision_gap is None or vision_gap < lead.dRel - VISION_SHORT:
      steady = False
      self.offset = 0.0
    want = self.full * float(np.interp(abs(lead.vLead), LEAD_SPEED, [1.0, 0.0])) if steady and lead.dRel < MAX_RANGE else 0.0
    if want > self.offset and v_ego < MIN_SPEED:
      want = self.offset
    self.offset += float(np.clip(want - self.offset, -FALL * dt, RISE * dt))

    # The model may stop for a line, a person or a light between us and the lead.
    self.model_ok = steady and self.offset > 0.0
    if model_stop is not None and self.model_ok:
      point = self.odo + model_stop
      if lead.dRel - model_stop > MODEL_GAP or (self.model_point is not None and point < self.model_point - MODEL_JUMP):
        self.model_ok = False
      else:
        self.model_point = point if self.model_point is None else self.model_point + 0.1 * (point - self.model_point)
    return self.offset

  def profile(self, d_rel: float, v_ego: float, v_lead: float) -> float:
    """Even braking that ends at the target gap, or coasting while it is still far."""
    closing = max(0.0, v_ego - max(0.0, v_lead))
    need = closing ** 2 / (2.0 * max(d_rel - self.target - STOP_LAG * closing, 0.1))
    return -need if need > PROFILE_ON or self.braking else 0.0

  def ease_model(self, a_model: float, stop_model: bool, a_mpc: float, lead, v_ego: float) -> tuple[float, bool]:
    """The model candidate while the lead plan owns this stop: the model's own braking gives way to a stop at the target.
    Never more than coasting, so it lets the car roll on and does not send it forward."""
    if (self.full <= 0.0 or not self.model_ok or a_model < -(MODEL_HARD[0] + MODEL_HARD[1] * v_ego)
        or lead.dRel <= self.target):
      self.braking = False
      return a_model, stop_model
    w = self.offset / self.full
    own = self.profile(lead.dRel, v_ego, lead.vLead)
    self.braking = own < 0.0
    # Above PROFILE_MAX only the model or the MPC may ask, so this never brakes harder than the base plan does.
    own = max(own, min(a_model, -PROFILE_MAX))
    return a_model + w * (own - a_model) if a_model < own else own, stop_model and w < 0.5
