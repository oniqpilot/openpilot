"""Overtake through the real DesireHelper.update: lamp admission, overtake-only start, strict cancel, abort/return.

Each frame mirrors modeld: overtake.pre -> (Kick journal + lamp) -> DesireHelper.update -> overtake.post.
The Kick process is simulated: after a request it lights the left lamp and writes a fresh journal id.
"""
from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.overtake_io import StalkPresses, publish_overtake
from openpilot.selfdrive.controls.lib.overtake import OvertakeAssist, OvertakeState as S, OvertakeReason as R, SIGNAL_MIN_S
from openpilot.selfdrive.controls.tests.test_overtake import good, Lead, V

LC = log.LaneChangeState
LAMP_DELAY = 0.3


class Rig:
  def __init__(self, with_overtake=True):
    self.events = []
    h = self.h = DesireHelper()
    h.kick_supported = True
    h._update_params_periodic = lambda: None
    h._process_sides = lambda car, model, radar: None
    h._check_desire_state = lambda model, car, maneuver: None
    h.boundary_indicator.update = lambda *a, **k: None
    h.boundary_indicator.blocked = 1  # Kick owns the left lamp: a lit lamp alone is not driver input
    h.laneChangeNeedTorque = h.laneChangeBsd = h.laneLineCheck = 0
    side = h.left
    side.lane_available, side.edge_available, side.dist_to_edge_far = True, False, 7.0
    side.lane_change_available_geom = side.lane_change_available = True
    side.side_object_detected, side.bsd_hold_counter, side.lane_line_info_mod = False, 0, 0
    side.lane_line_info_edge_detect = side.lane_change_available_released = False
    side.lane_available_trigger = side.lane_appeared = False
    side.lane_exist_count.counter = 10
    self.carrot = SimpleNamespace(atcType='', carrotCmdIndex=0, carrotCmd='', carrotArg='')
    self.ot = OvertakeAssist(sink=self.events.append) if with_overtake else None
    self.t = 0.
    self.requested_at = None
    self.journal_id = None
    self.serial = 0
    self.lamp = False
    self.force_lamp = None
    self.force_flag = None
    self.started_at = None
    self.stalks = [0, 0]
    self.stalk_io = StalkPresses()
    self.published = []

  def model(self):
    # Left current lane line: approaches during the change, then the model relabels it (LaneCrossing).
    y = 1.8
    if self.started_at is not None:
      dt = self.t - self.started_at
      y = 3.0 if dt >= 1.6 else max(0.4, 1.8 - dt)
    line = SimpleNamespace(y=[y])
    return SimpleNamespace(laneLines=[line, line, SimpleNamespace(y=[-1.8]), line])

  def kick(self):
    """Request -> lamp after LAMP_DELAY with a new id; release -> journal flag gone (lamp tail may stay)."""
    want = self.ot is not None and self.ot.lamp_admissible
    if want and self.requested_at is None:
      self.requested_at = self.t
      self.serial += 1
    if not want:
      self.requested_at = None
      self.journal_id = None
    elif self.t - self.requested_at >= LAMP_DELAY:
      self.lamp = True
      self.journal_id = f'ot-{self.serial}'
    self.h.overtake_lane_signal = self.journal_id if self.force_flag is None else self.force_flag
    if self.force_lamp is not None:
      self.lamp = self.force_lamp

  def step(self, seconds=DT_MDL, torque=0., pressed=False, lever=0, prob=None, driver=0, remote=None, **inputs):
    for _ in range(max(1, int(round(seconds / DT_MDL)))):
      self.h.bluetooth_commands.read = lambda allowed=True: remote if allowed else None
      # The overtake sees the driver the way modeld's overtake_io does: lever, direction or a stalk-counter step.
      counter_press = self.stalk_io.update(SimpleNamespace(leftBlinkerStalkCount=self.stalks[0],
                                                           rightBlinkerStalkCount=self.stalks[1]))
      if self.ot is not None:
        self.ot.pre(good(self.t, steering_pressed=pressed, steering_torque=torque, lever=bool(lever or driver or counter_press),
                         lever_right=driver == 2 or bool(counter_press & 2), lamps_dark=not self.lamp, **inputs))
      self.kick()
      cs = SimpleNamespace(canValid=True, leftBlinker=self.lamp, rightBlinker=False, vEgo=V, aEgo=0., trailerConnected=False,
                           steeringTorque=torque, steeringPressed=pressed, turnSignalDriverValid=True, turnSignalDriverDirection=driver,
                           blinkerLever=lever, blinkerLamp=1 if self.lamp else 0, leftBlinkerStalkCount=self.stalks[0],
                           rightBlinkerStalkCount=self.stalks[1],
                           gearShifter='drive', steeringAngleDeg=0.)
      lc_prob = prob if prob is not None else (0.6 if self.h.lane_change_state == LC.laneChangeStarting and
                                               self.started_at is not None and self.t - self.started_at < 2.5 else 0.)
      prev = self.h.lane_change_state
      self.h.update(cs, self.model(), True, lc_prob, self.carrot, SimpleNamespace(), indicator_valid=True, overtake=self.ot)
      if prev != LC.laneChangeStarting and self.h.lane_change_state == LC.laneChangeStarting:
        self.started_at = self.t
      if self.h.lane_change_state == LC.off:
        self.started_at = None
      if self.ot is not None:
        # modeld's own publish step: post() with this frame's DesireHelper result, then modelV2.meta.
        model = log.ModelDataV2.new_message()
        publish_overtake(self.ot, self.h, model.meta)
        self.published.append((model.meta.overtakeState, model.meta.overtakeReason))
      self.t += DT_MDL
    return self

  def warm(self):
    self.step(61., lead=Lead(False))
    return self

  def until(self, cond, limit=40., **kw):
    for _ in range(int(limit / DT_MDL)):
      if cond():
        return self
      self.step(**kw)
    raise AssertionError('condition not reached')


