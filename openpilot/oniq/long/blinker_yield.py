"""Make room while a signalled lane change waits for a car alongside (param OniqBlinkerYield, default off).

A cap on the planner's published acceleration, applied last: the output is min(planner, cap), so braking for a lead, a
stop or a speed limit is never weakened, and the planner's own state never sees the cap.

It acts while openpilot controls the speed, one blinker is on, modelV2 reports preLaneChange toward that side and the
blind-spot monitor of that side is lit. Stage 1 removes positive acceleration. Stage 2 slows by up to 0.5 m/s2.
The car has no signal for a vehicle behind in our own lane, so stage 2 stays off unless REAR_UNKNOWN_MAY_SLOW is set.

Each blinker activation has one budget. A lane change that has started, or a guided turn to the same side, ends it.
A turn without fresh navigation guidance cannot be told apart from a lane change.
"""
import math

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_SPEED_MIN

PARAM = "OniqBlinkerYield"
REAR_UNKNOWN_MAY_SLOW = False  # user decision pending: slowing with no knowledge of the car behind

SLOW_ACCEL = -0.5       # m/s2
APPLY_JERK = 1.0        # m/s3
RELEASE_JERK = 0.5      # m/s3, also keeps the car from surging back beside the vehicle it just let pass
MAX_SLOW_TIME = 4.0     # s of stage 2 per blinker activation
MAX_SPEED_LOSS = 1.6    # m/s; easing back to zero adds up to about 0.25 more
MAX_TIME = 10.0         # s of either stage per blinker activation
MIN_SPEED = LANE_CHANGE_SPEED_MIN  # a waiting change needs this speed to start, so never hold the car below it
MIN_SLOW_SPEED = MIN_SPEED + 1.0
SERVICES = ["carControl", "carState", "modelV2"]


class BlinkerYield:
  def __init__(self, turn_intent=lambda cs: False, may_slow=REAR_UNKNOWN_MAY_SLOW):
    self.turn_intent = turn_intent  # carState -> True when navigation guides a turn to the signalled side
    self.may_slow = may_slow
    self.cap: float | None = None
    self.last_output = 0.0
    self.side: str | None = None
    self.new_activation()

  @classmethod
  def create(cls, CP) -> 'BlinkerYield | None':
    if not CP.openpilotLongitudinalControl or not Params().get_bool(PARAM):  # a missing or corrupt value reads off
      return None
    from openpilot.cereal import messaging
    from openpilot.oniq.blinker.monitor import now_ns
    from openpilot.oniq.lanechange.lever import navigation_turn_intent
    navi = messaging.SubMaster(["oniqNavi"])

    def turn_intent(cs):
      navi.update(0)
      fresh = navi.valid["oniqNavi"] and navi.alive["oniqNavi"]
      return navigation_turn_intent(cs, navi["oniqNavi"] if fresh else None, now_ns())
    return cls(turn_intent)

  def new_activation(self):
    self.time = 0.0
    self.slow_time = 0.0
    self.entry_speed: float | None = None
    self.slow_done = False
    self.finished = False

  def goal(self, cs, meta, dt: float) -> float | None:
    """The acceleration to ease toward, or None when there is nothing to wait for."""
    side = None if cs.leftBlinker == cs.rightBlinker else "left" if cs.leftBlinker else "right"
    if side != self.side:
      self.side = side
      self.new_activation()
    if side is None:
      return None

    state = str(meta.laneChangeState)
    self.finished |= state in ("laneChangeStarting", "laneChangeFinishing") or self.time >= MAX_TIME or self.turn_intent(cs)
    occupied = cs.leftBlindspot if side == "left" else cs.rightBlindspot
    if (self.finished or state != "preLaneChange" or str(meta.laneChangeDirection) != side or not occupied
        or not math.isfinite(cs.vEgo) or cs.vEgo < MIN_SPEED):
      return None

    self.time += dt
    if self.entry_speed is None:
      self.entry_speed = cs.vEgo
    self.slow_done |= (self.slow_time >= MAX_SLOW_TIME or self.entry_speed - cs.vEgo >= MAX_SPEED_LOSS
                       or cs.vEgo <= MIN_SLOW_SPEED)
    if not self.may_slow or self.slow_done:
      return 0.0
    self.slow_time += dt
    return SLOW_ACCEL

  def update(self, sm, planned: float, dt: float, reset: bool) -> float:
    was_active = self.cap is not None
    cs = sm["carState"]
    goal = self.goal(cs, sm["modelV2"].meta, dt) if sm.all_checks(SERVICES) else None
    if reset or not sm["carControl"].longActive or cs.gasPressed or cs.brakePressed:
      self.cap = None  # the driver has the speed, so there is nothing to ease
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
