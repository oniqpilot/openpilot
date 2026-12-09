"""Driver gas during a red signal stop overrides the stop, not the red.

Route 9 (2026-12-07): a gas tap at a red bounced e2eStopped -> e2eStop -> e2eCruise, set the 10 s signal-stop lock,
and on release the car accelerated toward set speed through the red. The stop target now stays latched under the
pedal and is restored on release; only driving past the stop point retires it.
"""
from types import SimpleNamespace as NS

import pytest

from tools.signal_analysis.replay_signal_assist import REPO, planner_class
from tools.signal_analysis.test_signal_assist_planner import inputs


def planner():
  cls, _ = planner_class((REPO/'openpilot/selfdrive/carrot/carrot_functions.py').read_text(encoding='utf-8'))
  return cls()


def red_scene(speed=10., distance=40.):
  sm = inputs(speed=speed, distance=distance)
  sm['radarState'].leadOne = NS(status=False, dRel=0., vLead=0.)
  set_model(sm, speed, 'red')
  return sm


def set_model(sm, speed, plan):
  sm['modelV2'].velocity.x = [speed] + ([0.] * 32 if plan == 'red' else [15.] * 32)


def set_speed(sm, speed):
  sm['carState'].vEgo = sm['carState'].vEgoCluster = speed


def run(p, sm, n=20, gas=None):
  if gas is not None:
    sm['carState'].gasPressed = gas
  states = []
  for _ in range(n):
    p.update(sm, 80., 'acc')
    states.append(p.xState.name)
  return states


def stopped_at_red():
  p, sm = planner(), red_scene()
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  set_speed(sm, 0.)
  sm['modelV2'].position.x = [3.*i/32 for i in range(33)]
  run(p, sm)
  assert p.xState.name == 'e2eStopped'
  return p, sm


def test_gas_tap_while_rolling_restores_the_stop_on_release_without_a_lockout():
  p, sm = planner(), red_scene()
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  target = p.stop_dist
  states = run(p, sm, n=5, gas=True)
  assert set(states) == {'e2eCruise'}  # no e2eStop/e2eCruise bounce under the pedal
  assert p.traffic_starting_count == 0
  run(p, sm, n=1, gas=False)
  assert p.xState.name == 'e2eStop'
  assert 0. < p.stop_dist < target  # same stop point, now closer: not re-planned
  assert p.v_cruise < 80/3.6


def test_model_go_plan_under_the_pedal_does_not_release_the_red():
  # route 9 02:21:17: gas while braking for a red at 36 km/h, the model flipped to go, the car sped up to 44 km/h
  # (the release frame there was red again; a green after release at speed is the false-red case below)
  p, sm = planner(), red_scene()
  run(p, sm)
  set_model(sm, 10., 'green')
  run(p, sm, n=5, gas=True)
  set_model(sm, 10., 'red')
  run(p, sm, n=10, gas=False)
  assert p.xState.name == 'e2eStop' and p.stop_dist < 40.


def test_creep_from_standstill_holds_again_where_the_driver_releases():
  # route 9 02:14:32: after a creep at a red the model planned go and the car commanded +1.7 m/s^2
  p, sm = stopped_at_red()
  remaining = p.actual_stop_distance
  set_speed(sm, 1.)
  set_model(sm, 1., 'green')
  run(p, sm, n=10, gas=True)
  assert p.xState.name == 'e2eCruise'
  set_speed(sm, .5)
  run(p, sm, n=1, gas=False)
  # the original stop point, less the 0.5 m crept: not re-planned from the model and not dropped
  assert p.xState.name == 'e2eStop' and 0. < p.stop_dist < remaining
  set_speed(sm, 0.)
  states = run(p, sm, n=60)  # 3 s of go plans: a green that may be the creep itself cannot start the car
  assert states[-1] == 'e2eStopped' and 'e2eCruise' not in states
  assert p.v_cruise == 0


def test_after_a_creep_a_fresh_red_to_green_departs_as_before():
  p, sm = stopped_at_red()
  set_speed(sm, 1.)
  run(p, sm, n=5, gas=True)
  set_speed(sm, 0.)
  run(p, sm, n=20, gas=False)
  assert p.xState.name == 'e2eStopped'
  run(p, sm, n=5)  # model red at the line
  set_model(sm, 0., 'green')
  run(p, sm, n=20)
  assert p.xState.name == 'e2eCruise'


def test_driving_through_past_the_stop_point_retires_the_latch():
  p, sm = planner(), red_scene()
  run(p, sm)
  run(p, sm, n=100, gas=True)  # 50 m at 10 m/s, past the ~40 m stop point
  run(p, sm, n=5, gas=False)
  assert p.xState.name == 'e2eCruise' and p.stop_dist >= 300.
  assert p.traffic_starting_count > 0  # deliberate drive-through keeps the old re-entry lock