def test_full_overtake_through_desire_helper():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  assert r.h.lane_change_state == LC.preLaneChange and r.h.overtake_origin_id == 'ot-1'
  t_signal = r.t
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting)
  assert r.t - t_signal >= max(100. / V, SIGNAL_MIN_S) - 2 * DT_MDL
  assert r.h.desire == log.Desire.laneChangeLeft
  r.until(lambda: r.ot.state == S.passing)
  assert r.h.lane_change_state == LC.off and r.events[-1]['outcome'] == 'completed'
  # The lamp tail and a still-fresh journal id must not start a second left change.
  r.force_lamp, r.force_flag = True, 'ot-1'
  r.step(3.)
  assert r.h.lane_change_state == LC.off


def test_lit_left_lamp_without_flag_keeps_desire_helper_off():
  r = Rig().warm()
  r.force_flag = ''  # the lamp lights after the request, but Kick never confirms its own frames
  r.until(lambda: r.ot.state == S.armed)
  r.step(1.)
  assert r.lamp and r.h.lane_change_state == LC.off and r.h.overtake_origin_id is None
  r.step(3.)
  assert r.ot.state == S.aborted and r.ot.reason == R.system  # never admitted -> lamp released


def test_flag_without_overtake_request_is_ignored():
  r = Rig(with_overtake=False)
  r.force_lamp, r.force_flag = True, 'ot-9'
  r.step(2.)
  assert r.h.lane_change_state == LC.off


def test_lead_never_bypassed_by_edge_detect_release_or_torque_toward_target():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  t_signal = r.t
  side = r.h.left
  side.lane_line_info_edge_detect = side.lane_change_available_released = True
  side.lane_available_trigger = side.lane_appeared = True
  r.h.next_lane_change = True
  for _ in range(int((SIGNAL_MIN_S - 0.2) / DT_MDL)):
    r.step(torque=600., pressed=True)  # driver steering into the change
    assert r.h.lane_change_state == LC.preLaneChange, r.t - t_signal


def test_bsd_in_signal_holds_then_starts_when_clear():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  r.h.left.bsd_hold_counter = 40
  r.step(6., left_bsd=True)
  assert r.h.lane_change_state == LC.preLaneChange and r.ot.state == S.signal
  r.h.left.bsd_hold_counter = 0
  r.step(5.5)  # T_rear: 5 quiet seconds
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting, limit=2.)


