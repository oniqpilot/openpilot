"""Brake feedback against simple brakes: weak, late, noisy, bumpy, downhill. Checked on LongControl's output, the request sent to the car."""
import math
from collections import deque
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.structs import car
from openpilot.common.realtime import DT_CTRL
from openpilot.oniq.long import brake_feedback
from openpilot.oniq.long.brake_feedback import CAP, BrakeFeedback
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState

LIMITS = (-3.5, 2.0)


def make_control(fingerprint=HYUNDAI.HYUNDAI_IONIQ_9, op_long=True, stored=True):
  CP = car.CarParams.new_message(carFingerprint=str(fingerprint), openpilotLongitudinalControl=op_long)
  CP.longitudinalTuning.kiBP, CP.longitudinalTuning.kiV = [0.], [0.]
  with patch.object(brake_feedback, 'Params', lambda: SimpleNamespace(get=lambda _: stored)):
    return LongControl(CP)


def drive(request, control=None, gain=1.0, delay=0.0, slope=0.0, disturbance=lambda t: 0.0, seconds=4.0, v=15.0, brake=lambda t: False,
          gas=lambda t: False, raw=lambda t, v: v):
  """Brakes from v with the plan request(t); returns the correction (sent minus plan) at every frame, and the speeds."""
  control = control or make_control()
  pipe = deque([0.0] * (int(delay / DT_CTRL) + 1))
  accel, added, speeds = 0.0, [], []
  for i in range(int(seconds / DT_CTRL)):
    t = i * DT_CTRL
    CS = SimpleNamespace(vEgo=v, vEgoRaw=raw(t, v), aEgo=accel + disturbance(t), brakePressed=brake(t), gasPressed=gas(t),
                         cruiseState=SimpleNamespace(standstill=False))
    sent = control.update(True, CS, request(t), False, LIMITS)
    added.append(sent - request(t))
    speeds.append(v)
    pipe.append(sent)
    accel += (gain * pipe.popleft() + slope - accel) * DT_CTRL / 0.1
    v = max(0.0, v + accel * DT_CTRL)
  return np.array(added), np.array(speeds)


def ramp(level, start=0.5, jerk=1.5):
  return lambda t: max(level, -jerk * max(0.0, t - start))


def test_normal_brake_is_left_alone():
  added, _ = drive(ramp(-2.0))
  assert np.abs(added).max() < 0.02


def test_weak_brake_gets_most_of_the_missing_part():
  added, _ = drive(ramp(-2.0), gain=0.75, seconds=5)
  assert added.min() < -0.3
  assert added.min() >= -CAP - 1e-6


def test_late_brake_does_not_wind_up():
  for delay in (0.3, 0.6):
    added, _ = drive(ramp(-2.0), delay=delay)
    assert added.min() > -0.1, delay


def test_weak_and_late_brake_is_helped():
  added, _ = drive(ramp(-2.0), gain=0.8, delay=0.6, seconds=5)
  assert added.min() < -0.2


def test_only_adds_braking_and_is_capped():
  for kw in ({'gain': 0.3}, {'gain': 1.4}, {'slope': 1.0}, {'slope': -1.0}, {'delay': 1.2}):
    added, _ = drive(ramp(-1.5), seconds=5, v=30.0, **kw)
    assert added.max() <= 1e-6, kw
    assert added.min() >= -CAP - 1e-6, kw


def test_output_keeps_the_accel_limit():
  request = ramp(-3.4)
  added, _ = drive(request, gain=0.5, v=30.0)
  assert min(a + request(i * DT_CTRL) for i, a in enumerate(added)) >= LIMITS[0] - 1e-6


def test_uphill_adds_nothing_and_downhill_is_helped():
  assert drive(ramp(-1.5), slope=-0.5)[0].min() > -0.02
  assert drive(ramp(-1.5), slope=0.5)[0].min() < -0.2


