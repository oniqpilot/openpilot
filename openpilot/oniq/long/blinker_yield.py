"""Make room while a signalled lane change waits for a car alongside (params OniqBlinkerYield and OniqLaneChangeWait, both
default off).

A cap on the planner's published acceleration, applied last: the output is min(planner, cap), so braking for a lead, a
stop or a speed limit is never weakened, and the planner's own state never sees the cap.

It acts while openpilot controls the speed, one blinker is on, modelV2 reports preLaneChange toward that side and the
blind-spot monitor of that side is lit: it removes positive acceleration and slows by up to 0.5 m/s2, for at most 4 s
and 1.6 m/s, then only holds back acceleration. 10 s after it first acted it lets go, lit or not.

With OniqLaneChangeWait it also acts, with the same limits, for a request modeld keeps (oniqLaneGate.waitSide: card hides
that lamp from carState) while someone in that lane keeps pace with us (makeRoom: seen by any sensor, not only the
blind-spot one). With OniqLaneChangeWait alone it acts for such a request only.

The car has no signal for a vehicle behind in our own lane, so nothing here checks for one. The user accepted that on
2026-12-23 ("slow anyway"); the setting's description tells the driver to check behind before signalling.

Each blinker activation has one budget. Gas, brake, a lane change that has started and a guided turn to the same side
end it. A turn without fresh navigation guidance cannot be told apart from a lane change.
"""
import math

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_SPEED_MIN

PARAM = "OniqBlinkerYield"
PARAM_WAIT = "OniqLaneChangeWait"

SLOW_ACCEL = -0.5       # m/s2
APPLY_JERK = 1.0        # m/s3
RELEASE_JERK = 0.5      # m/s3, also keeps the car from surging back beside the vehicle it just let pass
MAX_SLOW_TIME = 4.0     # s with the cap below zero, then it eases back to zero within 1 s
MAX_SPEED_LOSS = 1.6    # m/s; easing back to zero adds up to 0.25 and actuator lag a little more, under 2 in all
MAX_TIME = 10.0         # s from the first action, blind spot lit or not
KEPT_SIDES = {1: "left", 2: "right"}  # oniqLaneGate.waitSide
SERVICES = ["carControl", "carState", "modelV2"]