def test_blip_does_not_cancel_but_held_press_does_and_tail_is_not_readmitted():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  r.step(torque=-300., pressed=True)
  r.step()
  assert r.h.lane_change_state == LC.preLaneChange and r.ot.state == S.signal
  r.step(0.15, torque=-300., pressed=True)
  assert r.h.lane_change_state == LC.off and r.ot.state == S.cancelled and r.ot.reason == R.torqueSignal
  r.force_lamp, r.force_flag = True, 'ot-1'  # lamp tail with the old id still in the journal
  r.step(1.)
  assert r.h.lane_change_state == LC.off


def test_bsd_before_crossing_returns_to_origin_lane():
  r = Rig().warm()
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting)
  r.step(0.3)
  assert r.h.crossing.since < 0
  r.step(left_bsd=True)
  assert r.h.lane_change_state == LC.off and r.h.desire == log.Desire.none
  assert r.ot.state == S.aborted and r.ot.reason == R.rear
  assert r.events[-1]['returned'] and r.events[-1]['outcome'] == 'aborted'


def test_bsd_after_crossing_completes_in_new_lane():
  r = Rig().warm()
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting)
  r.until(lambda: r.h.crossing.since >= 0)
  r.step(0.2, left_bsd=True, left_rear_d=6.)
  assert r.h.lane_change_state in (LC.laneChangeStarting, LC.laneChangeFinishing)
  r.until(lambda: r.ot.state == S.passing, left_bsd=True, left_rear_d=6.)
  assert r.events[-1]['outcome'] == 'completed' and r.events[-1]['near_miss']['bsd']


def test_torque_cancel_before_crossing_returns_after_crossing_stays():
  r = Rig().warm()
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting)
  r.step(0.15, torque=-300., pressed=True)
  assert r.h.lane_change_state == LC.off and r.ot.reason == R.torqueMoving

  r2 = Rig().warm()
  r2.until(lambda: r2.h.crossing.since >= 0)
  r2.step(0.15, torque=-300., pressed=True)
  assert r2.h.lane_change_state == LC.off and r2.ot.reason == R.torqueLate
  r2.step(2.2)
  assert r2.events[-1]['cancel']['phase'] == 'late' and not r2.events[-1]['returned']


def test_lever_during_signal_hands_over_to_driver():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  r.step(lever=1)
  assert r.ot.state == S.aborted and r.h.overtake_origin_id is None


def test_disabled_toggle_never_admits():
  r = Rig().warm()
  r.step(30., enabled=False)
  assert r.ot.state == S.off and r.h.lane_change_state == LC.off and r.serial == 0


def test_ordinary_lane_change_keeps_its_cancel_rule():
  r = Rig(with_overtake=False)
  r.h.boundary_indicator.blocked = 0  # no Kick ownership: the lit lamp is the driver's
  r.force_lamp = True
  r.step(0.2)
  assert r.h.lane_change_state in (LC.preLaneChange, LC.laneChangeStarting)
  r.step(torque=-300., pressed=True)
  assert r.h.lane_change_state == LC.off  # unchanged: one opposite frame cancels an ordinary change


def test_bluetooth_left_request_cannot_start_an_overtake_whose_lamp_went_dark():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  r.h.left.bsd_hold_counter = 1  # hold the start back so start_ok is reached while still in preLaneChange
  r.until(lambda: r.ot.start_ok, limit=10.)
  assert r.h.lane_change_state == LC.preLaneChange
  # The lamp and Kick permission are gone; a same-frame Bluetooth laneLeft arrives while start_ok is still true.
  r.h.left.bsd_hold_counter = 0
  r.force_lamp, r.force_flag = False, ''
  for _ in range(10):
    r.step(remote='laneLeft')
    assert r.h.lane_change_state != LC.laneChangeStarting


def test_bluetooth_left_request_alone_never_starts_while_signalling():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  r.force_flag = ''  # permission lost while the lamp stays lit
  for _ in range(int(6. / DT_MDL)):
    r.step(remote='laneLeft')
    assert r.h.lane_change_state != LC.laneChangeStarting or r.h.overtake_origin_id is None


