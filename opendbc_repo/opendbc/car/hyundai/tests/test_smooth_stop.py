import gzip
import hashlib
import json
import os
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.car.hyundai.stopping import (
  CanfdStopping, SmoothInputs, StopPhase, DT, ENTRY_SPEED, STOP_SPEED, SMOOTH_END_DECEL, SMOOTH_APPLY_JERK, SMOOTH_RELEASE_JERK,
  SMOOTH_HANDOFF_SPEED, SMOOTH_SETTLE_TIME, SMOOTH_MAX_TIME, SMOOTH_MIN_LEAD_GAP, SMOOTH_MIN_LEAD_DIST, SMOOTH_MAX_GRADE, glide_distance, smooth_gain,
)
from opendbc.car.hyundai.tests.stop_replay import load_stops, replay
from opendbc.car.hyundai.tests.test_stopping import make_car_controller, make_cs, send
from opendbc.car import structs

BASELINE = os.path.join(os.path.dirname(__file__), "data", "recorded_stops_20261212_baseline.json.gz")


def inputs(**overrides):
  args = dict(a_ego=-0.4, standstill=False, soft_hold=False, fcw=False, lead_status=False,
              lead_distance=float("inf"), lead_speed=0.0)
  args.update(overrides)
  return SmoothInputs(**args)


def smooth_controller(grade=0.1):
  controller = CanfdStopping()
  controller.smooth_enabled = True
  controller.grade = grade
  return controller


def step(controller, speed, previous_value, smooth=None, **overrides):
  args = dict(active=True, requested=True, speed=speed, held=False, accel=-0.5, previous_value=previous_value,
              jerk_u=2.0, jerk_l=1.0, smooth=smooth if smooth is not None else inputs())
  args.update(overrides)
  return controller.update(**args)


def glide(controller, v0, a0, tau=0.0, smooth_for=None, max_time=8.0):
  """Run a stop from (v0, a0) with a first-order plant; returns (values, speeds, accels, final command)."""
  v, a_veh, prev = v0, a0, a0
  values, speeds, accels = [], [], []
  cmd = None
  for i in range(int(max_time / DT)):
    smooth = smooth_for(i, v, a_veh) if smooth_for else inputs(a_ego=a_veh, standstill=v <= 0.05)
    cmd = step(controller, v, prev, smooth)
    if cmd.stop_req:
      break
    prev = cmd.value
    values.append(prev)
    speeds.append(v)
    accels.append(a_veh)
    a_veh = prev if tau == 0.0 else a_veh + (prev - a_veh) * DT / (tau + DT)
    v = max(0.0, v + a_veh * DT)
  return np.array(values), np.array(speeds), np.array(accels), cmd


AREQ_LSB = 0.01  # SCC_CONTROL aReqValue resolution


def assert_jerk_envelope(values, key=""):
  """The glide on the wire: whole 0.01 m/s^2 steps that, over any interval, add braking no faster than
  SMOOTH_APPLY_JERK and release it no faster than SMOOTH_RELEASE_JERK, give or take one resolution step.
  A single 0.01 step in one 20 ms frame (0.5 m/s^3) is the smallest change the packet can carry."""
  values = np.asarray(values, dtype=float)
  t = np.arange(len(values)) * DT
  for i in range(len(values)):
    span = t[i:] - t[i]
    assert np.all(values[i:] - values[i] >= -SMOOTH_APPLY_JERK * span - AREQ_LSB - 1e-9), key
    assert np.all(values[i:] - values[i] <= SMOOTH_RELEASE_JERK * span + AREQ_LSB + 1e-9), key


ENTRIES = [(v0, a0) for v0 in (0.2, 0.4, ENTRY_SPEED) for a0 in (-1.2, -0.8, -0.5, -0.3, -0.12, -0.02)]


