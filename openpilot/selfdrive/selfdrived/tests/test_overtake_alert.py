import ast
import itertools
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import car, log
from openpilot.selfdrive.selfdrived import events
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import EVENTS, ET, Alert, AlertStatus, AudibleAlert
from openpilot.selfdrive.selfdrived.helpers import OVERTAKE_CHIME_HOLD_FRAMES, OvertakeChime, lane_change_event, overtake_event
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


def test_a_held_notice_never_hides_the_blind_spot_for_the_next_manual_lane_change():
  # The overtake has ended and its notice is still held (~2 s); the driver signals right into an occupied blind spot.
  cs = car_state(right=True, right_bsd=True)
  for overtake, reason in ((Overtake.cancelled, Reason.torqueSignal), (Overtake.aborted, Reason.timeout), (Overtake.aborted, Reason.rear)):
    for direction in (Direction.none, Direction.right):
      assert lane_change_event(meta(State.preLaneChange, direction, overtake, reason), cs) == EventName.laneChangeBlocked
    # Without a blind-spot car the notice keeps the display.
    assert lane_change_event(meta(State.preLaneChange, Direction.right, overtake, reason), car_state(right=True)) \
      in (EventName.overtakeCancelled, EventName.overtakeAborted)


class TestChimeLogic:
  def test_once_per_overtake_through_a_blind_spot_interruption(self):
    chime = OvertakeChime()
    hold = OVERTAKE_CHIME_HOLD_FRAMES
    states = [Overtake.off, Overtake.watch, Overtake.armed, *[Overtake.signal] * (hold + 5),
              Overtake.changing, Overtake.passing, Overtake.watch, Overtake.armed, Overtake.signal, Overtake.cancelled]
    got = [chime.update(s, True, EventName.overtakeWaiting) == EventName.overtakeWaitingChime for s in states]
    assert got == [False] * 3 + [True] * hold + [False] * 5 + [False] * 4 + [True, False]

  def test_off_by_param(self):
    chime = OvertakeChime()
    for s in (Overtake.watch, Overtake.signal, Overtake.signal):
      assert chime.update(s, False, EventName.overtakeWaiting) == EventName.overtakeWaiting

  def test_turning_the_param_on_mid_signal_does_not_chime_late(self):
    chime = OvertakeChime()
    assert chime.update(Overtake.signal, False, EventName.overtakeWaiting) == EventName.overtakeWaiting
    assert chime.update(Overtake.signal, True, EventName.overtakeWaiting) == EventName.overtakeWaiting

  def test_a_lamp_that_comes_on_beside_a_blind_spot_car_gets_the_warning_not_the_prompt(self):
    chime = OvertakeChime()
    assert chime.update(Overtake.signal, True, EventName.laneChangeBlocked) == EventName.laneChangeBlocked
    assert chime.update(Overtake.signal, True, EventName.overtakeWaiting) == EventName.overtakeWaiting


def selfdrived_method(name, namespace):
  # Execute the real SelfdriveD method without importing device-only IPC/runtime modules (as test_cutin_chime does).
  path = Path(events.__file__).resolve().parent / 'selfdrived.py'
  tree = ast.parse(path.read_text(encoding='utf-8'))
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SelfdriveD')
  method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
  exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(path), 'exec'), namespace)
  return namespace[name]


class Selfdrived:
  """The real SelfdriveD lane-change dispatch and alert publishing, one control frame at a time, while engaged."""

  def __init__(self, chime_enabled):
    namespace = {'EventName': EventName, 'ET': ET, 'lane_change_event': lane_change_event,
                 'LONGITUDINAL_PERSONALITY_MAP': {v: k for k, v in log.LongitudinalPersonality.schema.enumerants.items()}}
    self._dispatch = selfdrived_method('update_lane_change_events', namespace)
    self._publish = selfdrived_method('update_alerts', namespace)
    self.overtake_chime, self.overtake_chime_enabled = OvertakeChime(), chime_enabled
    self.AM = AlertManager()
    self.CP, self.is_metric, self.enabled, self.personality = car.CarParams(), True, True, log.LongitudinalPersonality.standard
    self.state_machine = SimpleNamespace(current_alert_types=[ET.PERMANENT, ET.WARNING], soft_disable_timer=0)
    self.frame = 0

  def step(self, m, cs):
    self.frame += 1
    self.sm = _Messages(self.frame, m)
    self.events = events.Events()
    self._dispatch(self, cs)
    self._publish(self, cs)
    alert = self.AM.current_alert
    return alert.alert_type, alert.audible_alert


class _Messages(dict):
  def __init__(self, frame, m):
    super().__init__(modelV2=SimpleNamespace(meta=m))
    self.frame = frame


SIGNAL_LEFT = (State.preLaneChange, Direction.left, Overtake.signal)


