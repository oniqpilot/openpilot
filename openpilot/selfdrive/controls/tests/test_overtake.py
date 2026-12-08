"""Pure-logic and synthetic-trace tests for selfdrive/controls/lib/overtake.py (ticket 2)."""
from dataclasses import replace
import math

import pytest

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib import overtake as ot
from openpilot.selfdrive.controls.lib.overtake import (
  Lead, OvertakeAssist, OvertakeInputs, OvertakeReason as R, OvertakeState as S, Target, TorqueCancel, LaneChangeState as LC,
)

V = 90 * CV.KPH_TO_MS


def good(now, **kw):
  """Every gate passes: expressway, slow lead ahead, quiet left lane."""
  base = {
    'now': now, 'mono_ns': int(now * 1e9), 'enabled': True, 'kick_ready': True, 'v_ego': V, 'v_cruise': 110 * CV.KPH_TO_MS,
    'long_active': True, 'lat_active': True, 'drive': True, 'can_valid': True, 'sensors_valid': True, 'trailer': False, 'radar_valid': True,
    'dm_alert': False, 'lamps_dark': True,
    'lead': Lead(True, d_rel=45., y_rel=0., v_lead=V - 20 * CV.KPH_TO_MS, a_lead=0.),
    'left_targets': (), 'bsd_fresh': True, 'left_bsd': False, 'left_rear_d': 0., 'left_line': 10, 'left_geom': True, 'left_last_lane': False,
    'left_lane_width': 3.5, 'left_edge_dist': 7.0, 'curvature_max': 1 / 5000., 'motorway': True, 'nav_road_category': None,
    'tunnel': False, 'school_zone': False, 'fork_info': 0, 'junction_distance': None, 'route_turn_distance': None,
    # Left rear zone live and empty, a car in the right rear zone (proof that the zones are populated), HDA ready.
    'left_zone_valid': True, 'left_zone_clear': True, 'right_zone_valid': True, 'right_zone_clear': False, 'hda_mode': 2,
  }
  base.update(kw)
  return OvertakeInputs(**base)


class FakeDH:
  """The DesireHelper contract seen from overtake.py: admit the lamp, start on start_ok, drop on drop_change."""
  def __init__(self, admit_after=0.3, cross_after=1.5, finish_after=4.0):
    self.state, self.origin, self.crossing = LC.off, False, -1.
    self.admit_after, self.cross_after, self.finish_after = admit_after, cross_after, finish_after
    self.armed_for = self.started_for = 0.

  def update(self, a: OvertakeAssist):
    end = None
    if a.drop_change:
      self.state, self.origin = LC.off, False
    if self.state == LC.off and a.state == S.armed:
      self.armed_for += DT_MDL
      if self.armed_for >= self.admit_after:
        self.state, self.origin = LC.preLaneChange, True
    elif self.state == LC.preLaneChange and self.origin and a.start_ok:
      self.state, self.started_for = LC.laneChangeStarting, 0.
    elif self.state in (LC.laneChangeStarting, LC.laneChangeFinishing):
      self.started_for += DT_MDL
      if self.started_for >= self.cross_after and self.crossing < 0:
        self.crossing = 0.
      elif self.crossing >= 0:
        self.crossing += DT_MDL
      if self.started_for >= self.finish_after:
        self.state, self.origin, end = LC.off, False, 'finished'
    if self.state == LC.off:
      self.crossing = -1.
    if a.state != S.armed:
      self.armed_for = 0.
    a.post(self.origin, self.state, self.crossing, end)


def run(a, dh, t0, seconds, make=good, **kw):
  t, history = t0, []
  for _ in range(int(round(seconds / DT_MDL))):
    a.pre(make(t, **kw))
    dh.update(a)
    history.append((t, a.state, a.reason, a.start_ok, a.drop_change))
    t += DT_MDL
  return t, history