@pytest.mark.parametrize("v0,a0", ENTRIES)
def test_glide_is_jerk_limited_and_never_adds_braking_suddenly(v0, a0):
  values, _, _, cmd = glide(smooth_controller(), v0, a0, tau=0.3)
  assert len(values) > 0 and cmd.stop_req == 1
  assert_jerk_envelope(np.r_[a0, values])
  t = np.arange(1, len(values) + 1) * DT
  assert np.all(values >= a0 - SMOOTH_APPLY_JERK * t - 1e-9)  # never more braking than the limited ramp allows
  assert values.max() <= 0.0


@pytest.mark.parametrize("v0,a0", ENTRIES)
def test_glide_ends_near_target_decel_or_never_worse(v0, a0):
  values, speeds, accels, cmd = glide(smooth_controller(), v0, a0, tau=0.3)
  assert cmd.stop_req == 1 and cmd.value == 0.0
  assert speeds[-1] <= SMOOTH_HANDOFF_SPEED  # handed over at STOP_SPEED or after settling below this
  applied_at_stop = -accels[-1]  # what the car is stopping on when the glide hands over
  assert applied_at_stop <= max(-a0, SMOOTH_END_DECEL + 0.05)  # never more braking at standstill than at entry
  # Enough speed left to release from the entry braking at SMOOTH_RELEASE_JERK: ends near the target.
  release_time = max(0.0, -a0 - 0.3) / SMOOTH_RELEASE_JERK
  if v0 / max(-a0, 0.1) > release_time + 0.5:
    assert SMOOTH_END_DECEL - 0.01 <= applied_at_stop <= SMOOTH_END_DECEL + 0.10


@pytest.mark.parametrize("v0,a0", ENTRIES)
def test_glide_stops_within_predicted_distance(v0, a0):
  values, speeds, _, cmd = glide(smooth_controller(), v0, a0, tau=0.3)
  travelled = float(np.sum(speeds) * DT)
  assert cmd.stop_req == 1 and len(values) * DT < SMOOTH_MAX_TIME
  assert travelled <= glide_distance(v0, -a0, smooth_gain(v0, a0))


def test_lead_within_fcw_stop_distance_at_entry_keeps_old_sequence():
  # longcontrol treats a lead under 4 m as fcw_stop; the glide does not start there even if the predicted gap fits.
  v0, a0 = 0.3, -0.3
  assert glide_distance(v0, -a0, smooth_gain(v0, a0)) + SMOOTH_MIN_LEAD_GAP < SMOOTH_MIN_LEAD_DIST - 0.01
  controller = smooth_controller()
  cmd = step(controller, v0, a0, inputs(lead_status=True, lead_distance=SMOOTH_MIN_LEAD_DIST - 0.01, a_ego=a0))
  assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0., 0.)
  assert controller.reason == "smooth_blocked_lead_close"
  controller = smooth_controller()
  cmd = step(controller, v0, a0, inputs(lead_status=True, lead_distance=SMOOTH_MIN_LEAD_DIST + 0.01, a_ego=a0))
  assert cmd.stop_req == 0 and controller.phase == StopPhase.glide
  # Once gliding, closing in below 4 m on a stopped lead is fine while the predicted gap still holds.
  cmd = step(controller, 0.25, cmd.value, inputs(lead_status=True, lead_distance=3.6, a_ego=-0.3))
  assert cmd.stop_req == 0 and controller.phase == StopPhase.glide


def test_lead_closer_than_glide_distance_keeps_old_sequence():
  for v0, a0 in ((0.6, -0.4), (0.7, -0.9), (0.7, -0.05)):
    # At entry the stricter of the predicted gap and the 4 m fcw_stop distance applies.
    need = max(glide_distance(v0, -a0, smooth_gain(v0, a0)) + SMOOTH_MIN_LEAD_GAP, SMOOTH_MIN_LEAD_DIST)
    controller = smooth_controller()
    cmd = step(controller, v0, a0, inputs(lead_status=True, lead_distance=need - 0.01, a_ego=a0))
    assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0., 0.)
    assert controller.reason == "smooth_blocked_lead_close"
    controller = smooth_controller()
    cmd = step(controller, v0, a0, inputs(lead_status=True, lead_distance=need + 0.01, a_ego=a0))
    assert cmd.stop_req == 0 and controller.phase == StopPhase.glide


