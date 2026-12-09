"""Driver gas during a red signal stop overrides the stop, not the red.

Route 9 (2026-12-07): a gas tap at a red bounced e2eStopped -> e2eStop -> e2eCruise, set the 10 s signal-stop lock,
and on release the car accelerated toward set speed through the red. The stop target now stays latched under the
pedal and is restored on release. Scope: only a press that starts below 3 m/s (a creep or tap at the line); a press
at speed, and any press above 3 m/s, works as before (10 s red lock, nothing remembered).
"""
from types import SimpleNamespace as NS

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
  p, sm = planner(), red_scene(speed=2.)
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
  # route 9 02:21:17: gas while braking for a red, the model flipped to go. Kept only below 3 m/s (the incident was
  # at 36 km/h: a press at speed now works as before, see test_a_press_at_speed_is_not_remembered)
  p, sm = planner(), red_scene(speed=2.)
  run(p, sm)
  set_model(sm, 2., 'green')
  run(p, sm, n=5, gas=True)
  set_model(sm, 2., 'red')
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
  p, sm = planner(), red_scene(speed=2.)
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
  p, sm = planner(), red_scene(speed=2.)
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



# The review reproductions live in test_signal_gas_latch_table.py.

def set_distance(sm, distance):
  sm['modelV2'].position.x = [distance*i/32 for i in range(33)]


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


def test_a_press_at_speed_is_not_remembered():
  # scope: above 3 m/s the press is a drive-off: the old 10 s red lock, nothing latched, no later resurrection
  p, sm = planner(), red_scene()
  run(p, sm)
  assert p.xState.name == 'e2eStop'
  run(p, sm, n=5, gas=True)
  assert p._gas_stop_remaining is None and p.traffic_starting_count > 0
  set_model(sm, 10., 'green')
  states = run(p, sm, n=20, gas=False)
  assert set(states) == {'e2eCruise'} and p.stop_dist >= 300.


def test_a_restored_stop_hands_over_to_a_lead_only_when_the_filtered_model_distance_agrees():
  # r3: latch a 40 m stop at 2 m/s, a 12 m red plan under the pedal pulls the filtered model distance in to ~12 m;
  # after one frame of release the red plan moves out to 30 m and a lead appears at 20 m: close to the latched point's
  # side of the line but not to the filtered model distance, so the stop is kept. Without the filtered-distance veto
  # (the round-2 predicate) it handed over to lead.
  p, sm = planner(), red_scene(speed=2.)
  run(p, sm)
  assert p.xState.name == 'e2eStop' and p.stop_dist > 30.
  set_distance(sm, 12.)
  run(p, sm, n=30, gas=True)
  run(p, sm, n=1, gas=False)
  set_distance(sm, 30.)
  sm['radarState'].leadOne = NS(status=True, dRel=20., vLead=0.)
  states = run(p, sm, n=3)
  assert p.xState.name == 'e2eStop' and 'lead' not in states