def until(a, dh, t, cond, limit=30., **kw):
  """Step until cond() holds; bounded so a broken FSM fails instead of hanging."""
  for _ in range(int(limit / DT_MDL)):
    if cond():
      return t
    t, _ = run(a, dh, t, DT_MDL, **kw)
  raise AssertionError('condition not reached')


def warmed(seconds=61.):
  """A fresh assist whose class-speed history and stable timers are already satisfied."""
  a, dh = OvertakeAssist(sink=None), FakeDH()
  # Keep the trigger false while the 60 s class history builds (no slow lead).
  t, _ = run(a, dh, 0., seconds, lead=Lead(False))
  return a, dh, t


def first(history, state):
  return next((t for t, s, *_ in history if s == state), None)


class TestTorqueCancel:
  def test_one_frame_blip_does_not_cancel(self):
    c = TorqueCancel(left=True)
    assert not c.update(True, -300., 0.)
    assert not c.update(False, 0., 0.)
    assert not c.update(True, -300., 0.)
    assert not c.update(True, -300., 0.)  # 2 consecutive frames = 0.1 s, still below 0.15 s

  def test_held_press_cancels_at_three_frames(self):
    c = TorqueCancel(left=True)
    assert [c.update(True, -300., 0.) for _ in range(3)] == [False, False, True]

  def test_strong_torque_cancels_in_two_frames_without_steering_pressed(self):
    c = TorqueCancel(left=True)
    assert not c.update(False, -ot.STRONG_TORQUE, 0.)
    assert c.update(False, -ot.STRONG_TORQUE - 10, 0.)

  def test_same_direction_torque_never_cancels(self):
    c = TorqueCancel(left=True)
    assert not any(c.update(True, 900., 0.) for _ in range(20))

  def test_nan_torque_never_cancels(self):
    c = TorqueCancel(left=True)
    assert not any(c.update(True, math.nan, 0.) for _ in range(5))

  @pytest.mark.parametrize('press_frames,angle_end,expected', [(3, 0., 'short'), (6, 0., 'explicit'), (3, -2.5, 'explicit')])
  def test_label_quality(self, press_frames, angle_end, expected):
    c = TorqueCancel(left=True)
    c.update(False, 0., 0.)
    for k in range(press_frames):
      c.update(True, -300., angle_end * (k + 1) / press_frames)
    assert c.label() == expected


def ready():
  """warmed(), then one frame with the lead present so per-frame lead timers are current."""
  a, dh, t = warmed()
  a.pre(good(t))
  return a, dh, t + DT_MDL