def lead_cut_in(i, v, a):
  # A lead appears 3 m ahead (cut-in) on frame 10.
  return inputs(a_ego=a, lead_status=i >= 10, lead_distance=3.0 if i >= 10 else float("inf"))


@pytest.mark.parametrize("rail,smooth_for", [
  ("fcw", lambda i, v, a: inputs(a_ego=a, fcw=i >= 10)),
  ("lead_reversing", lambda i, v, a: inputs(a_ego=a, lead_status=True, lead_distance=6.0, lead_speed=-0.5 if i >= 10 else 0.0)),
  ("lead_close", lead_cut_in),
  ("soft_hold", lambda i, v, a: inputs(a_ego=a, soft_hold=i >= 10)),
  ("bad_input", lambda i, v, a: inputs(a_ego=float("nan") if i >= 10 else a)),
  ("no_inputs", lambda i, v, a: None if i >= 10 else inputs(a_ego=a)),
])
def test_rail_falls_back_to_stop_request_immediately_and_for_good(rail, smooth_for):
  controller = smooth_controller()
  v, prev = 0.6, -0.45
  for i in range(10):
    cmd = step(controller, v, prev, smooth_for(i, v, prev))
    assert cmd.stop_req == 0 and controller.phase == StopPhase.glide
    prev = cmd.value
  cmd = controller.update(active=True, requested=True, speed=v, held=False, accel=-0.5, previous_value=prev,
                          jerk_u=2.0, jerk_l=1.0, smooth=smooth_for(10, v, prev))
  assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0., 0.)
  assert controller.reason == f"smooth_fallback_{rail}"
  for _ in range(100):  # the rail clearing never re-enters the glide in this episode
    assert step(controller, v, 0.0, inputs()).stop_req == 1


def test_speed_rising_falls_back():
  controller = smooth_controller()
  step(controller, 0.4, -0.4)
  assert controller.phase == StopPhase.glide
  assert step(controller, 0.4 + 0.11, -0.4).stop_req == 1
  assert controller.reason == "smooth_fallback_speed_rising"


def test_car_not_slowing_falls_back():
  controller = smooth_controller()
  prev, ticks = -0.4, 0
  while not step(controller, 0.5, prev, inputs(a_ego=0.0)).stop_req and ticks < 200:
    prev = -0.4
    ticks += 1
  assert controller.reason == "smooth_fallback_not_slowing"
  assert ticks * DT == pytest.approx(0.6, abs=2 * DT)


def test_glide_timeout_falls_back():
  controller = smooth_controller()
  prev, ticks = -0.3, 0
  while ticks < int(SMOOTH_MAX_TIME / DT) + 5:
    cmd = step(controller, 0.15, prev, inputs(a_ego=-0.2))  # slowing but never reaching the handoff speed
    if cmd.stop_req:
      break
    prev = cmd.value
    ticks += 1
  assert controller.reason == "smooth_fallback_glide_timeout"
  assert ticks * DT == pytest.approx(SMOOTH_MAX_TIME, abs=2 * DT)


@pytest.mark.parametrize("grade,expected", [(None, "smooth_blocked_no_imu"), (SMOOTH_MAX_GRADE + 0.01, "smooth_blocked_grade"),
                                            (SMOOTH_MAX_GRADE - 0.01, "smooth_glide")])
def test_grade_gate_at_entry(grade, expected):
  controller = smooth_controller(grade=grade)
  cmd = step(controller, 0.6, -0.4)
  assert controller.reason == expected
  assert cmd.stop_req == (0 if expected == "smooth_glide" else 1)