class BlinkerYield:
  def __init__(self, turn_intent=lambda cs: False, change_min_speed=LANE_CHANGE_SPEED_MIN, *, by_lamp=True, gate=lambda: None):
    self.by_lamp = by_lamp  # OniqBlinkerYield
    self.gate = gate  # -> oniqLaneGate, None when it is stale or OniqLaneChangeWait is off
    self.make_room: bool | None = None  # what the gate says about a kept request, None without one
    self.turn_intent = turn_intent  # carState -> True when navigation guides a turn to the signalled side
    # Below change_min_speed the waiting change is cancelled, so let go before the car reaches it.
    self.min_speed = change_min_speed + 0.3
    self.min_slow_speed = change_min_speed + 1.0
    self.cap: float | None = None
    self.last_output = 0.0
    self.side: str | None = None
    self.new_activation()

  @classmethod
  def create(cls, CP) -> 'BlinkerYield | None':
    by_lamp, wait = Params().get_bool(PARAM), Params().get_bool(PARAM_WAIT)  # a missing or corrupt value reads off
    if not CP.openpilotLongitudinalControl or not (by_lamp or wait):
      return None
    import time

    from openpilot.cereal import messaging
    from openpilot.oniq.lanechange.lever import PARAM_MIN_KPH, navigation_turn_intent
    navi = messaging.SubMaster(["oniqNavi"])
    gate_sm = messaging.SubMaster(["oniqLaneGate"]) if wait else None

    def gate():
      if gate_sm is None:
        return None
      gate_sm.update(0)
      return gate_sm["oniqLaneGate"] if gate_sm.valid["oniqLaneGate"] and gate_sm.alive["oniqLaneGate"] else None

    def turn_intent(cs):
      navi.update(0)
      fresh = navi.valid["oniqNavi"] and navi.alive["oniqNavi"]
      return navigation_turn_intent(cs, navi["oniqNavi"] if fresh else None, time.monotonic_ns())  # navid's clock
    try:
      lever_min = float(Params().get(PARAM_MIN_KPH)) * CV.KPH_TO_MS
    except (TypeError, ValueError, OSError):
      lever_min = 0.0  # the lever start falls back to the stock minimum as well
    return cls(turn_intent, max(LANE_CHANGE_SPEED_MIN, lever_min), by_lamp=by_lamp, gate=gate)

  def new_activation(self):  # blinker off
    self.time = 0.0  # since the first action
    self.slow_time = 0.0
    self.entry_speed: float | None = None
    self.slow_done = False
    self.finished = False

  def follow_side(self, cs):
    """Needs only carState and the gate: if a frame on which another input fails skipped this, a pedal on it would be lost, as the next
    frame would start this side anew."""
    side = None if cs.leftBlinker == cs.rightBlinker or not self.by_lamp else "left" if cs.leftBlinker else "right"
    gate = self.gate()
    if gate is None and self.make_room is not None:
      self.make_room = False  # a lost gate frame does not end the kept request: no slowing down, and the budget stays spent
      return
    kept = KEPT_SIDES.get(gate.waitSide) if gate is not None else None
    self.make_room = gate.makeRoom if kept else None
    side = kept or side
    if side is None:
      self.new_activation()
    elif side != self.side:
      # A straight switch may act for the new side, on what is left of the same budget.
      self.finished = False
    self.side = side

  def goal(self, cs, meta, engaged: bool) -> float | None:
    """The acceleration to ease toward, or None when there is nothing to wait for."""
    side = self.side
    if side is None:
      return None

    state, toward_side = str(meta.laneChangeState), str(meta.laneChangeDirection) == side
    self.finished |= (self.time >= MAX_TIME or self.turn_intent(cs)
                      or (toward_side and state in ("laneChangeStarting", "laneChangeFinishing")))
    occupied = cs.leftBlindspot if side == "left" else cs.rightBlindspot
    if self.make_room is not None:
      occupied = self.make_room
    if (not engaged or self.finished or state != "preLaneChange" or not toward_side or not occupied
        or not math.isfinite(cs.vEgo) or cs.vEgo < self.min_speed):
      return None

    if self.entry_speed is None:
      self.entry_speed = cs.vEgo
    self.slow_done |= (self.slow_time >= MAX_SLOW_TIME or self.entry_speed - cs.vEgo >= MAX_SPEED_LOSS
                       or cs.vEgo <= self.min_slow_speed)
    return 0.0 if self.slow_done else SLOW_ACCEL

  def update(self, sm, planned: float, dt: float, reset: bool) -> float:
    was_active = self.cap is not None
    cs = sm["carState"]
    engaged = not reset and sm["carControl"].longActive and not cs.gasPressed and not cs.brakePressed
    # Spend the budget on every frame, so flickering inputs cannot stretch it.
    if self.entry_speed is not None:
      self.time += dt
    if self.cap is not None and self.cap < 0.0:
      self.slow_time += dt
    if sm.valid["carState"]:
      self.follow_side(cs)
    self.finished |= cs.gasPressed or cs.brakePressed
    goal = self.goal(cs, sm["modelV2"].meta, engaged) if sm.all_checks(SERVICES) else None
    if not engaged:
      self.cap = None  # nothing of ours to ease out
    elif goal is not None:
      start = max(self.last_output, goal) if self.cap is None else self.cap
      self.cap = max(goal, start - APPLY_JERK * dt) if start > goal else min(goal, start + RELEASE_JERK * dt)
    elif self.cap is not None:
      self.cap += RELEASE_JERK * dt
      if self.cap >= planned:
        self.cap = None

    output = planned if self.cap is None else min(planned, self.cap)
    if was_active != (self.cap is not None):
      cloudlog.event("oniq_blinker_yield", active=self.cap is not None, side=self.side, v_ego=float(cs.vEgo),
                     planned=float(planned), output=float(output), time=self.time, slow_time=self.slow_time)
    self.last_output = output
    return output
