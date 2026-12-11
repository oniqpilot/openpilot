"""Blinker turn desire (BlinkerTurnDesire): its setting and the driver's counter-steer during the turn.

2026-12-10 20:59 right turn (drive 0000000b seg 10): the turnRight desire ended with the blinker at 06.5, the model kept
the wheel at the 175 deg stop for 2.7 s more, and when the driver pulled left at 09.26 (torque 260 -> 1663 in 0.13 s)
openpilot kept commanding about -171 deg for 0.5 s. So a turn episode lasts from the turn desire until the wheel is back
near centre, not only while the desire is on.

Signs follow carState: steeringAngleDeg and steeringTorque are positive to the left.
"""
from openpilot.cereal import log

BLINKER_TURN_DESIRE_PARAM = "BlinkerTurnDesire"
# The one default for BlinkerTurnDesire; params_keys.h and carrot_settings.json must match it (test_turn_desire_setting checks).
BLINKER_TURN_DESIRE_DEFAULT = True

# carState.steeringTorque (Hyundai CAN-FD units). At 20:59 the uncontested turn-in had counter-torque samples up to ~210
# (single samples); the driver's pull crossed 300 at 09.27 and 1300 at 09.33.
TURN_YIELD_TORQUE = 300.
TURN_YIELD_S = 0.1
TURN_EPISODE_END_DEG = 30.  # the turn is over once the wheel is back under this (desire off)


def blinker_turn_desire_enabled(params) -> bool:
  value = params.get(BLINKER_TURN_DESIRE_PARAM)
  return BLINKER_TURN_DESIRE_DEFAULT if value is None else bool(value)


def turn_side(desire) -> int:
  """+1 for turnLeft, -1 for turnRight, else 0."""
  return 1 if desire == log.Desire.turnLeft else -1 if desire == log.Desire.turnRight else 0


class TurnEpisode:
  """From a turn desire until the wheel is back under TURN_EPISODE_END_DEG with the desire gone.

  A counter-steer that started inside the episode keeps it open while it is held: DesireHelper (20 Hz) cancels the desire
  on the same pull, and that must not end controlsd's (100 Hz) episode before its own count is done.

  update() is True from the moment the driver has held counter-torque of TURN_YIELD_TORQUE or more for TURN_YIELD_S
  inside the episode, until the episode ends.
  """

  def __init__(self, dt: float):
    self.dt = dt
    self.frames_needed = max(1, round(TURN_YIELD_S / dt))
    self.reset()

  def reset(self):
    self.side = 0
    self.counter_frames = 0
    self.driver_took_over = False

  def update(self, desire_side: int, steering_angle_deg: float, steering_torque: float) -> bool:
    if desire_side and desire_side != self.side:
      self.reset()
      self.side = desire_side
    elif not desire_side and self.side and steering_angle_deg * self.side < TURN_EPISODE_END_DEG and \
         not (self.counter_frames and self._counter(steering_torque)):
      self.reset()
    if not self.side:
      return False
    counter = self._counter(steering_torque)
    self.counter_frames = self.counter_frames + 1 if counter else 0
    if self.counter_frames >= self.frames_needed:
      self.driver_took_over = True
    return self.driver_took_over

  def _counter(self, steering_torque: float) -> bool:
    return steering_torque * self.side <= -TURN_YIELD_TORQUE


class TurnYield:
  """controlsd: lateral off from the driver's counter-steer in a turn episode.

  Resumes like carrot lat_suspend_control: at least 0.5 s, then the wheel under 15 deg and not pressed.
  """
  RESUME_DEG = 15.
  HOLD_S = 0.5

  def __init__(self, dt: float):
    self.dt = dt
    self.episode = TurnEpisode(dt)
    self.active = False
    self.hold_s = 0.
    self._took_over = False

  def update(self, desire, car_state, lat_active: bool) -> bool:
    took_over = self.episode.update(turn_side(desire), car_state.steeringAngleDeg, car_state.steeringTorque)
    if took_over and not self._took_over:
      self.active, self.hold_s = True, 0.
    self._took_over = took_over
    if self.active:
      self.hold_s += self.dt
      if self.hold_s >= self.HOLD_S and abs(car_state.steeringAngleDeg) < self.RESUME_DEG and not car_state.steeringPressed:
        self.active = False
    return lat_active and not self.active