def test_grade_estimate_follows_imu_and_drops_on_stale_imu():
  controller = CanfdStopping()
  for _ in range(200):
    controller.observe_grade(-0.9, -0.2)
  assert controller.grade == pytest.approx(0.7, abs=1e-3)
  controller.observe_grade(None, -0.2)
  assert controller.grade is None


def test_handoff_at_stop_speed_then_unchanged_hold():
  controller = smooth_controller()
  step(controller, 0.3, -0.3)
  assert controller.phase == StopPhase.glide
  cmd = step(controller, STOP_SPEED, -0.2, inputs())
  assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0., 0.)
  assert controller.reason == "smooth_handoff"
  for tick in range(300):  # old held logic: never released, even with motion
    assert step(controller, 0.02 if tick < 100 else 0.3, 0.0, inputs()).stop_req == 1


@pytest.mark.parametrize("speed,standstill", [(0.08, False), (0.08, True), (SMOOTH_HANDOFF_SPEED, True)])
def test_keeps_gentle_braking_while_settling_then_hands_over(speed, standstill):
  # vEgo creeps at 0.04-0.08 m/s for a while after the car is nearly stopped; carState.standstill is
  # wheel speed <= 0.104 m/s. Neither hands over at once: the ESC would take the last centimetres.
  controller = smooth_controller()
  prev = step(controller, 0.3, -0.3).value
  settle_frames = round(SMOOTH_SETTLE_TIME / DT)
  for _ in range(settle_frames - 1):
    cmd = step(controller, speed, prev, inputs(standstill=standstill, a_ego=-0.1))
    assert cmd.stop_req == 0 and cmd.value < 0.0
    prev = cmd.value
  cmd = step(controller, speed, prev, inputs(standstill=standstill, a_ego=-0.05))
  assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0., 0.)
  assert controller.reason == "smooth_handoff"


def test_settle_timer_does_not_restart_when_creeping_back_above_the_band():
  # A dip to 0.06 m/s, then a creep at 0.12-0.15: below the speed_rising and not_slowing rails. The settle
  # window started at the dip still ends it, so StopReq is off near standstill for at most SMOOTH_SETTLE_TIME.
  controller = smooth_controller()
  prev = step(controller, 0.3, -0.3).value
  speeds = [0.06] + [0.12 + 0.03 * (i % 2) for i in range(round(SMOOTH_SETTLE_TIME / DT) - 2)]
  for speed in speeds:
    cmd = step(controller, speed, prev, inputs(a_ego=-0.02))
    assert cmd.stop_req == 0
    prev = cmd.value
  cmd = step(controller, 0.14, prev, inputs(a_ego=-0.02))
  assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0., 0.)
  assert controller.reason == "smooth_handoff"
  for tick in range(300):  # old held logic: never released, even with motion
    assert step(controller, 0.02 if tick < 100 else 0.3, 0.0, inputs()).stop_req == 1


@pytest.mark.parametrize("speed,standstill", [(SMOOTH_HANDOFF_SPEED, False), (0.3, True)])
def test_no_glide_when_already_stopped(speed, standstill):
  controller = smooth_controller()
  assert step(controller, speed, -0.3, inputs(standstill=standstill)).stop_req == 1
  assert controller.phase == StopPhase.request


def test_approach_above_entry_speed_is_unchanged_then_glides():
  old, new = CanfdStopping(), smooth_controller()
  for speed in (2.0, 1.5, 1.0, 0.8):
    a = step(old, speed, -0.6, None)
    b = step(new, speed, -0.6)
    assert a == b and a.stop_req == 0
  assert step(new, ENTRY_SPEED, -0.6).stop_req == 0 and new.phase == StopPhase.glide
  assert step(old, ENTRY_SPEED, -0.6, None).stop_req == 1


