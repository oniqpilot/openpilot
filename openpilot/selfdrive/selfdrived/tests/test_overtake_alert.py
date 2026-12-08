import itertools
from types import SimpleNamespace

import pytest

from openpilot.cereal import car, log
from openpilot.selfdrive.selfdrived import events
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import EVENTS, ET, Alert, AlertStatus, AudibleAlert
from openpilot.selfdrive.selfdrived.helpers import OvertakeChime, lane_change_event, overtake_event
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

EventName = log.OnroadEvent.EventName
State = log.LaneChangeState
Direction = log.LaneChangeDirection
Overtake = log.OvertakeState
Reason = log.OvertakeReason


def meta(state=State.off, direction=Direction.none, overtake=Overtake.off, reason=Reason.none):
  m = log.ModelDataV2.MetaData.new_message()
  m.laneChangeState = state
  m.laneChangeDirection = direction
  m.overtakeState = overtake
  m.overtakeReason = reason
  return m


def car_state(left=False, right=False, left_bsd=False, right_bsd=False):
  return car.CarState(leftBlinker=left, rightBlinker=right, leftBlindspot=left_bsd, rightBlindspot=right_bsd)


def sm_with(m):
  return {'modelV2': SimpleNamespace(meta=m)}


def alert_for(event, m, cs=None):
  alert = EVENTS[event][ET.WARNING]
  if not isinstance(alert, Alert):
    alert = alert(None, cs or car_state(), sm_with(m), True, 0, None)
  return alert


LANE_STATES = (State.off, State.preLaneChange, State.laneChangeStarting, State.laneChangeFinishing)
DIRECTIONS = (Direction.none, Direction.left, Direction.right)
BOOLS = (False, True)


def _pre_overtake_lane_change_event(m, CS):
  """lane_change_event as it was before the overtake (release 3b32c5a), the reference for unchanged behaviour."""
  state = m.laneChangeState
  if state in (State.laneChangeStarting, State.laneChangeFinishing):
    return EventName.laneChange
  if state != State.preLaneChange:
    return None
  direction = m.laneChangeDirection
  if direction == Direction.none and CS.leftBlinker != CS.rightBlinker:
    direction = Direction.left if CS.leftBlinker else Direction.right
  if direction == Direction.left:
    return EventName.laneChangeBlocked if CS.leftBlindspot else EventName.preLaneChangeLeft
  if direction == Direction.right:
    return EventName.laneChangeBlocked if CS.rightBlindspot else EventName.preLaneChangeRight
  return None


@pytest.mark.parametrize("overtake", [Overtake.off, Overtake.watch, Overtake.armed, Overtake.changing, Overtake.passing])
def test_states_without_an_overtake_prompt_leave_ordinary_lane_change_alerts_unchanged(overtake):
  for state, direction, lamps in itertools.product(LANE_STATES, DIRECTIONS, itertools.product(BOOLS, repeat=4)):
    cs = car_state(*lamps)
    m = meta(state, direction, overtake)
    assert lane_change_event(m, cs) == _pre_overtake_lane_change_event(m, cs), (state, direction, lamps)
    assert overtake_event(m, cs) is None


def test_a_driver_lane_change_while_passing_still_warns_of_the_blind_spot():
  # After the overtake has moved over, the driver signals right themselves: the ordinary prompt and BSD block apply.
  m = meta(State.preLaneChange, Direction.right, Overtake.passing)
  assert lane_change_event(m, car_state(right=True, right_bsd=True)) == EventName.laneChangeBlocked
  assert lane_change_event(m, car_state(right=True)) == EventName.preLaneChangeRight


def test_signal_replaces_the_steer_to_start_prompt():
  # Kick lamp is lit by the overtake, desire_helper is in preLaneChange: "Steer Left to Start" would be wrong.
  for state in (State.off, State.preLaneChange):
    for direction in (Direction.none, Direction.left):
      assert lane_change_event(meta(state, direction, Overtake.signal), car_state(left=True)) == EventName.overtakeWaiting


def test_signal_keeps_the_blind_spot_alert_on_the_target_side_only():
  m = meta(State.preLaneChange, Direction.left, Overtake.signal)
  assert lane_change_event(m, car_state(left=True, left_bsd=True)) == EventName.laneChangeBlocked
  assert lane_change_event(m, car_state(left=True, right_bsd=True)) == EventName.overtakeWaiting
  ret = meta(State.preLaneChange, Direction.right, Overtake.signal)
  assert lane_change_event(ret, car_state(right=True, right_bsd=True)) == EventName.laneChangeBlocked


def test_the_move_keeps_changing_lanes():
  for overtake in (Overtake.signal, Overtake.changing, Overtake.passing):
    for state in (State.laneChangeStarting, State.laneChangeFinishing):
      assert lane_change_event(meta(state, Direction.left, overtake), car_state(left=True)) == EventName.laneChange
  # Passing after the change has finished: nothing to show.
  assert lane_change_event(meta(State.off, Direction.none, Overtake.passing), car_state()) is None


def test_cancel_and_abort_win_over_a_lane_change_still_in_progress():
  # Pre-crossing abort/cancel: desire_helper may still report laneChangeStarting for a frame.
  for state in LANE_STATES:
    assert lane_change_event(meta(state, Direction.left, Overtake.cancelled, Reason.torqueMoving), car_state()) \
      == EventName.overtakeCancelled
    assert lane_change_event(meta(state, Direction.left, Overtake.aborted, Reason.rear), car_state()) \
      == EventName.overtakeAborted