def test_driver_stalk_during_signal_hands_over_to_an_ordinary_lane_change():
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  # One-touch left press: driver direction for three frames, stalk counter advances, then released.
  r.stalks[0] += 1
  r.step(3 * DT_MDL, driver=1)
  assert r.ot.state == S.aborted
  r.step(DT_MDL)
  assert r.h.overtake_origin_id is None and not r.h.blinker_ignore
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting, limit=5.)
  assert r.h.overtake_origin_id is None and r.h.desire == log.Desire.laneChangeLeft


def test_counter_only_stalk_press_during_signal_hands_over():
  """Press and release between model ticks: lever and direction already neutral, only the stalk counter moved."""
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.signal)
  r.stalks[0] += 1
  r.step(DT_MDL)
  assert r.ot.state == S.aborted
  r.step(DT_MDL)
  assert r.h.overtake_origin_id is None and not r.h.blinker_ignore
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting, limit=5.)
  assert r.h.overtake_origin_id is None and r.h.desire == log.Desire.laneChangeLeft


def test_timeout_after_the_crossing_is_logged_as_timeout_not_completed():
  r = Rig().warm()
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting)
  # The model keeps the lane-change probability above the finishing threshold, so DesireHelper never finishes and
  # ends the change at LANE_CHANGE_TIME_MAX instead.
  r.until(lambda: r.h.crossing.since >= 0, prob=0.6)
  r.until(lambda: r.h.lane_change_state == LC.off, limit=15., prob=0.6)
  assert r.ot.state == S.aborted and r.ot.reason == R.timeout
  assert r.events[-1]['outcome'] == 'timeout' and r.events[-1]['t']['crossing'] is not None
  assert all(e['outcome'] != 'completed' for e in r.events)


@pytest.mark.parametrize('how', ['counter', 'direction'])
def test_opposite_stalk_press_while_changing_aborts_the_whole_overtake(how):
  """A right press before the crossing, no steering torque: the overtake ends and DesireHelper drops the automated
  left change (back to the origin lane), not only the Kick lamp lease."""
  r = Rig().warm()
  r.until(lambda: r.h.lane_change_state == LC.laneChangeStarting)
  assert r.h.crossing.since < 0 and r.h.desire == log.Desire.laneChangeLeft
  if how == 'counter':
    r.stalks[1] += 1
    r.step(DT_MDL)
  else:
    r.step(3 * DT_MDL, driver=2)
  assert r.ot.state == S.aborted
  assert r.h.overtake_origin_id is None and r.h.desire != log.Desire.laneChangeLeft
  assert r.events[-1]['outcome'] == 'aborted' and r.events[-1]['returned']


@pytest.mark.parametrize('need_torque', [1, -1])
def test_overtake_never_starts_unless_lane_change_is_signal_only(need_torque):
  """LaneChangeNeedTorque 1 ("Gently push the wheel") wants the driver's nudge, -1 turns lane changes off: the
  overtake must not start a change by itself through the legal signalling lead, with zero steering torque."""
  r = Rig()
  r.h.laneChangeNeedTorque = need_torque
  r.warm()
  for _ in range(int(20. / DT_MDL)):
    r.step()
    assert r.h.lane_change_state != LC.laneChangeStarting
  assert not any(e['t']['start'] for e in r.events)


def test_modeld_publish_step_carries_the_overtake_state_after_desire_helper():
  """Every frame goes through publish_overtake (modeld's step after DesireHelper.update): the published meta follows
  the full overtake, and an abort reason reaches the meta too."""
  r = Rig().warm()
  r.until(lambda: r.ot.state == S.passing)
  states = [s for s, _ in r.published]
  for state in (S.armed, S.signal, S.changing, S.passing):
    assert state in states
  assert states.index(S.armed) < states.index(S.signal) < states.index(S.changing) < states.index(S.passing)
  assert r.published[-1] == (r.ot.state, r.ot.reason)
  r2 = Rig().warm()
  r2.until(lambda: r2.h.lane_change_state == LC.laneChangeStarting)
  r2.stalks[1] += 1
  r2.step(DT_MDL)
  assert r2.published[-1] == (S.aborted, R.system)