def test_setting_is_latched_per_episode():
  controller = smooth_controller()
  step(controller, 0.6, -0.4)
  controller.smooth_enabled = False
  assert step(controller, 0.55, -0.4).stop_req == 0 and controller.phase == StopPhase.glide
  controller.update(active=True, requested=False, speed=0.0, held=False, accel=0.0, previous_value=0.0, jerk_u=1.0, jerk_l=1.0)
  assert step(controller, 0.6, -0.4).stop_req == 1  # next episode uses the new setting


def test_disabled_controller_ignores_smooth_inputs():
  old, new = CanfdStopping(), CanfdStopping()
  new.grade = 0.0
  for tick in range(150):
    speed = max(0.0, 0.6 - tick * DT * 0.4)
    assert step(old, speed, -0.5, None) == step(new, speed, -0.5, inputs())


def scc_cs(speed, standstill=False, brake=False):
  cs = make_cs()
  cs.out.vEgo = cs.out.vEgoRaw = speed
  cs.out.wheelSpeeds = SimpleNamespace(fl=speed, fr=speed, rl=speed, rr=speed)
  cs.out.aEgo = -0.4
  cs.out.standstill = standstill
  cs.out.brakePressed = brake
  cs.imu_long_accel = -0.5
  no_lead = SimpleNamespace(status=False, dRel=0.0, yRel=0.0, vRel=0.0, vLead=0.0, radar=False, radarTrackId=-1)
  cs.radarState = SimpleNamespace(leadOne=no_lead, leadTwo=no_lead)  # valid and alive, no lead
  cs.modelV2 = None
  return cs


def test_packets_glide_then_driver_brake_uses_existing_interlock():
  controller = CanfdStopping()
  controller.smooth_enabled = True
  previous = -0.45
  for _ in range(30):  # settle the grade estimate
    controller.observe_grade(-0.5, -0.4)
  values = send(True, controller, scc_cs(0.6), accel=-0.5, previous_value=previous)
  assert values["StopReq"] == 0 and values["aReqValue"] < 0 and controller.phase == StopPhase.glide
  values = send(True, controller, scc_cs(0.55, brake=True), accel=-0.5, previous_value=values["aReqValue"])
  assert (values["StopReq"], values["aReqValue"]) == (0, 0.0)
  assert controller.phase == StopPhase.idle


def test_car_controller_reads_smooth_stop_setting(monkeypatch):
  controller = make_car_controller(monkeypatch)
  assert controller.canfd_stopping.smooth_enabled is False
  controller.refresh_smooth_stop(SimpleNamespace(get_bool=lambda key: key == "SmoothStop"))
  assert controller.canfd_stopping.smooth_enabled is True
  controller.refresh_smooth_stop(SimpleNamespace(get_bool=lambda key: False))
  assert controller.canfd_stopping.smooth_enabled is False
  make_car_controller(monkeypatch, canfd=False).refresh_smooth_stop(SimpleNamespace(get_bool=lambda key: True))


def test_param_registered_default_on():
  from pathlib import Path
  header = (Path(__file__).resolve().parents[5] / "openpilot" / "common" / "params_keys.h").read_text()
  assert '{"SmoothStop", {PERSISTENT, BOOL, "1"}}' in header  # on by default (user decision 12/13)


def baseline():
  with gzip.open(BASELINE, "rt") as f:
    return json.load(f)


def test_setting_off_reproduces_recorded_stops_bit_for_bit():
  expected = baseline()
  stops = load_stops()
  assert len(stops) == len(expected) == 24
  for stop in stops:
    # SmoothStop=0, set explicitly as the car controller does from the param (the param defaults to on).
    frames, _ = replay(stop, configure=lambda c: setattr(c, "smooth_enabled", False))
    key = f"{stop['route']}-{stop['seg']}-{stop['t_in_seg']}"
    assert hashlib.sha256(b"".join(frames)).hexdigest() == expected[key]["sha256"], key