def test_full_overtake_sequence():
  frames = [
    (State.off, Direction.none, Overtake.watch, False),
    (State.off, Direction.none, Overtake.armed, False),
    (State.off, Direction.none, Overtake.signal, False),
    (State.preLaneChange, Direction.left, Overtake.signal, False),
    (State.preLaneChange, Direction.left, Overtake.signal, True),  # a car shows up in the left blind spot
    (State.preLaneChange, Direction.left, Overtake.signal, False),
    (State.laneChangeStarting, Direction.left, Overtake.changing, False),
    (State.laneChangeFinishing, Direction.left, Overtake.changing, False),
    (State.off, Direction.none, Overtake.passing, False),
  ]
  got = [lane_change_event(meta(s, d, o), car_state(left=o == Overtake.signal, left_bsd=b)) for s, d, o, b in frames]
  assert got == [None, None, EventName.overtakeWaiting, EventName.overtakeWaiting, EventName.laneChangeBlocked,
                 EventName.overtakeWaiting, EventName.laneChange, EventName.laneChange, None]


class TestChime:
  def test_once_per_overtake_through_a_blind_spot_interruption(self):
    chime = OvertakeChime()
    states = [Overtake.off, Overtake.watch, Overtake.armed, Overtake.signal, Overtake.signal, Overtake.signal,
              Overtake.changing, Overtake.passing, Overtake.watch, Overtake.armed, Overtake.signal, Overtake.cancelled]
    assert [chime.update(s, True) for s in states] == [False, False, False, True, False, False,
                                                        False, False, False, False, True, False]

  def test_off_by_param(self):
    chime = OvertakeChime()
    assert [chime.update(s, False) for s in (Overtake.watch, Overtake.signal, Overtake.signal)] == [False, False, False]

  def test_turning_the_param_on_mid_signal_does_not_chime_late(self):
    chime = OvertakeChime()
    assert not chime.update(Overtake.signal, False)
    assert not chime.update(Overtake.signal, True)


class TestAlertText:
  def test_waiting_names_the_side_and_the_cancel_direction(self):
    left = alert_for(EventName.overtakeWaiting, meta(State.preLaneChange, Direction.left, Overtake.signal))
    assert (left.alert_text_1, left.alert_text_2) == ("Overtake: Checking Left Lane", "Steer Right to Cancel")
    right = alert_for(EventName.overtakeWaiting, meta(State.preLaneChange, Direction.right, Overtake.signal))
    assert (right.alert_text_1, right.alert_text_2) == ("Returning: Checking Right Lane", "Steer Left to Cancel")

  def test_waiting_takes_the_side_from_the_lamp_before_the_model_fills_it(self):
    alert = alert_for(EventName.overtakeWaiting, meta(State.off, Direction.none, Overtake.signal), car_state(left=True))
    assert alert.alert_text_2 == "Steer Right to Cancel"
    unknown = alert_for(EventName.overtakeWaiting, meta(State.off, Direction.none, Overtake.signal), car_state())
    assert unknown.alert_text_2 == "Steer the Other Way to Cancel"

  def test_waiting_is_silent(self):
    # The one chime is the separate audioPrompt on lamp-on (OvertakeChime).
    alert = alert_for(EventName.overtakeWaiting, meta(State.preLaneChange, Direction.left, Overtake.signal))
    assert alert.audible_alert == AudibleAlert.none

  def test_every_abort_reason_has_a_line_and_rear_warns(self):
    for name, reason in Reason.schema.enumerants.items():
      alert = alert_for(EventName.overtakeAborted, meta(overtake=Overtake.aborted, reason=reason))
      if name.startswith("torque"):
        assert alert.alert_text_1 == "Overtake Canceled", name
        continue
      assert alert.alert_text_1 == "Overtake Stopped", name
      if name in ("none", "system"):
        assert alert.alert_text_2 == "", name
      else:
        assert alert.alert_text_2, name
    rear = alert_for(EventName.overtakeAborted, meta(overtake=Overtake.aborted, reason=Reason.rear))
    assert rear.audible_alert == AudibleAlert.bsdWarning
    assert rear.alert_status == AlertStatus.userPrompt
    timeout = alert_for(EventName.overtakeAborted, meta(overtake=Overtake.aborted, reason=Reason.timeout))
    assert timeout.audible_alert == AudibleAlert.none

  def test_cancel_and_abort_tails_are_short(self):
    # overtake.py holds cancelled/aborted ~2 s; a long alert duration here would stack a second timer.
    # The static overtakeCancelled Alert is a shared object other suites mutate, so check the constant it is built from.
    assert events.OVERTAKE_ALERT_TAIL_S <= .5
    for reason in (Reason.rear, Reason.timeout, Reason.none):
      assert alert_for(EventName.overtakeAborted, meta(overtake=Overtake.aborted, reason=reason)).duration <= .5 / DT_CTRL

  def test_every_overtake_line_has_korean(self):
    translations, _ = load_translations(TRANSLATIONS_DIR.joinpath("app_ko.po"))
    lines = {events.OVERTAKE_CANCELLED_TEXT, events.OVERTAKE_ABORTED_TEXT, *events.OVERTAKE_WAITING_UNKNOWN_SIDE,
             *events.OVERTAKE_ABORT_REASON_TEXT.values()}
    for pair in events.OVERTAKE_WAITING_TEXT.values():
      lines.update(pair)
    missing = sorted(line for line in lines if not translations.get(line, "").strip())
    assert not missing
    assert translations["Overtake: Checking Left Lane"] == "추월 · 왼쪽 차로 확인 중"
    assert translations["Steer Right to Cancel"] == "오른쪽으로 돌리면 취소"
