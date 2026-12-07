import pytest

from openpilot.cereal import car, log
from openpilot.selfdrive.selfdrived.helpers import lane_change_event

EventName = log.OnroadEvent.EventName
State = log.LaneChangeState
Direction = log.LaneChangeDirection


def meta(state, direction=Direction.none):
  m = log.ModelDataV2.MetaData.new_message()
  m.laneChangeState = state
  m.laneChangeDirection = direction
  return m


def car_state(left=False, right=False, left_bsd=False, right_bsd=False):
  return car.CarState(leftBlinker=left, rightBlinker=right, leftBlindspot=left_bsd, rightBlindspot=right_bsd)


def test_first_pre_frame_uses_driver_lamp_side():
  # 2026-12-07 drive, 02:10:54.0: the only preLaneChange frame had direction none under a left lamp.
  assert lane_change_event(meta(State.preLaneChange), car_state(left=True)) == EventName.preLaneChangeLeft
  assert lane_change_event(meta(State.preLaneChange), car_state(right=True)) == EventName.preLaneChangeRight


def test_left_lane_change_sequence_never_says_right():
  frames = [(State.off, Direction.none), (State.preLaneChange, Direction.none), (State.laneChangeStarting, Direction.left),
            (State.laneChangeFinishing, Direction.left), (State.off, Direction.none)]
  events = [lane_change_event(meta(s, d), car_state(left=True)) for s, d in frames]
  assert events == [None, EventName.preLaneChangeLeft, EventName.laneChange, EventName.laneChange, None]


@pytest.mark.parametrize("lamps", [(False, False), (True, True)])
def test_unknown_side_makes_no_pre_alert(lamps):
  left, right = lamps
  assert lane_change_event(meta(State.preLaneChange), car_state(left, right, left_bsd=True, right_bsd=True)) is None


def test_blind_spot_checked_on_resolved_side():
  assert lane_change_event(meta(State.preLaneChange), car_state(left=True, left_bsd=True)) == EventName.laneChangeBlocked
  # A right-side car must not block (or be reported for) a left change.
  assert lane_change_event(meta(State.preLaneChange), car_state(left=True, right_bsd=True)) == EventName.preLaneChangeLeft
  assert lane_change_event(meta(State.preLaneChange), car_state(right=True, right_bsd=True)) == EventName.laneChangeBlocked


def test_model_direction_wins_over_lamp():
  # ATC can drive a change without a driver lamp, and the model's side is authoritative once set.
  assert lane_change_event(meta(State.preLaneChange, Direction.left), car_state()) == EventName.preLaneChangeLeft
  assert lane_change_event(meta(State.preLaneChange, Direction.right), car_state(left=True)) == EventName.preLaneChangeRight
  assert lane_change_event(meta(State.preLaneChange, Direction.right), car_state(right_bsd=True)) == EventName.laneChangeBlocked