def test_setting_on_over_recorded_stops():
  expected = baseline()
  glides = 0
  for stop in load_stops():
    frames, outputs = replay(stop, configure=lambda c: setattr(c, "smooth_enabled", True))
    key = f"{stop['route']}-{stop['seg']}-{stop['t_in_seg']}"
    old_sr = expected[key]["StopReq"]
    phases = [o[2] for o in outputs]
    if "glide" in phases:
      glides += 1
    first = phases.index("glide") if "glide" in phases else len(phases)
    # Identical to the old output until the glide starts.
    assert [o[0] for o in outputs[:first]] == old_sr[:first], key
    assert [round(o[1], 4) for o in outputs[:first]] == expected[key]["aReqValue"][:first], key
    glide_values = [o[1] for o in outputs if o[2] == "glide"]
    assert all(v <= 0.0 for v in glide_values), key
    if glide_values:
      assert_jerk_envelope([outputs[first - 1][1]] + glide_values, key)
    # StopReq, once raised inside the stop episode, stays raised as before.
    sr = [o[0] for o in outputs]
    for i in range(1, len(sr)):
      if sr[i - 1] == 1 and sr[i] == 0:
        assert phases[i] == "idle", key  # only an episode end (disengage/departure) drops it
  # Open loop: the recorded car stopped on the old ESC profile, so the glide is cut short
  # by the recorded standstill; what matters here is that most stops enter it.
  assert glides >= 20


# --- review r1: fail-closed inputs, positive entry request, wire quantisation, packet paths ---

FCW = structs.CarControl.HUDControl.VisualAlert.fcw


def gliding(camera, speed=0.6, previous=-0.45):
  controller = CanfdStopping()
  controller.smooth_enabled = True
  for _ in range(30):  # settle the grade estimate
    controller.observe_grade(-0.5, -0.4)
  values = send(camera, controller, scc_cs(speed), accel=-0.5, previous_value=previous)
  assert values["StopReq"] == 0 and values["aReqValue"] < 0 and controller.phase == StopPhase.glide
  return controller, values


@pytest.mark.parametrize("camera", [True, False])
def test_losing_the_imu_during_a_glide_falls_back(camera):
  controller, values = gliding(camera)
  cs = scc_cs(0.58)
  cs.imu_long_accel = None  # 0x4A stale or missing
  values = send(camera, controller, cs, accel=-0.5, previous_value=values["aReqValue"])
  assert (values["StopReq"], values["aReqValue"]) == (1, 0.0)
  assert controller.reason == "smooth_fallback_no_imu"


@pytest.mark.parametrize("camera", [True, False])
def test_unavailable_radar_state_prevents_and_ends_the_glide(camera):
  controller = CanfdStopping()
  controller.smooth_enabled = True
  for _ in range(30):
    controller.observe_grade(-0.5, -0.4)
  cs = scc_cs(0.6)
  cs.radarState = None  # card.py: radarState invalid or not alive
  values = send(camera, controller, cs, accel=-0.5, previous_value=-0.45)
  assert values["StopReq"] == 1 and controller.reason == "smooth_blocked_no_inputs"

  controller, values = gliding(camera)
  cs = scc_cs(0.58)
  cs.radarState = None
  values = send(camera, controller, cs, accel=-0.5, previous_value=values["aReqValue"])
  assert (values["StopReq"], values["aReqValue"]) == (1, 0.0)
  assert controller.reason == "smooth_fallback_no_inputs"


def test_positive_request_at_entry_keeps_the_old_sequence():
  controller = smooth_controller()
  cmd = step(controller, 0.6, 0.10)
  assert (cmd.stop_req, cmd.raw, cmd.value) == (1, 0.0, 0.0)  # the old first StopReq frame, unchanged
  assert controller.reason == "smooth_blocked_positive_request"