def test_noise_and_one_bump_add_little():
  rng = np.random.default_rng(0)
  assert drive(ramp(-1.5), disturbance=lambda t: rng.normal(0, 0.5))[0].min() > -0.05
  added, _ = drive(ramp(-1.5), disturbance=lambda t: 3.0 if 2.0 < t < 2.2 else 0.0, seconds=6)
  assert added.min() > -0.35  # a hard 0.2 s bump
  assert added[-1] > -0.1  # and it is given back


def test_correction_changes_without_jerk():
  request = lambda t: -2.0 if t < 3 else -0.9  # noqa: E731  still firm enough to carry the whole correction
  added, _ = drive(request, gain=0.7, seconds=6)
  step = np.diff(added) / DT_CTRL
  assert step.min() >= -brake_feedback.APPLY_JERK - 1e-6
  assert step.max() <= brake_feedback.RELEASE_JERK + 1e-6


def test_never_adds_more_than_the_plan_asks_for():
  for gain, delay, firm in ((0.6, 0.1, -1.5), (0.8, 0.6, -2.5)):
    for light in (-0.01, -0.05, -0.15, -0.3):
      added, _ = drive(lambda t, firm=firm, light=light: firm if t < 6 else light, gain=gain, delay=delay, seconds=8, v=25.0)
      first = int(6 / DT_CTRL)
      assert added[first - 1] < -0.4
      assert added[first:].min() >= light - 1e-6, (gain, light)


def test_gone_at_the_end_of_the_stop():
  added, speeds = drive(ramp(-1.0), gain=0.7, seconds=8, v=5.0)
  assert added.min() < -0.1
  crawl = (speeds < 0.1)
  assert crawl.any() and np.abs(added[crawl]).max() < 0.15
  assert abs(added[-1]) < 0.02


def test_given_back_when_the_request_ends():
  added, _ = drive(lambda t: -2.0 if t < 3 else 0.5, gain=0.7, seconds=5)
  assert added.min() < -0.2
  assert added[-1] == 0.0


def test_dropped_on_the_first_frame_without_a_braking_request():
  for release in (0.0, 0.2):
    control = make_control()
    assert brake_at(control, -1.5, 15.0, -0.9, 400)[-1] < -2.1
    assert (brake_at(control, release, 15.0, -0.9, 50) == release).all()
    assert (brake_at(control, -0.5, 15.0, -0.5, 50) == -0.5).all()  # nothing comes back with the next light braking


def test_driver_pedals_clear_it():
  for pedal in ('brake', 'gas'):
    added, _ = drive(ramp(-2.0), gain=0.7, seconds=3.2, **{pedal: lambda t: t >= 3.0})
    assert added[295] < -0.1, pedal
    assert np.abs(added[300:]).max() < 1e-6, pedal


def test_disengaging_clears_it():
  control = make_control()
  drive(ramp(-2.0), control=control, gain=0.7)
  assert control.brake_feedback.added < 0
  CS = SimpleNamespace(vEgo=10., vEgoRaw=10., aEgo=0., brakePressed=False, gasPressed=False, cruiseState=SimpleNamespace(standstill=False))
  assert control.update(False, CS, -1.0, False, LIMITS) == 0.0
  assert control.brake_feedback.added == 0.0


def test_stop_hold_clears_it_and_a_creep_starts_from_zero():
  control = make_control()
  drive(ramp(-2.0), control=control, gain=0.7)
  assert control.brake_feedback.added < 0
  CS = SimpleNamespace(vEgo=0., vEgoRaw=0., aEgo=0., brakePressed=False, gasPressed=False, cruiseState=SimpleNamespace(standstill=False))
  control.update(True, CS, -0.5, True, LIMITS)
  assert control.long_control_state == LongCtrlState.stopping
  assert control.brake_feedback.added == control.brake_feedback.shortfall == 0.0
  CS.vEgo = 0.5
  assert control.update(True, CS, 0.3, False, LIMITS) == 0.3