def test_lead_during_the_override_hands_over_to_lead_following():
  p, sm = planner(), red_scene()
  run(p, sm)
  run(p, sm, n=3, gas=True)
  sm['radarState'].leadOne = NS(status=True, dRel=20., vLead=0.)
  run(p, sm, n=3)
  run(p, sm, n=3, gas=False)
  assert p.xState.name == 'lead'
  sm['radarState'].leadOne = NS(status=False, dRel=0., vLead=0.)
  run(p, sm, n=3)
  assert p.xState.name == 'e2eStop'  # a red without the lead enters normally again


def test_creeping_up_to_and_past_the_latched_point_still_holds():
  # the car rests ~5 m short of the model stop point and the driver creeps ~5 m to the line
  p, sm = stopped_at_red()
  p.actual_stop_distance = 5.
  set_speed(sm, 1.)
  set_model(sm, 1., 'green')
  run(p, sm, n=120, gas=True)  # 6 m at 1 m/s
  run(p, sm, n=1, gas=False)
  assert p.xState.name == 'e2eStop' and p.stop_dist == 0.
  set_speed(sm, 0.)
  states = run(p, sm, n=60)
  assert 'e2eCruise' not in states and p.v_cruise == 0


def test_a_zero_latch_after_off_frames_at_standstill_still_holds():
  p, sm = stopped_at_red()
  set_model(sm, 0., 'green')
  run(p, sm, n=8)  # long enough for an 'off' signal frame, too short for green: the stop distance is zeroed
  assert p.xState.name == 'e2eStopped' and p.actual_stop_distance == 0.
  set_speed(sm, 1.)
  set_model(sm, 1., 'green')  # the model plans go during the creep
  run(p, sm, n=20, gas=True)
  run(p, sm, n=1, gas=False)
  set_speed(sm, 0.)
  states = run(p, sm, n=40)
  assert 'e2eCruise' not in states and p.v_cruise == 0


def test_a_lead_beyond_the_stop_point_does_not_drop_the_red():
  p, sm = planner(), red_scene()
  run(p, sm)
  run(p, sm, n=3, gas=True)
  sm['radarState'].leadOne = NS(status=True, dRel=80., vLead=0.)
  run(p, sm, n=3)
  run(p, sm, n=3, gas=False)
  assert p.xState.name == 'e2eStop' and p.stop_dist < 40.


def test_a_tap_at_speed_on_a_false_red_releases_once_the_model_drops_it():
  p, sm = planner(), red_scene()
  run(p, sm)
  run(p, sm, n=5, gas=True)
  set_model(sm, 10., 'green')
  run(p, sm, n=20, gas=False)
  assert p.xState.name == 'e2eCruise' and p.stop_dist >= 300.


# Review r1 (signal-stop-fix-r1.md): stale filtered signal state and live-model distances around a gas override.

def set_distance(sm, distance):
  sm['modelV2'].position.x = [distance*i/32 for i in range(33)]


def test_a_short_tap_at_standstill_does_not_let_a_stale_red_clear_the_hold():
  # r1 :831 — a 1-3 frame tap ends while the filtered state is still red from before the go plan
  p, sm = stopped_at_red()
  set_model(sm, .4, 'green')
  set_speed(sm, .4)
  run(p, sm, n=2, gas=True)
  set_speed(sm, .2)
  run(p, sm, n=1, gas=False)
  set_speed(sm, 0.)
  set_model(sm, 0., 'green')
  states = run(p, sm, n=60)  # the go plan persists: it may be the creep itself
  assert 'e2eCruise' not in states and p.v_cruise == 0


def test_a_stale_green_after_a_tap_at_speed_does_not_cancel_the_restored_stop():
  # r1 :774 — 12 go frames under the pedal leave the filtered state green after the raw model plans a stop again
  p, sm = planner(), red_scene()
  run(p, sm)
  target = p.stop_dist
  set_model(sm, 10., 'green')
  set_distance(sm, 140.)
  run(p, sm, n=12, gas=True)
  set_model(sm, 10., 'red')
  set_distance(sm, 29.)
  dists, states = [], []
  for _ in range(20):
    states += run(p, sm, n=1, gas=False)
    dists.append(p.stop_dist)
  assert 'e2eCruise' not in states
  assert max(dists) < target  # the latched point, not a target re-planned from the go trajectory


def test_a_lead_beyond_the_latched_point_does_not_take_over_from_a_go_plan_distance():
  # r1 :771 — lead_in_stop_range compares the lead with the live (go plan) distance, not the latched stop
  p, sm = planner(), red_scene(speed=2.)
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  set_model(sm, 2., 'green')
  set_distance(sm, 120.)
  run(p, sm, n=30, gas=True)
  sm['radarState'].leadOne = NS(status=True, dRel=80., vLead=5.)
  states = run(p, sm, n=5, gas=False)
  assert 'lead' not in states[1:] and p.xState.name == 'e2eStop' and p.stop_dist < 40.


