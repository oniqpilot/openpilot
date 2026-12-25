"""The filter on the model's curvature (steer_smooth.py), in controlsd's own state_control, and the switch of the car port's hand
detector (card.py)."""
import math
from itertools import pairwise
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from opendbc.car.hyundai.steady_hand import SteadyHand
from openpilot.common.params import Params
from openpilot.oniq.settings.live import LiveSettings, parse_bool
from openpilot.oniq.steer_smooth import PARAM, PARAM_EVERY, SteerSmooth
from openpilot.selfdrive.car import card
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.lib.drive_helpers import clip_curvature

V = 6.  # m/s
# The request in the turn of 2026-12-24 11:25:49, deg at the wheel, one model frame each
JUMPS = (139.9, 133.2, 134.4, 144.0, 135.4, 140.7)
PER_DEG = 1 / 2800  # curvature per wheel degree, about the Ioniq 9's


class Controls:
  """state_control with the car, the model and the messages around it replaced."""

  def __init__(self, params, car="HYUNDAI_IONIQ_9"):
    self.c = c = controlsd.Controls.__new__(controlsd.Controls)
    c.CP = NS(carFingerprint=car, minSteerSpeed=0., steerAtStandstill=False, openpilotLongitudinalControl=True, steerControlType="angle")
    c.CI = Mock(get_pid_accel_limits=lambda *a: (-3., 2.))
    c.VM = Mock(calc_curvature=lambda angle, v, roll: -self.wheel)
    c.LaC = Mock(update=lambda active, cs, vm, lp, limited, curvature, *a: (0., curvature / PER_DEG, None))
    c.LoC = Mock(update=lambda *a: 0., long_control_state=0)
    c.lane_center_bias = Mock(update=lambda *a: 0.)
    c.steer_smooth = SteerSmooth(c.CP, params)
    c.steer_limited_by_safety, c.curvature, c.desired_curvature = False, 0., 0.
    self.wheel = 0.
    self.maneuver = False
    self.request = 0.
    self.active = True
    c.sm = self

  @property
  def valid(self):
    return {'lateralManeuverPlan': self.maneuver}

  def __getitem__(self, name):
    return {
      'carState': NS(steeringAngleDeg=0., vEgo=V, standstill=False, steerFaultTemporary=False, steerFaultPermanent=False, vCruise=50.),
      'vehicleParameters': NS(stiffnessFactor=1., steerRatio=15., angleOffsetDeg=0., roll=0.),
      'longitudinalPlan': NS(aTarget=0., shouldStop=False),
      'modelV2': NS(meta=NS(laneChangeState=controlsd.LaneChangeState.off), action=NS(desiredCurvature=self.request)),
      'lateralManeuverPlan': NS(desiredCurvature=self.request),
      'selfdriveState': NS(enabled=True, active=self.active),
      'onroadEvents': [], 'lateralDelay': NS(lateralDelay=.2),
    }[name]

  def step(self, request, active=True, maneuver=False):
    self.request, self.active, self.maneuver = request, active, maneuver
    CC, _ = self.c.state_control()
    assert CC.actuators.curvature == pytest.approx(self.c.desired_curvature, abs=1e-8)  # a float32 on the wire
    return self.c.desired_curvature

  def as_stock(self, requests, last):
    out = []
    for r in requests:
      last, _ = clip_curvature(V, last, r, 0.)
      out.append(last)
    return out


@pytest.fixture
def params(tmp_path):
  p = Params(str(tmp_path))
  p.put_bool(PARAM, True, block=True)
  return p


def model_frames(degs):
  return [d * PER_DEG for d in degs for _ in range(5)]


def test_the_default_is_off(tmp_path):
  p = Params(str(tmp_path))
  assert p.get(PARAM, return_default=True) is False
  assert p.get("OniqSteadyHand", return_default=True) is False


def test_jumps_are_smoothed_and_a_steady_request_is_reached(params):
  c = Controls(params)
  for _ in range(300):
    out = c.step(138 * PER_DEG)
  assert out == pytest.approx(138 * PER_DEG, abs=1e-9)
  requests = model_frames(JUMPS * 4)
  sent = [c.step(r) / PER_DEG for r in requests]
  assert max(sent[30:]) - min(sent[30:]) < .5 * (max(JUMPS) - min(JUMPS))
  assert max(abs(b - a) for a, b in pairwise(sent)) < 1.
  assert abs(sum(sent[30:]) / len(sent[30:]) - sum(JUMPS) / len(JUMPS)) < .5  # no offset


def test_time_constant(params):
  c = Controls(params)
  c.step(0.)  # the start
  small = 1e-4  # inside clip_curvature's step, so only the filter is seen
  sent = [c.step(small) for _ in range(10)]
  assert sent[-1] / small == pytest.approx(1 - math.exp(-1), abs=1e-6)  # 0.10 s


def test_off_sends_what_stock_sends(params):
  params.put_bool(PARAM, False, block=True)
  c = Controls(params)
  requests = model_frames(JUMPS * 3 + (0., 20., -60.))
  assert [c.step(r) for r in requests] == c.as_stock(requests, 0.)


def test_another_car_sends_what_stock_sends(params):
  c = Controls(params, car="HYUNDAI_IONIQ_5")
  requests = model_frames(JUMPS)
  assert [c.step(r) for r in requests] == c.as_stock(requests, 0.)