def test_correction_is_given_back_once_a_late_brake_answers():
  # Known limit: beyond WINDOW a late brake looks weak, so braking is added for a while. It must not stay.
  added, _ = drive(ramp(-2.0), delay=1.2, seconds=7, v=30.0)
  assert -CAP - 1e-6 <= added.min() < 0
  assert added[-1] > 0.5 * added.min()


def test_weak_brake_ends_near_the_plan_and_not_above_it():
  request, gain = -2.0, 0.8
  added, _ = drive(ramp(request), gain=gain, seconds=7, v=30.0)
  delivered = gain * (request + added[-1])
  assert request - 0.1 < delivered < request + 0.2


def brake_at(control, request, v, accel, frames, raw=None, stop=False):
  """Feeds measurements that do not answer the request; returns what is sent each frame."""
  sent = []
  for i in range(frames):
    CS = SimpleNamespace(vEgo=v, vEgoRaw=v + 1e-3 * (i % 2) if raw is None else raw, aEgo=accel, brakePressed=False, gasPressed=False,
                         cruiseState=SimpleNamespace(standstill=False))
    sent.append(control.update(True, CS, request, stop, LIMITS))
  return np.array(sent)


def test_frozen_wheel_speeds_add_nothing():
  sent = brake_at(make_control(), -1.0, 10.0, 0.0, 400, raw=10.0)
  assert (sent == -1.0).all()


def test_speed_that_freezes_later_releases_the_correction_without_a_step():
  control = make_control()
  before = brake_at(control, -1.0, 10.0, -0.7, 200)[-1]
  assert before < -1.1
  sent = brake_at(control, -1.0, 10.0, -0.7, 300, raw=10.0)
  assert sent.min() > before - 0.15  # nothing learned beyond the first 0.3 s
  assert np.diff(sent).max() <= brake_feedback.RELEASE_JERK * DT_CTRL + 1e-6
  assert (sent[250:] == -1.0).all()


def test_steady_speed_within_one_wheel_step_keeps_the_correction():
  # A 70% brake that just balances a downhill: fresh readings, but the same 0.03125 km/h step for a while
  step = 0.03125 / 3.6
  added, _ = drive(lambda t: -0.6, gain=0.7, slope=0.9, seconds=20, v=6.0, raw=lambda t, v: round(v / step) * step)
  most = 0.6  # as much as the plan itself asks for
  assert added.min() < -most + 1e-6
  first = int(np.argmin(added))
  assert np.diff(added).max() <= brake_feedback.RELEASE_JERK * DT_CTRL + 1e-6
  assert added[first:].max() < -most + 0.3


def test_correction_shrinks_with_an_easing_plan():
  control = make_control()
  assert brake_at(control, -2.8, 20.0, -1.85, 300)[-1] == -3.5
  sent = brake_at(control, -1.5, 20.0, -2.45, 60)  # the brake still answers the old request
  assert abs(sent[-1] - (-1.5 - CAP * 1.5 / 2.8)) < 0.02
  assert np.diff(sent).max() <= brake_feedback.RELEASE_JERK * DT_CTRL + 1e-6
  assert brake_at(control, -1.5, 20.0, -2.45, 100)[-1] > -1.55  # and it goes once the brake has answered the new one


def test_weak_and_late_brake_keeps_its_correction_through_an_easing_plan():
  def request(t):
    return -2.8 if t < 4 else max(-2.8, min(-1.5, -2.8 + 2.6 * (t - 4)))
  added, _ = drive(request, gain=0.75, delay=0.6, seconds=7, v=30.0)
  assert added[450:].max() < -0.2
  assert added[-1] < -0.3


def test_small_request_ripple_does_not_wear_the_correction_down():
  control = make_control()
  brake_at(control, -1.5, 20.0, -1.05, 300)
  before = control.brake_feedback.shortfall
  for i in range(100):
    brake_at(control, -1.5 + 0.04 * (i % 2), 20.0, -1.42, 1)
  assert control.brake_feedback.shortfall > before - 0.02