@pytest.mark.parametrize('disable', ['detect_mode', 'high_mode'])
def test_turning_traffic_light_detection_off_under_the_pedal_drops_the_latch(disable):
  # r1 :809 — with detection off nothing can release a restored stop
  p, sm = planner(), red_scene(speed=2.)
  run(p, sm)
  run(p, sm, n=5, gas=True)
  if disable == 'detect_mode':
    p.trafficLightDetectMode = 0
  else:
    p.myDrivingMode = type(p.myDrivingMode).High
  set_speed(sm, 0.)
  states = run(p, sm, n=40, gas=False)
  assert 'e2eStop' not in states and 'e2eStopped' not in states


def test_a_carrotman_red_to_green_under_the_pedal_arms_the_departure_lock():
  # r1 :482 — the navigation green start cleared the latch but left no lock while in e2eCruise
  cls, ns = planner_class((REPO/'openpilot/selfdrive/carrot/carrot_functions.py').read_text(encoding='utf-8'))
  ns['get_carrot_man'] = lambda sm: sm.get('carrotMan')
  p, sm = cls(), red_scene()
  sm['carrotMan'] = NS(trafficState=1, atcType='', activeCarrot=0, xDistToTurn=0, desiredSpeed=250)
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  run(p, sm, n=3, gas=True)
  sm['carrotMan'].trafficState = 2
  run(p, sm, n=2, gas=True)
  states = run(p, sm, n=10, gas=False)  # the model still says red, well before the stop point
  assert 'e2eStop' not in states and p.stop_dist >= 300.


def test_a_slowing_plan_that_is_not_a_stop_releases_a_stop_restored_at_speed():
  # a restored stop above 3 m/s behaves like any approach: a plan that no longer stops (but is not a go plan) ends it
  p, sm = planner(), red_scene(speed=5.5)
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  run(p, sm, n=5, gas=True)
  sm['modelV2'].velocity.x = [5.5] + [4.5] * 32
  run(p, sm, n=30, gas=False)
  assert p.stop_dist >= 300.


def test_a_short_tap_under_a_go_plan_waits_for_red_then_departs_on_green():
  p, sm = stopped_at_red()
  set_model(sm, .4, 'green')
  set_speed(sm, .4)
  run(p, sm, n=2, gas=True)
  set_speed(sm, 0.)
  set_model(sm, 0., 'green')
  states = run(p, sm, n=30, gas=False)
  assert 'e2eCruise' not in states
  set_model(sm, 0., 'red')
  run(p, sm, n=20)  # the model shows red at the line: the creep's go plan is gone
  assert p.xState.name == 'e2eStopped'
  set_model(sm, 0., 'green')
  run(p, sm, n=20)
  assert p.xState.name == 'e2eCruise'


def test_after_a_creep_a_lead_beyond_the_line_does_not_take_over_at_standstill():
  # the latched point is ~0 m at the line; a go plan under the pedal must not make a lead past it a handover
  p, sm = stopped_at_red()
  p.actual_stop_distance = 1.  # resting 1 m short of the line
  set_speed(sm, 1.)
  set_model(sm, 1., 'green')
  set_distance(sm, 60.)
  run(p, sm, n=10, gas=True)
  set_speed(sm, 0.)
  set_model(sm, 0., 'green')
  run(p, sm, n=20, gas=False)
  sm['radarState'].leadOne = NS(status=True, dRel=5., vLead=0.)
  states = run(p, sm, n=20)
  assert set(states) == {'e2eStopped'} and p.v_cruise == 0
  sm['radarState'].leadOne = NS(status=True, dRel=1.5, vLead=0.)  # a lead at the latched point still hands over
  run(p, sm, n=3)
  assert p.xState.name == 'lead'


# Review r3 (signal-stop-fix-r3.md)

def test_a_current_go_plan_releases_a_stop_restored_at_speed_even_if_it_also_slows():
  # r3 :673 — a path tapering 10 -> 6 m/s is both "go" (> 5 m/s) and "slower than 0.7 x now"; go must win
  p, sm = planner(), red_scene()
  run(p, sm)
  run(p, sm, n=5, gas=True)
  set_distance(sm, 70.)
  sm['modelV2'].position.y = [6.*i/32 for i in range(33)]
  sm['modelV2'].velocity.x = [10.] + [10. - 4.*i/31 for i in range(32)]
  run(p, sm, n=25, gas=False)
  assert p.xState.name == 'e2eCruise' and p.stop_dist >= 300.


def test_a_lead_past_a_nearer_current_red_does_not_take_over_a_restored_stop():
  # r3 :678 — the latched point (~37 m) is beyond a newly confirmed red (20 m); a lead at 28 m is past that red
  p, sm = planner(), red_scene(speed=2.)
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  set_distance(sm, 20.)
  run(p, sm, n=30, gas=True)
  sm['radarState'].leadOne = NS(status=True, dRel=28., vLead=2.)
  states = run(p, sm, n=40, gas=False)
  assert 'lead' not in states and p.xState.name == 'e2eStop'
  assert p.stop_dist < 25.