@pytest.mark.parametrize("camera", [True, False])
@pytest.mark.parametrize("speed,entry", [(0.65, -0.15), (0.65, -0.153), (0.4, -1.2)])
def test_wire_value_never_runs_ahead_of_the_jerk_limited_glide(camera, speed, entry):
  """aReqValue has a 0.01 m/s^2 resolution and a glide step is 0.006 (apply) or 0.02 (release) per frame.
  On the wire the glide moves in whole 0.01 steps and is never further along than the jerk-limited path from the
  entry value, so over any interval it stays within that path plus one resolution step."""
  controller = CanfdStopping()
  controller.smooth_enabled = True
  for _ in range(30):
    controller.observe_grade(-0.5, -0.4)
  previous = entry
  wire = [round(entry / AREQ_LSB) * AREQ_LSB]  # what the packer put on the wire for the entry value
  for k in range(1, 60):
    values = send(camera, controller, scc_cs(max(0.15, speed - 0.004 * k)), accel=-0.5, previous_value=previous)
    assert values["StopReq"] == 0 and controller.phase == StopPhase.glide
    previous = values["aReqValue"]
    wire.append(previous)
  wire = np.array(wire)
  t = np.arange(len(wire)) * DT
  assert np.allclose(wire, np.round(wire / AREQ_LSB) * AREQ_LSB, atol=1e-9)
  assert np.all(np.abs(np.diff(wire)) <= np.ceil(SMOOTH_RELEASE_JERK * DT / AREQ_LSB) * AREQ_LSB + 1e-9)
  assert_jerk_envelope(wire)
  # Never ahead of the jerk-limited path from the last packed value before the glide.
  assert np.all(wire >= wire[0] - SMOOTH_APPLY_JERK * t - 1e-9)
  assert np.all(wire <= wire[0] + SMOOTH_RELEASE_JERK * t + 1e-9)


@pytest.mark.parametrize("camera", [True, False])
def test_planner_fcw_on_the_hud_interrupts_the_glide_on_the_wire(camera):
  controller, values = gliding(camera)
  values = send(camera, controller, scc_cs(0.58), accel=-0.5, previous_value=values["aReqValue"])
  assert values["StopReq"] == 0  # no alert: still gliding
  values = send(camera, controller, scc_cs(0.56), accel=-0.5, previous_value=values["aReqValue"], visual_alert=FCW)
  assert (values["StopReq"], values["aReqValue"]) == (1, 0.0)
  assert controller.reason == "smooth_fallback_fcw"


@pytest.mark.parametrize("camera", [True, False])
def test_enabled_glide_until_handoff_on_both_builders(camera):
  controller, values = gliding(camera)
  speed, sent = 0.6, []
  for _ in range(400):
    speed = max(0.0, speed + values["aReqValue"] * DT)
    values = send(camera, controller, scc_cs(speed, standstill=speed <= 0.05), accel=-0.5, previous_value=values["aReqValue"])
    sent.append((values["StopReq"], values["aReqValue"]))
    if values["StopReq"]:
      break
  assert all(sr == 0 and v < 0 for sr, v in sent[:-1])  # the glide, not the legacy StopReq, until the handoff
  assert sent[-1] == (1, 0.0) and controller.reason == "smooth_handoff"