class TestGates:
  def test_all_good_after_warmup_gates_ok(self):
    a, _, t = ready()
    a.pre(good(t))
    assert a.gates_ok, a.blocked_by

  @pytest.mark.parametrize('change,reason', [
    ({'enabled': False}, None),
    ({'kick_ready': False}, 'system'),
    ({'can_valid': False}, 'system'),
    ({'radar_valid': False}, 'system'),
    ({'drive': False}, 'system'),
    ({'trailer': True}, 'system'),
    ({'lat_active': False}, 'lateralLost'),
    ({'dm_alert': True}, 'driverMonitor'),
    ({'motorway': False}, 'roadClass'),
    ({'nav_road_category': 3}, 'roadClass'),
    ({'speed_limit': 60 * CV.KPH_TO_MS}, 'roadClass'),
    ({'speed_limit': math.nan}, 'roadClass'),
    ({'tunnel': True}, 'junction'),
    ({'school_zone': True}, 'junction'),
    ({'fork_info': 2}, 'junction'),
    ({'junction_distance': 900.}, 'junction'),
    ({'junction_distance': math.nan}, 'junction'),
    ({'route_turn_distance': 1500.}, 'junction'),
    ({'left_line': 11}, 'solidLine'),
    ({'left_line': 21}, 'solidLine'),
  ])
  def test_failures_fail_closed(self, change, reason):
    a, _, t = ready()
    ok, hard = a.gates(good(t, **change), 'active')
    assert not ok
    if reason is not None:
      assert hard == reason

  def test_nav_category_agreeing_and_known_high_limit_pass(self):
    a, _, t = ready()
    assert a.gates(good(t, nav_road_category=1, speed_limit=100 * CV.KPH_TO_MS), 'active')[0]

  @pytest.mark.parametrize('change,blocked', [
    ({'v_ego': 105 * CV.KPH_TO_MS}, 'speed'),
    ({'v_ego': 65 * CV.KPH_TO_MS}, 'speed'),
    ({'left_targets': (Target(20., 0.),)}, 'front'),
    ({'left_targets': (Target(60., -10.),)}, 'front'),          # closes inside the gap within 3 s
    ({'left_targets': (Target(80., 0., V - 20 * CV.KPH_TO_MS),)}, 'front'),  # left lane not faster than our lead + 10
    ({'left_targets': (Target(math.nan, 0.),)}, 'front'),
    ({'curvature_max': 1 / 1000.}, 'curvature'),
    ({'curvature_max': math.nan}, 'curvature'),
  ])
  def test_soft_blocks(self, change, blocked):
    a, _, t = ready()
    ok, hard = a.gates(good(t, **change), 'active')
    assert not ok and hard is None and a.blocked_by == blocked

  def test_rear_reading_or_stale_bsd_blocks_until_five_quiet_seconds(self):
    a, dh, t = warmed()
    for change in ({'left_bsd': True}, {'bsd_fresh': False}, {'left_zone_clear': False},  # a car in the left rear zone
                   {'left_zone_valid': False, 'left_zone_clear': False},  # zone source stale / never attached
                   {'hda_mode': 0}, {'hda_mode': 1}):  # stock HDA not ready: zones unpopulated
      t, _ = run(a, dh, t, 0.5, **change)
      t, hist = run(a, dh, t, 4.9)
      assert not a.gates(good(t), 'active')[0] and a.blocked_by == 'rear'
      t, _ = run(a, dh, t, 0.2)
      assert a.gates(good(t), 'active')[0]

  def test_zero_distance_from_an_absent_zone_is_not_clear(self):
    # The original gap: leftRearLongDist reads 0 when the zone source was never attached or went stale.
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 30., left_rear_d=0., left_zone_valid=False, left_zone_clear=False)
    assert not a.gates(good(t, left_zone_valid=False, left_zone_clear=False), 'active')[0] and a.blocked_by == 'rear'

  def test_zones_must_have_shown_a_reading_this_drive(self):
    a, dh = OvertakeAssist(), FakeDH()
    quiet = {'right_zone_clear': True}  # both zones empty for the whole drive: no proof they are populated
    t, hist = run(a, dh, 0., 120., **quiet)
    assert first(hist, S.armed) is None and a.blocked_by == 'rear'
    t, _ = run(a, dh, t, 0.05)  # one right-rear reading proves the zones are live
    t, hist = run(a, dh, t, 30., **quiet)
    assert first(hist, S.armed) is not None

  def test_hda_drop_before_crossing_aborts_rear_and_returns(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, hist = run(a, dh, t, 12.5)
    assert a.state == S.changing and dh.crossing < 0
    t, hist = run(a, dh, t, 0.05, hda_mode=0)
    assert a.state == S.aborted and a.reason == R.rear and hist[-1][4] and events[-1]['returned']
    assert events[-1]['ctx_start']['hda_mode'] == 2 and events[-1]['ctx_start']['left_zone_clear'] is True

  def test_class_needs_sixty_seconds_of_expressway_speed(self):
    a, dh = OvertakeAssist(), FakeDH()
    t, _ = run(a, dh, 0., 59., lead=Lead(False))
    assert not a.road_class(good(t))
    t, _ = run(a, dh, t, 1.5, lead=Lead(False))
    assert a.road_class(good(t))
    t, _ = run(a, dh, t, 0.1, lead=Lead(False), v_ego=60 * CV.KPH_TO_MS)
    assert not a.road_class(good(t))

  def test_lead_drifting_left_or_car_beside_lead_blocks(self):
    a, dh, t = warmed()
    for k in range(10):
      a.pre(good(t + k * DT_MDL, lead=Lead(True, 45., 0.1 * k, V - 6., 0.)))
    assert not a.gates(good(t + 0.5, lead=Lead(True, 45., 0.9, V - 6., 0.)), 'active')[0]
    a2, _, t2 = ready()
    assert not a2.gates(good(t2, left_targets=(Target(50., 6., V + 5),)), 'active')[0]


class TestTrace:
  def test_full_overtake_respects_legal_lead_and_completes(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, hist = run(a, dh, t, 30.)
    t_armed, t_signal, t_change, t_pass = (first(hist, s) for s in (S.armed, S.signal, S.changing, S.passing))
    assert None not in (t_armed, t_signal, t_change, t_pass)
    assert t_armed - hist[0][0] >= ot.TRIGGER_HOLD_S - DT_MDL
    # 100 m at 25 m/s = 4.0 s > 3.0 s minimum
    assert t_change - t_signal >= 100. / V - 2 * DT_MDL
    assert t_change - t_signal >= ot.SIGNAL_MIN_S
    assert events and events[0]['outcome'] == 'completed' and events[0]['t']['crossing'] is not None
    assert events[0]['ctx_start'] is not None and events[0]['cancel'] is None
    assert first([h for h in hist if h[0] > t_pass], S.watch) is not None

  def test_slow_speed_signal_waits_for_three_seconds(self):
    a, dh, t = warmed()
    slow = {'v_ego': 72 * CV.KPH_TO_MS, 'lead': Lead(True, 45., 0., 52 * CV.KPH_TO_MS, 0.), 'v_cruise': 95 * CV.KPH_TO_MS}
    t, hist = run(a, dh, t, 25., **slow)
    t_signal, t_change = first(hist, S.signal), first(hist, S.changing)
    assert t_change - t_signal >= max(100. / slow['v_ego'], 3.0) - 2 * DT_MDL

  def test_soft_gate_waits_then_starts_the_first_ok_frame(self):
    a, dh, t = warmed()
    t, hist = run(a, dh, t, 8.6)
    assert a.state == S.signal
    t, hist = run(a, dh, t, 5., left_targets=(Target(25., 0.),))  # front-left gap too small: keep signalling
    assert a.state == S.signal and not any(h[3] for h in hist)
    t, hist = run(a, dh, t, 1.)
    assert first(hist, S.changing) is not None

  def test_timeout_aborts_and_turns_lamp_off(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, _ = run(a, dh, t, 8.6)
    t, hist = run(a, dh, t, 13., left_targets=(Target(25., 0.),))
    assert a.state == S.aborted and a.reason == R.timeout and not a.lamp_admissible
    assert events[-1]['outcome'] == 'timeout'
    t, hist = run(a, dh, t, 2.1)
    assert a.state == S.watch and a.reason == R.none

  def test_hard_gate_aborts_signal(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.1, left_line=11)
    assert a.state == S.aborted and a.reason == R.solidLine and dh.state == LC.off

  def test_lead_pulling_away_is_lead_gone(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.1, lead=Lead(True, 45., 0., 29., 0.))  # within Δ/2 of the 110 km/h target
    assert a.state == S.aborted and a.reason == R.leadGone

  def test_torque_cancel_in_signal(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.05, steering_pressed=True, steering_torque=-300.)
    assert a.state == S.signal  # one blip is not a cancel
    t, _ = run(a, dh, t, 0.05)
    t, _ = run(a, dh, t, 0.15, steering_pressed=True, steering_torque=-300.)
    assert a.state == S.cancelled and a.reason == R.torqueSignal and dh.state == LC.off
    t, _ = run(a, dh, t, 0.3, steering_pressed=True, steering_torque=-300.)  # still pressing: measured for the label
    t, _ = run(a, dh, t, 2.)
    assert events[-1]['outcome'] == 'cancelled'
    assert events[-1]['cancel']['phase'] == 'signal' and events[-1]['cancel']['label_quality'] == 'explicit'
    assert a.state == S.watch

  def test_cancel_cooldown_and_two_cancels_end_the_drive(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.15, steering_pressed=True, steering_torque=-300.)
    assert a.state == S.cancelled
    t_cancel = t
    t, hist = run(a, dh, t, 100.)
    assert first(hist, S.armed) is None  # 180 s cooldown
    t = until(a, dh, t, lambda: a.state == S.signal, limit=120.)
    assert t - t_cancel >= ot.COOLDOWN_CANCEL_S
    t, _ = run(a, dh, t, 0.15, steering_pressed=True, steering_torque=-300.)
    assert a.state == S.cancelled and a.off_for_drive
    t, hist = run(a, dh, t, 400.)
    assert first(hist, S.armed) is None

  def test_cancelled_place_is_suppressed_for_the_drive(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 8.6, place=(1, 2))
    t, _ = run(a, dh, t, 0.15, place=(1, 2), steering_pressed=True, steering_torque=-300.)
    a.cancels = []  # only the place rule is under test here
    t, hist = run(a, dh, t, 300., place=(1, 2))
    assert first(hist, S.armed) is None
    t, hist = run(a, dh, t, 20., place=(1, 3))
    assert first(hist, S.armed) is not None

  def _changing(self, **dh_kw):
    events = []
    a, _, t = warmed()
    dh = FakeDH(**dh_kw)
    a.sink = events.append
    t, hist = run(a, dh, t, 30., make=lambda now, **kw: good(now, **kw))
    return a, dh, t, events

  def test_bsd_before_crossing_aborts_returns_and_cools_down(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, hist = run(a, dh, t, 12.5)
    assert a.state == S.changing and dh.crossing < 0
    t, hist = run(a, dh, t, 0.05, left_bsd=True)
    assert a.state == S.aborted and a.reason == R.rear and hist[-1][4] and dh.state == LC.off
    assert events[-1]['outcome'] == 'aborted' and events[-1]['abort_reason'] == 'rear' and events[-1]['returned']
    t_abort = t
    t, hist = run(a, dh, t, 20.)
    assert first(hist, S.armed) is None  # cooldown, and the trigger must hold again
    t = until(a, dh, t, lambda: a.state == S.armed, limit=200.)
    assert t - t_abort >= max(ot.COOLDOWN_ATTEMPT_S, ot.COOLDOWN_OVERTAKE_S - 15.)

  @pytest.mark.parametrize('fault,reason', [
    ({'kick_ready': False}, 'system'), ({'can_valid': False}, 'system'), ({'radar_valid': False}, 'system'),
    ({'dm_alert': True}, 'driverMonitor'),
  ])
  def test_system_failure_before_crossing_aborts_and_returns(self, fault, reason):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, hist = run(a, dh, t, 12.5)
    assert a.state == S.changing and dh.crossing < 0
    t, hist = run(a, dh, t, 0.05, **fault)
    assert a.state == S.aborted and a.reason == getattr(R, reason) and hist[-1][4] and dh.state == LC.off
    assert events[-1]['abort_reason'] == reason and events[-1]['returned']

  def test_signal_phase_abort_is_not_a_return(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.05, tunnel=True)
    assert events[-1]['outcome'] == 'aborted' and events[-1]['abort_reason'] == 'junction' and not events[-1]['returned']

  def test_front_target_inside_one_second_before_crossing_aborts(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 12.5)
    assert a.state == S.changing
    t, _ = run(a, dh, t, 0.05, left_targets=(Target(V * 0.8, -5.),))
    assert a.state == S.aborted and a.reason == R.front

  def test_bsd_after_crossing_completes(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, _ = run(a, dh, t, 12.5)
    t = until(a, dh, t, lambda: dh.crossing >= 0)
    t, hist = run(a, dh, t, 5., left_bsd=True, left_rear_d=4.0)
    assert first(hist, S.passing) is not None and first(hist, S.aborted) is None
    assert events[-1]['outcome'] == 'completed'
    assert events[-1]['near_miss'] == {'bsd': True, 'zone': True, 'min_rear_d': 4.0}

  @pytest.mark.parametrize('crossed', [False, True])
  def test_torque_cancel_while_moving(self, crossed):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, _ = run(a, dh, t, 12.5)
    if crossed:
      t = until(a, dh, t, lambda: dh.crossing >= 0)
    t, _ = run(a, dh, t, 0.15, steering_pressed=True, steering_torque=-300.)
    assert a.state == S.cancelled and a.reason == (R.torqueLate if crossed else R.torqueMoving)
    t, _ = run(a, dh, t, 2.1)
    assert events[-1]['cancel']['phase'] == ('late' if crossed else 'moving')
    assert events[-1]['returned'] is (not crossed)

  def test_brake_during_change_is_logged_not_handled(self):
    events = []
    a, dh, t = warmed()
    a.sink = events.append
    t, _ = run(a, dh, t, 12.5)
    t, _ = run(a, dh, t, 0.5, brake=True, long_active=False)
    assert a.state == S.changing
    t, _ = run(a, dh, t, 5.)
    assert events[-1]['outcome'] == 'completed' and events[-1]['brake_during']

  def test_lamp_never_admitted_aborts(self):
    a, _, t = warmed()
    dh = FakeDH(admit_after=10.)
    t, hist = run(a, dh, t, 12.)
    assert first(hist, S.armed) is not None and a.state in (S.aborted, S.watch)
    assert first(hist, S.signal) is None

  def test_toggle_off_mid_signal_aborts_then_off(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.05, enabled=False)
    assert a.state == S.aborted and a.reason == R.system and not a.lamp_admissible
    t, _ = run(a, dh, t, 2.1, enabled=False)
    assert a.state == S.off

  def test_disabled_never_leaves_off(self):
    a, dh = OvertakeAssist(), FakeDH()
    t, hist = run(a, dh, 0., 120., enabled=False)
    assert {s for _, s, *_ in hist} == {S.off} and not any(h[3] for h in hist)

  def test_recent_driver_input_and_lit_lamp_block_arming(self):
    for change in ({'lever': True}, {'steering_pressed': True, 'steering_torque': 50.}, {'brake': True}, {'lamps_dark': False}):
      a, dh, t = warmed()
      t, hist = run(a, dh, t, 12., **change)
      assert first(hist, S.armed) is None, change

  def test_lever_during_signal_aborts(self):
    a, dh, t = warmed()
    t, _ = run(a, dh, t, 8.6)
    t, _ = run(a, dh, t, 0.05, lever=True)
    assert a.state == S.aborted and dh.state == LC.off

  def test_never_overtakes_above_the_set_speed_trigger(self):
    a, dh, t = warmed()
    # set 95 km/h: a lead at 82 km/h is only 13 km/h short of the target, below Δ = 15 km/h
    t, hist = run(a, dh, t, 20., v_cruise=95 * CV.KPH_TO_MS, lead=Lead(True, 45., 0., 82 * CV.KPH_TO_MS, 0.))
    assert first(hist, S.armed) is None

  def test_unknown_inputs_fail_closed(self):
    a, dh = OvertakeAssist(), FakeDH()
    t, hist = run(a, dh, 0., 120., make=lambda now, **kw: replace(OvertakeInputs(now=now), enabled=True))
    assert first(hist, S.armed) is None


def test_event_id_is_random_not_a_timestamp():
  events = []
  a, dh = OvertakeAssist(sink=events.append), FakeDH()
  t, _ = run(a, dh, 0., 61., lead=Lead(False))
  for _ in range(2):
    t = until(a, dh, t, lambda: a.state == S.passing)
    t, _ = run(a, dh, t, ot.COOLDOWN_OVERTAKE_S + 5., lead=Lead(False))
  assert len(events) == 2 and events[0]['id'] != events[1]['id']
  for e in events:
    assert str(e['t']['armed'] // 1000) not in e['id'] and len(e['id']) == 16
