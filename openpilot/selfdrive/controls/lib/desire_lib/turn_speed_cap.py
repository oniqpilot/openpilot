"""Blinker right turn speed cap (BlinkerTurnSpeedCap): slow the turn while the model does not know where the curb is.

2026-12-10 20:59 right turn (drive 0000000b seg 10): openpilot steered the whole turn at 16-25 km/h with the right road
edge std at 1.8-2.7 m (model edge 3.7-4.2 m from the path, real curb 1.2-1.6 m). Every unmarked intersection right turn
in drives a+b looked the same (`hioniq-turn-perception-report.md`). Turn assist stays on; the turn is just slower.

Right turns only: the curb is on the inside of a right turn here. Left turns would need the left edge (std) and a cap
of their own; not done.
"""
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.desire_lib.turn_yield import TurnEpisode, turn_side

BLINKER_TURN_SPEED_CAP_PARAM = "BlinkerTurnSpeedCap"
# The one default for BlinkerTurnSpeedCap; params_keys.h and carrot_settings.json must match it (test_turn_speed_cap checks).
BLINKER_TURN_SPEED_CAP_DEFAULT = True

TURN_SPEED_CAP_KPH = 11.
# modelV2.roadEdgeStds (m, lateral std at the nearest point). The stock UI fades an edge out at std 1 (model_renderer:
# alpha = 1 - std). A marked road reads 0.7-1.0; unmarked intersection right turns 1.6-3.8 (p10-median).
ROAD_EDGE_UNKNOWN_STD = 1.0
RIGHT = -1  # turn_side(turnRight)
# The ramp steps by the real time between updates (the planner runs on radar/liveTracks at about 20 Hz, the model can
# be 15 Hz), clamped so a stall does not drop the limit in one step.
MAX_STEP_S = 0.2


def blinker_turn_speed_cap_enabled(params) -> bool:
  value = params.get(BLINKER_TURN_SPEED_CAP_PARAM)
  return BLINKER_TURN_SPEED_CAP_DEFAULT if value is None else bool(value)


class TurnSpeedCap:
  """Longitudinal planner: a cruise limit for a right turn episode (turn_yield.TurnEpisode) once the right edge is unknown.

  "Unknown" latches for the rest of the episode, so a short dip of the std mid-turn does not speed the car back up.
  The limit starts at the current speed when it engages (also again after the driver lets go of the accelerator) and
  comes down to TURN_SPEED_CAP_KPH at decel_rate (carrot's AutoNaviSpeedDecelRate, the existing rate for slowing to a
  lower speed target) over the real time between updates. It only ever lowers the cruise target, and is off while the
  accelerator is pressed.
  """

  def __init__(self, dt: float):
    self.dt = dt
    self.enabled = BLINKER_TURN_SPEED_CAP_DEFAULT
    self.episode = TurnEpisode(dt)
    self.reset()

  def reset(self):
    """Forget the episode, the latch and the limit (the model went invalid or stale): the next turn starts fresh."""
    self.episode.reset()
    self.edge_unknown = False
    self.limit = None  # m/s while capping, else None
    self.last_t = None

  def update(self, model, car_state, decel_rate: float, now: float):
    """Returns the speed limit in m/s, or None. now: monotonic time in s (the planner passes carState logMonoTime)."""
    step = self.dt if self.last_t is None else min(max(now - self.last_t, 0.), MAX_STEP_S)
    self.last_t = now
    self.episode.update(turn_side(model.meta.desire), car_state.steeringAngleDeg, car_state.steeringTorque)
    if self.episode.side != RIGHT:
      self.edge_unknown = False
    elif len(model.roadEdgeStds) < 2 or model.roadEdgeStds[1] > ROAD_EDGE_UNKNOWN_STD:  # no edge output = unknown
      self.edge_unknown = True

    if not (self.enabled and self.edge_unknown) or car_state.gasPressed:
      self.limit = None
      return None
    cap = TURN_SPEED_CAP_KPH * CV.KPH_TO_MS
    start = car_state.vEgo if self.limit is None else self.limit
    self.limit = max(cap, start - max(decel_rate, 0.) * step)
    return self.limit