def test_carstate_decodes_a_fresh_imu_long_accel_and_drops_it_when_stale():
  from opendbc.can import CANPacker
  from opendbc.car import ACCELERATION_DUE_TO_GRAVITY, Bus, gen_empty_fingerprint
  from opendbc.car.hyundai.carstate import CarState
  from opendbc.car.hyundai.tests.test_body_state import ioniq9_params
  from openpilot.common.params import Params

  Params().put("FingerPrints", repr(gen_empty_fingerprint()))
  CP = ioniq9_params()
  car_state = CarState(CP)
  parsers = CarState.get_can_parsers_canfd(None, CP)
  cp = parsers[Bus.pt]
  cp._add_message("IMU_01_10MS", ignore_counter=True)  # carstate registers it once seen (add_and_cache)
  imu = CANPacker("hyundai_canfd_generated").make_can_msg("IMU_01_10MS", 0, {"IMU_LongAccelVal": -0.05})
  t0 = 1_000_000_000
  for p in parsers.values():
    p.update([t0, [(imu[0], imu[1], p.bus)] if p is cp else []])
  car_state.update_canfd(parsers)
  assert car_state.imu_long_accel == pytest.approx(-0.05 * ACCELERATION_DUE_TO_GRAVITY, abs=0.0002 * ACCELERATION_DUE_TO_GRAVITY)

  later = t0 + 200_000_000  # older than the 150 ms freshness limit
  for p in parsers.values():
    p.update([later, []])
  car_state.update_canfd(parsers)
  assert car_state.imu_long_accel is None


# --- review r2: the glide ramp starts from exactly what the packer sent ---

def wire_value(value):
  """aReqValue after the real CAN packer and parser."""
  from opendbc.can import CANPacker, CANParser
  msg = CANPacker("hyundai_canfd_generated").make_can_msg("SCC_CONTROL", 0, {"aReqValue": value})
  parser = CANParser("hyundai_canfd_generated", [("SCC_CONTROL", 50)], 0)
  parser.update([1_000_000_000, [(msg[0], msg[1], 0)]])
  return parser.vl["SCC_CONTROL"]["aReqValue"]


def test_packed_matches_the_can_packer_including_the_signal_offset():
  from opendbc.car.hyundai.stopping import packed
  for value in np.round(np.arange(-2.0, 0.0005, 0.0005), 4):
    assert packed(float(value)) == pytest.approx(wire_value(float(value)), abs=1e-9), value


@pytest.mark.parametrize("camera", [True, False])
def test_glide_starts_from_the_packed_previous_value(camera):
  previous = -0.585  # packs to -0.59 (offset -10.23), not -0.58
  assert wire_value(previous) == pytest.approx(-0.59)
  controller = CanfdStopping()
  controller.smooth_enabled = True
  for _ in range(30):
    controller.observe_grade(-0.5, -0.4)
  values = send(camera, controller, scc_cs(0.65), accel=-0.5, previous_value=previous)
  assert values["StopReq"] == 0 and controller.phase == StopPhase.glide
  step_up = values["aReqValue"] - wire_value(previous)
  assert -SMOOTH_APPLY_JERK * DT - 1e-9 <= step_up <= SMOOTH_RELEASE_JERK * DT + 1e-9


# --- user decision 12/13: on by default, and each stop says which path ran ---

def test_each_stop_logs_its_path_and_reason_for_the_drive_review():
  """carlog -> cloudlog -> rlog logMessage: event carrot_stopping, reason (smooth_glide, smooth_handoff,
  smooth_fallback_<rail>, smooth_blocked_<rail>, entry_speed when off) and smooth (the latched setting)."""
  import logging
  from opendbc.car.carlog import carlog

  class Records(logging.Handler):
    def __init__(self):
      super().__init__()
      self.events = []

    def emit(self, record):
      if isinstance(record.msg, dict) and record.msg.get("event") == "carrot_stopping":
        self.events.append(record.msg)

  records = Records()
  carlog.addHandler(records)
  try:
    controller, values = gliding(True)
    cs = scc_cs(0.58)
    cs.radarState = None
    send(True, controller, cs, accel=-0.5, previous_value=values["aReqValue"])
    off = CanfdStopping()
    send(True, off, scc_cs(0.6), accel=-0.5, previous_value=-0.45)
  finally:
    carlog.removeHandler(records)
  assert [(e["phase"], e["reason"], e["smooth"]) for e in records.events] == [
    ("glide", "smooth_glide", True),
    ("request", "smooth_fallback_no_inputs", True),
    ("request", "stop_requested", False),
  ]
