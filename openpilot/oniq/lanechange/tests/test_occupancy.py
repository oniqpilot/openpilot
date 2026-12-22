from types import SimpleNamespace as NS

import pytest

from openpilot.cereal import log
from openpilot.oniq.lanechange.lever import LeverDesireHelper
from openpilot.oniq.lanechange.occupancy import FRESH_NS, fresh_radar, occupied, unsafe_gap
from openpilot.oniq.lanechange.tests.test_lever import OFF, PRE, STARTING, cs, model


def lane_model(lead=None):
  m = model()
  for line in m.laneLines:
    line.x = list(range(len(line.y)))
  m.leadsV3 = [lead] if lead is not None else []
  return m


def radar(*points):
  return NS(points=[NS(dRel=d, yRel=y, vRel=v) for d, y, v in points],
            errors=NS(canError=False, radarFault=False, wrongConfig=False))


def test_radar_close_on_both_sides_and_signs():
  m = lane_model()
  assert occupied(m, radar((3.2, 2.1, -0.4)), 10.) == (True, False)
  assert occupied(m, radar((0., -3.1, 0.4)), 10.) == (False, True)
  assert occupied(m, radar((-2., -3.1, 0.4), (4., 3., 0.)), 10.) == (True, True)
  assert occupied(m, radar((3., 0.8, 0.), (4., -7., 0.), (3., 5.4, -10.)), 10.) == (False, False)


def test_stationary_radar_return_inside_observed_target_lane():
  m = lane_model()
  assert occupied(m, radar((3., 3., -10.)), 10.) == (True, False)
  m.laneLineProbs[0] = 0.
  assert occupied(m, radar((3., 3., -10.)), 10.) == (False, False)


def test_target_lane_is_sampled_at_object_distance():
  m = lane_model()
  m.laneLines[1].y = [-1.8 - 0.2*x for x in m.laneLines[1].x]
  assert occupied(m, radar((7., 2.6, 0.)), 25.) == (False, False)


def test_vision_can_veto_a_stationary_vehicle_independently():
  lead = NS(prob=0.9, x=[5.], y=[-3.], v=[0.])
  assert occupied(lane_model(lead), None, 12.) == (True, False)
  lead.y = [3.]
  assert occupied(lane_model(lead), None, 12.) == (False, True)
  lead.prob = 0.3
  assert occupied(lane_model(lead), None, 12.) == (False, False)


def test_gap_and_freshness():
  assert unsafe_gap(5., 3., 15.)
  assert unsafe_gap(10., -4., 15.)
  assert not unsafe_gap(10., 2., 15.)
  assert not unsafe_gap(float("nan"), 0., 15.)
  r = radar((3., 3., 0.))
  assert fresh_radar(r, True, FRESH_NS) is r
  assert fresh_radar(r, True, FRESH_NS + 1) is None
  assert fresh_radar(r, True, -1) is None
  assert fresh_radar(r, False, 0) is None
  r.errors.radarFault = True
  assert fresh_radar(r, True, 0) is None


@pytest.mark.parametrize("need_torque", [0, 1])
def test_hold_blocks_lever_and_torque_starts(need_torque):
  dh = LeverDesireHelper(need_torque=need_torque, lever_min_kph=20.)
  m = lane_model()
  for _ in range(20):
    dh.update(cs(), True, 0., m)
  dh.update(cs(left=True), True, 0., m, radar=radar((3., 3., 0.)))
  request = cs(left=True, pressed=bool(need_torque), torque=1.)
  for _ in range(5):
    dh.update(request, True, 0., m)
    assert dh.lane_change_state == PRE
  for _ in range(3):
    dh.update(request, True, 0., m)
  assert dh.lane_change_state == STARTING


@pytest.mark.parametrize("need_torque", [0, 1])
def test_fresh_evidence_aborts_before_the_model_can_use_desire(need_torque):
  dh = LeverDesireHelper(need_torque=need_torque, lever_min_kph=20.)
  m = lane_model()
  for _ in range(20):
    dh.update(cs(), True, 0., m)
  dh.update(cs(left=True), True, 0., m)
  request = cs(left=True, pressed=bool(need_torque), torque=1.)
  dh.update(request, True, 0., m)
  assert dh.lane_change_state == STARTING
  dh.before_inference(request, None, 1_100_000_000, radar=radar((3., -3., 0.)))
  assert dh.desire == log.Desire.laneChangeLeft
  dh.before_inference(request, None, 1_100_000_000, radar=radar((3., 3., 0.)))
  assert dh.lane_change_state == OFF
  assert dh.desire == log.Desire.none
  dh.update(request, True, 0., m)
  assert dh.lane_change_state == OFF


def test_vision_aborts_early_and_preserves_later_maneuver():
  lead = NS(prob=0.9, x=[5.], y=[-3.], v=[0.])
  for delay in (0, 12):
    dh = LeverDesireHelper(need_torque=0, lever_min_kph=20.)
    silent = lane_model()
    for _ in range(20):
      dh.update(cs(), True, 0., silent)
    for _ in range(2 + delay):
      dh.update(cs(left=True), True, 0.5, silent)
    assert dh.lane_change_state == STARTING
    dh.update(cs(left=True), True, 0.5, lane_model(lead))
    assert dh.lane_change_state == (STARTING if delay else OFF)


def test_target_blindspot_aborts_early_in_torque_mode():
  dh = LeverDesireHelper(need_torque=1, lever_min_kph=20.)
  m = lane_model()
  dh.update(cs(left=True), True, 0., m)
  dh.update(cs(left=True, pressed=True, torque=1.), True, 0., m)
  assert dh.lane_change_state == STARTING
  dh.before_inference(cs(left=True, lbsd=True), None, 100_000_000)
  assert dh.lane_change_state == OFF