class TestChimeDispatch:
  def test_enabled_chime_holds_the_prompt_on_the_waiting_alert(self):
    sd = Selfdrived(chime_enabled=True)
    hold = OVERTAKE_CHIME_HOLD_FRAMES
    assert hold * DT_CTRL >= .25
    published = [sd.step(meta(*SIGNAL_LEFT), car_state(left=True)) for _ in range(hold + 30)]
    # One unchanged alert carrying the one-shot prompt (soundd plays it once), then the same text silently.
    assert all(p == ('overtakeWaitingChime/warning', AudibleAlert.prompt) for p in published[:hold])
    assert all(p == ('overtakeWaiting/warning', AudibleAlert.none) for p in published[hold:])

  @pytest.mark.parametrize("phase", range(5))
  def test_soundd_reading_at_20hz_sees_the_prompt(self, phase):
    # soundd reads selfdriveState at 20 Hz, conflated: every fifth control frame, at any phase. Lamp on at frame 2.
    sd = Selfdrived(chime_enabled=True)
    frames = [meta(State.off, Direction.none, Overtake.armed)] * 2 + [meta(*SIGNAL_LEFT)] * 40
    published = [sd.step(m, car_state(left=m.overtakeState == Overtake.signal)) for m in frames]
    reads = [published[i][1] for i in range(phase, len(published), 5)]
    assert AudibleAlert.prompt in reads

  def test_disabled_chime_is_silent(self):
    sd = Selfdrived(chime_enabled=False)
    published = [sd.step(meta(*SIGNAL_LEFT), car_state(left=True)) for _ in range(30)]
    assert all(p == ('overtakeWaiting/warning', AudibleAlert.none) for p in published)

  @pytest.mark.parametrize("chime_enabled", [True, False])
  def test_a_blind_spot_car_at_lamp_on_gets_the_warning_and_no_prompt(self, chime_enabled):
    # The review case: the target blind spot is occupied for the first five frames, then clears while signalling.
    sd = Selfdrived(chime_enabled)
    published = [sd.step(meta(*SIGNAL_LEFT), car_state(left=True, left_bsd=i < 5)) for i in range(30)]
    assert all(p == ('laneChangeBlocked/warning', AudibleAlert.bsdWarning) for p in published[:5])
    assert all(p == ('overtakeWaiting/warning', AudibleAlert.none) for p in published[5:])

  @pytest.mark.parametrize("arrives", [1, 3, 9])
  def test_a_blind_spot_car_right_after_the_prompt_takes_over_at_once(self, arrives):
    sd = Selfdrived(chime_enabled=True)
    published = [sd.step(meta(*SIGNAL_LEFT), car_state(left=True, left_bsd=arrives <= i < arrives + 2)) for i in range(20)]
    assert published[0] == ('overtakeWaitingChime/warning', AudibleAlert.prompt)
    assert all(p == ('overtakeWaitingChime/warning', AudibleAlert.prompt) for p in published[:arrives])
    assert published[arrives] == ('laneChangeBlocked/warning', AudibleAlert.bsdWarning)
    assert published[arrives + 1] == ('laneChangeBlocked/warning', AudibleAlert.bsdWarning)
    # The blind-spot alert ended the prompt's hold: no second prompt once it clears.
    assert all(p == ('overtakeWaiting/warning', AudibleAlert.none) for p in published[arrives + 2:])

  def test_a_held_notice_publishes_the_blind_spot_warning_for_a_manual_lane_change(self):
    sd = Selfdrived(chime_enabled=True)
    sd.step(meta(State.off, Direction.none, Overtake.cancelled, Reason.torqueSignal), car_state())
    published = sd.step(meta(State.preLaneChange, Direction.right, Overtake.cancelled, Reason.torqueSignal),
                        car_state(right=True, right_bsd=True))
    assert published == ('laneChangeBlocked/warning', AudibleAlert.bsdWarning)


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

  def test_waiting_is_silent_and_the_chime_variant_only_adds_the_prompt(self):
    m = meta(State.preLaneChange, Direction.left, Overtake.signal)
    waiting, chime = alert_for(EventName.overtakeWaiting, m), alert_for(EventName.overtakeWaitingChime, m)
    assert waiting.audible_alert == AudibleAlert.none
    assert chime.audible_alert == AudibleAlert.prompt
    assert (chime.alert_text_1, chime.alert_text_2, chime.alert_size, chime.priority) == \
      (waiting.alert_text_1, waiting.alert_text_2, waiting.alert_size, waiting.priority)
    # Same priority as the blind-spot block, so a later blind-spot alert replaces the prompt.
    assert chime.priority == EVENTS[EventName.laneChangeBlocked][ET.WARNING].priority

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


def test_update_events_runs_the_lane_change_dispatch():
  # The dispatch tests above exercise update_lane_change_events; pin that the control loop actually calls it.
  path = Path(events.__file__).resolve().parent / 'selfdrived.py'
  cls = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body if isinstance(n, ast.ClassDef) and n.name == 'SelfdriveD')
  update_events = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'update_events')
  calls = {n.func.attr for n in ast.walk(update_events) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
  assert 'update_lane_change_events' in calls