@pytest.mark.parametrize("v", (3., 6., 12., 25.))
def test_a_start_with_a_standing_request_is_as_stock(params, monkeypatch, v):
  monkeypatch.setitem(globals(), "V", v)
  c = Controls(params)
  c.wheel = 10 * PER_DEG
  for _ in range(2):  # and again after steering was off
    for _ in range(10):
      c.step(27 * PER_DEG, active=False)
    last = c.c.desired_curvature
    requests = [27 * PER_DEG] * 60
    assert [c.step(r) for r in requests] == pytest.approx(c.as_stock(requests, last), abs=1e-12)


@pytest.mark.parametrize("off,held", ((12, False), (14.8, False), (15.2, True), (17, True), (40, True)))
def test_the_car_port_holds_a_standing_request_as_before(params, off, held):
  from opendbc.car.hyundai.tests.test_hyundai_ioniq9_controller import LFA_ALT, Loop, lfa_alt_fields, only
  loop = Loop()
  loop.set_speed(V)
  for _ in range(10):
    loop.step()
  loop.engage()
  wheel = loop.measured()
  smooth, levels = SteerSmooth(NS(carFingerprint="HYUNDAI_IONIQ_9"), params), []
  smooth.update(wheel, False)
  for _ in range(60):
    request = smooth.update(wheel + off, True)
    levels.append(lfa_alt_fields(only(loop.step(enabled=True, lat_active=True, angle=request), LFA_ALT)[2])['lvl2'])
  assert (2 not in levels) == held


def test_a_maneuver_plan_is_sent_as_it_is(params):
  c = Controls(params)
  for _ in range(20):
    c.step(1e-4)
  last = c.c.desired_curvature
  requests = model_frames((0., 5., -5.))
  assert [c.step(r, maneuver=True) for r in requests] == c.as_stock(requests, last)


def test_switched_while_driving(params):
  c = Controls(params)
  for _ in range(PARAM_EVERY):
    c.step(1e-4)
  params.put_bool(PARAM, False, block=True)
  c.step(1e-4)
  last = c.c.desired_curvature
  requests = model_frames(JUMPS)
  assert [c.step(r) for r in requests] == c.as_stock(requests, last)


@pytest.mark.parametrize("stop", ("steering off", "setting off", "maneuver"))
def test_nothing_is_left_of_the_request_before_a_stop(params, stop):
  c = Controls(params)
  for _ in range(PARAM_EVERY):
    c.step(60 * PER_DEG)
  if stop == "setting off":
    params.put_bool(PARAM, False, block=True)
  for _ in range(3 * PARAM_EVERY):  # the wheel comes back to the middle
    c.step(0., active=stop != "steering off", maneuver=stop == "maneuver")
  params.put_bool(PARAM, True, block=True)
  assert [c.step(0.) for _ in range(PARAM_EVERY + 10)] == [0.] * (PARAM_EVERY + 10)
  assert c.c.steer_smooth.enabled
  small = 1e-4  # and it smooths again
  assert 0 < c.step(small) < small / 5


def test_card_switches_the_hand_detector(tmp_path):
  p = Params(str(tmp_path))
  p.put_bool("OniqSteadyHand", True, block=True)
  c = card.Car.__new__(card.Car)
  c.live = LiveSettings(p, {"OniqSteadyHand": (lambda: p.get_bool("OniqSteadyHand"), parse_bool)})
  c.steady_hand, c.initialized_prev, c.hides_unwatched = SteadyHand(250), True, True
  c.sm, c.pm = Mock(all_alive=lambda names: True), Mock()
  c.blinker_piggyback = Mock(update=lambda CS, CC, now: CC)
  c.CI = NS(apply=lambda CC, now: (None, []), CC=NS())
  assert not c.steady_hand.enabled
  c.controls_update(NS(canValid=True), NS())
  assert c.steady_hand.enabled
  p.put_bool("OniqSteadyHand", False, block=True)
  c.live.poll()
  c.controls_update(NS(canValid=True), NS())
  assert not c.steady_hand.enabled


@pytest.mark.parametrize("v", (3., 6., 12., 25.))
def test_never_faster_or_jerkier_than_stock(params, monkeypatch, v):
  # user requirement 2026-12-24: neither the steering rate nor the lateral jerk (v^2 times the curvature's rate) gets worse
  monkeypatch.setitem(globals(), "V", v)
  turn = [140 * math.sin(math.pi * i / 80) for i in range(81)]
  jumpy = [d + (6 if i % 2 else -4) for i, d in enumerate(turn)]
  for degs in (JUMPS * 4, turn, jumpy, (0.,) * 5 + (30.,) * 20 + (-30.,) * 20):
    requests = [0.] + model_frames([d * min(1., 36 / v ** 2) for d in degs])  # the start, then the turn
    c = Controls(params)
    stock, sent = c.as_stock(requests, 0.), [c.step(r) for r in requests]
    steps = [[abs(b - a) for a, b in pairwise([0.] + x)] for x in (stock, sent)]
    assert max(steps[1]) <= max(steps[0]) + 1e-12
    assert sum(d * d for d in steps[1]) <= sum(d * d for d in steps[0])
