import math
from enum import StrEnum, auto

from openpilot.cereal import car, log, messaging
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.locationd.helpers import Pose
from opendbc.car import ACCELERATION_DUE_TO_GRAVITY
from opendbc.car.lateral import ISO_LATERAL_ACCEL
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX

MIN_EXCESSIVE_ACTUATION_COUNT = int(0.25 / DT_CTRL)
MIN_LATERAL_ENGAGE_BUFFER = int(1 / DT_CTRL)

EventName = log.OnroadEvent.EventName
LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection
OvertakeState = log.OvertakeState

# Overtake states that own the driver display. In every other state (off, watch, armed, and changing / passing, where the
# move itself is an ordinary lane change) the ordinary lane-change alert applies, so a driver's own change still warns.
_OVERTAKE_DISPLAY_STATES = (OvertakeState.signal, OvertakeState.cancelled, OvertakeState.aborted)
_LANE_CHANGE_MOVING = (LaneChangeState.laneChangeStarting, LaneChangeState.laneChangeFinishing)


def _target_side(meta, CS: car.CarState):
  direction = meta.laneChangeDirection
  if direction == LaneChangeDirection.none and CS.leftBlinker != CS.rightBlinker:
    direction = LaneChangeDirection.left if CS.leftBlinker else LaneChangeDirection.right
  return direction


def _target_blindspot(direction, CS: car.CarState) -> bool:
  if direction == LaneChangeDirection.left:
    return CS.leftBlindspot
  if direction == LaneChangeDirection.right:
    return CS.rightBlindspot
  return False


def overtake_event(meta, CS: car.CarState):
  """Overtake alert for this frame, or None when the overtake does not own the display.

  SIGNAL replaces preLaneChange (whose "Steer Left to Start" is wrong for a system-lit lamp) and keeps the existing blind-spot
  alert on the target side; the move itself (changing / passing) is left to the ordinary mapping, "Changing Lanes". Cancelled / aborted are held by the
  overtake state machine, so these alerts carry only a short tail.
  """
  state = meta.overtakeState
  if state not in _OVERTAKE_DISPLAY_STATES:
    return None
  if state == OvertakeState.cancelled:
    return EventName.overtakeCancelled
  if state == OvertakeState.aborted:
    return EventName.overtakeAborted
  if meta.laneChangeState in _LANE_CHANGE_MOVING:
    return EventName.laneChange
  return EventName.laneChangeBlocked if _target_blindspot(_target_side(meta, CS), CS) else EventName.overtakeWaiting


def lane_change_event(meta, CS: car.CarState):
  """Lane-change alert for this frame, or None. An active overtake (overtake_event) takes the display first.

  A held cancel / abort notice is information only: a blind-spot block for the driver's own next lane change still wins.
  """
  ordinary = _ordinary_lane_change_event(meta, CS)
  if meta.overtakeState not in _OVERTAKE_DISPLAY_STATES:
    return ordinary
  if meta.overtakeState != OvertakeState.signal and ordinary == EventName.laneChangeBlocked:
    return ordinary
  return overtake_event(meta, CS)


def _ordinary_lane_change_event(meta, CS: car.CarState):
  """desire_helper enters preLaneChange one frame before it fills laneChangeDirection, and with
  LaneChangeNeedTorque=0 that frame is often the only preLaneChange frame. The driver's lamp gives the side;
  without exactly one lamp the side is unknown and no pre-alert (or blind-spot check) is made.
  """
  state = meta.laneChangeState
  if state in _LANE_CHANGE_MOVING:
    return EventName.laneChange
  if state != LaneChangeState.preLaneChange:
    return None
  direction = _target_side(meta, CS)
  if direction == LaneChangeDirection.left:
    return EventName.laneChangeBlocked if CS.leftBlindspot else EventName.preLaneChangeLeft
  if direction == LaneChangeDirection.right:
    return EventName.laneChangeBlocked if CS.rightBlindspot else EventName.preLaneChangeRight
  return None


# soundd reads selfdriveState at 20 Hz, conflated: the prompt must stay published for several of its reads.
OVERTAKE_CHIME_HOLD_FRAMES = int(0.25 / DT_CTRL)


class OvertakeChime:
  """One prompt per overtake, from the frame its lamp comes on (overtakeState enters signal).

  The prompt rides on the waiting alert itself (overtakeWaitingChime) for OVERTAKE_CHIME_HOLD_FRAMES, at the same priority
  as the blind-spot block, so a blind-spot alert raised meanwhile replaces it and ends the hold. A lamp that comes on
  with the target blind spot already occupied gets the blind-spot warning instead and no prompt. Keyed on the overtake
  state, not on the displayed alert, so a blind-spot interruption while signalling does not chime again.
  """

  def __init__(self) -> None:
    self._prev = OvertakeState.off
    self._hold = 0

  def update(self, state, enabled: bool, event):
    """The lane-change event to raise this frame: event, or overtakeWaitingChime in its place while the prompt is held."""
    if state == OvertakeState.signal and self._prev != OvertakeState.signal:
      self._hold = OVERTAKE_CHIME_HOLD_FRAMES if enabled and event == EventName.overtakeWaiting else 0
    self._prev = state
    if self._hold > 0 and state == OvertakeState.signal and event == EventName.overtakeWaiting:
      self._hold -= 1
      return EventName.overtakeWaitingChime
    self._hold = 0
    return event


class ExcessiveActuationType(StrEnum):
  LONGITUDINAL = auto()
  LATERAL = auto()


class ExcessiveActuationCheck:
  def __init__(self):
    self._excessive_counter = 0
    self._engaged_counter = 0

  def update(self, sm: messaging.SubMaster, CS: car.CarState, calibrated_pose: Pose) -> ExcessiveActuationType | None:
    # CS.aEgo can be noisy to bumps in the road, transitioning from standstill, losing traction, etc.
    # longitudinal
    accel_calibrated = calibrated_pose.acceleration.x
    excessive_long_actuation = sm['carControl'].longActive and (accel_calibrated > ACCEL_MAX * 2 or accel_calibrated < ACCEL_MIN * 2)

    # lateral
    yaw_rate = calibrated_pose.angular_velocity.yaw
    roll = sm['liveParameters'].roll
    roll_compensated_lateral_accel = (CS.vEgo * yaw_rate) - (math.sin(roll) * ACCELERATION_DUE_TO_GRAVITY)

    # Prevent false positives after overriding
    excessive_lat_actuation = False
    self._engaged_counter = self._engaged_counter + 1 if sm['carControl'].latActive and not CS.steeringPressed else 0
    if self._engaged_counter > MIN_LATERAL_ENGAGE_BUFFER:
      if abs(roll_compensated_lateral_accel) > ISO_LATERAL_ACCEL * 2:
        excessive_lat_actuation = True

    # livePose acceleration can be noisy due to bad mounting or aliased livePose measurements
    livepose_valid = abs(CS.aEgo - accel_calibrated) < 2
    self._excessive_counter = self._excessive_counter + 1 if livepose_valid and (excessive_long_actuation or excessive_lat_actuation) else 0

    excessive_type = None
    if self._excessive_counter > MIN_EXCESSIVE_ACTUATION_COUNT:
      if excessive_long_actuation:
        excessive_type = ExcessiveActuationType.LONGITUDINAL
      else:
        excessive_type = ExcessiveActuationType.LATERAL

    return excessive_type