def test_speed_filter_reset_clears_the_correction():
  control = make_control()
  assert brake_at(control, -1.0, 10.0, -0.5, 300)[-1] < -1.3
  assert brake_at(control, -1.0, 12.2, 0.0, 1)[0] == -1.0


def test_the_cars_own_braking_clears_the_correction():
  control = make_control()
  assert brake_at(control, -1.0, 10.0, -0.5, 300)[-1] < -1.3
  assert brake_at(control, -1.0, 10.0, -3.0, 40)[-1] == -1.0
  assert (brake_at(control, -1.0, 10.0, -0.5, 50) == -1.0).all()  # a fresh window first


def test_nothing_is_learned_at_the_accel_limit():
  control = make_control()
  assert (brake_at(control, LIMITS[0], 20.0, -3.0, 300) == LIMITS[0]).all()
  assert brake_at(control, -2.5, 20.0, -3.0, 1)[0] == -2.5


def test_stop_hold_starts_from_the_plan_request():
  control = make_control()
  assert brake_at(control, -2.0, 5.0, -1.2, 300)[-1] < -2.4
  assert (brake_at(control, -2.0, 0.2, -1.2, 100, stop=True) >= -2.0 - DT_CTRL).all()


def test_a_failing_log_does_not_keep_the_correction():
  control = make_control()
  brake_at(control, -1.0, 10.0, -0.5, 300)
  with patch.object(brake_feedback.cloudlog, 'event', side_effect=OSError):
    control.reset()
  assert control.brake_feedback.added == control.brake_feedback.shortfall == 0.0


def logged(**kw):
  events = []
  with patch.object(brake_feedback.cloudlog, 'event', lambda name, **fields: events.append((name, fields))):
    control = make_control()
    added, speeds = drive(control=control, **kw)
    control.reset()
  return events, added, speeds


def test_one_log_event_per_correction_with_amounts_and_ending():
  events, added, _ = logged(request=lambda t: -2.0 if t < 3 else 0.5, gain=0.7, seconds=5)
  (name, e), = events
  assert name == "oniq_brake_feedback"
  assert e['end'] == "released"
  assert abs(e['added_peak'] - added.min()) < 0.01
  assert abs(e['seconds'] - np.count_nonzero(added)*DT_CTRL) < 0.2
  assert e['request_at_peak'] == -2.0
  assert -2.0 < e['accel_at_peak'] < -1.0


def test_log_names_the_driver_and_the_stop():
  for pedal in ('brake', 'gas'):
    events, _, _ = logged(request=ramp(-2.0), gain=0.7, seconds=3.2, **{pedal: lambda t: t >= 3.0})
    assert [e['end'] for _, e in events] == [f"{pedal} pedal"]
  events, _, _ = logged(request=ramp(-1.0), gain=0.7, seconds=8, v=5.0)
  assert events[-1][1]['v_end'] < 0.5


def test_no_log_when_the_brake_is_normal():
  assert logged(request=ramp(-2.0))[0] == []


def test_bad_measurement_leaves_the_request():
  f = BrakeFeedback()
  assert f.update(-1.0, 10.0, 10.0, math.nan, LIMITS[0]) == -1.0
  assert f.update(-1.0, 10.0, 10.0, -1.0, LIMITS[0]) == -1.0


def test_on_unless_a_zero_is_stored():
  assert make_control(stored=None).brake_feedback is not None
  assert make_control(stored=True).brake_feedback is not None
  assert make_control(stored=False).brake_feedback is None

  def broken():
    raise OSError("no params")
  with patch.object(brake_feedback, 'Params', broken):
    assert brake_feedback.feedback_enabled()


def test_other_cars_and_stock_cruise_are_untouched():
  assert make_control(fingerprint=HYUNDAI.HYUNDAI_IONIQ_5).brake_feedback is None
  assert make_control(op_long=False).brake_feedback is None
