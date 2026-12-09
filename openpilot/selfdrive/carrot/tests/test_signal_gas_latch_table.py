"""Gas latch at a red signal stop, case by case (see the table above CarrotPlanner._clear_gas_stop_latch).

Each row drives the planner through steps and checks the frames of its last step. Dimensions: whether a model-red
stop was latched, raw plan (red / go / slowing) and filtered state at release, speed at release, soft hold, signal
detection mode, lead, and the navigation signal. Rows marked with a review id reproduce that review finding.
"""
from types import SimpleNamespace as NS

import pytest

from tools.signal_analysis.replay_signal_assist import REPO, planner_class
from tools.signal_analysis.test_signal_assist_planner import inputs

STOP = ('e2eStop', 'e2eStopped')


def make_planner():
  cls, ns = planner_class((REPO/'openpilot/selfdrive/carrot/carrot_functions.py').read_text(encoding='utf-8'))
  ns['get_carrot_man'] = lambda sm: sm.get('carrotMan')
  return cls()


def render(sm, s):
  speed, kind, dist = s['speed'], s['plan'], s['dist']
  sm['carState'].vEgo = sm['carState'].vEgoCluster = speed
  model = sm['modelV2']
  model.position.y = [0.] * 33
  if kind == 'red':
    model.velocity.x = [speed] + [0.] * 32
  elif kind == 'go':
    model.velocity.x = [speed] + [15.] * 32
  elif kind == 'taper':  # r3: 10 -> 6 m/s, 6 m to the side: both "go" (> 5 m/s) and "slower than 0.7 x now"
    model.velocity.x = [speed] + [10. - 4.*i/31 for i in range(32)]
    model.position.y = [6.*i/32 for i in range(33)]
  elif kind == 'slow':  # slows but neither stops nor goes
    model.velocity.x = [speed] + [4.5] * 32
  elif kind == 'off':  # at standstill: far and slow, neither a stop nor a go plan
    model.velocity.x = [speed] + [1.] * 32
  model.position.x = [dist*i/32 for i in range(33)]


def drive(steps):
  p, sm = make_planner(), inputs()
  sm['radarState'].leadOne = NS(status=False, dRel=0., vLead=0.)
  s = {'speed': 0., 'plan': 'go', 'dist': 120.}
  trace = []
  for n, change in steps:
    trace = []
    for key, value in change.items():
      if key in ('speed', 'plan', 'dist'):
        s[key] = value
      elif key == 'gas':
        sm['carState'].gasPressed = value
      elif key == 'soft':
        sm['carState'].softHoldActive = value
      elif key == 'lead':
        sm['radarState'].leadOne = NS(status=value is not None, dRel=value or 0., vLead=2.)
      elif key == 'detect':
        if value == 'high':
          p.myDrivingMode = type(p.myDrivingMode).High
        else:
          p.trafficLightDetectMode = value
      elif key == 'carrot':
        sm['carrotMan'] = NS(trafficState=value, atcType='', activeCarrot=0, xDistToTurn=0, desiredSpeed=250)
      else:
        raise KeyError(key)
    render(sm, s)
    for _ in range(n):
      p.update(sm, 80., 'acc')
      trace.append(NS(state=p.xState.name, stop=p.stop_dist, cruise=p.v_cruise,
                      announced='trafficStopping' in p.events.events))
  return p, trace


APPROACH = [(20, {'speed': 10., 'plan': 'red', 'dist': 40.})]
SLOW_APPROACH = [(20, {'speed': 2., 'plan': 'red', 'dist': 40.})]
STOPPED = APPROACH + [(20, {'speed': 0., 'dist': 3.})]


def held(p, t):
  return all(f.state in STOP and f.stop < 300. for f in t)


def held_not_replanned(p, t):  # the latched point, not a target re-planned from the go plan seen under the pedal
  return held(p, t) and all(b.stop <= a.stop + .5 for a, b in zip(t, t[1:], strict=False))


def free(p, t):
  return all(f.state not in STOP and f.stop >= 300. for f in t)


def ends_stopped(p, t):
  return t[-1].state in STOP and t[-1].stop < 40. and 'lead' not in [f.state for f in t]


def ends_at_nearer_red(p, t):
  return ends_stopped(p, t) and t[-1].stop < 25.


def ends_free(p, t):
  return t[-1].state not in STOP and t[-1].stop >= 300.


def ends_without_obstacle(p, t):  # an 'off' signal at speed keeps e2eStop without a target, as before
  return t[-1].stop >= 300.


def ends_lead(p, t):
  return t[-1].state == 'lead'


def silent(p, t):
  return not any(f.announced for f in t)


ROWS = [
  # --- arm: only a model-red stop, only while the signal is not green
  ('v2r1-777 soft hold without a red, gas, release under green', [
    (5, {'speed': 0., 'plan': 'go'}), (1, {'soft': 1}), (4, {'soft': 0, 'gas': True}), (40, {'gas': False})], free),
  ('red stop then soft hold, creep under a go plan, release at 1 m/s', STOPPED + [
    (10, {'soft': 1}), (10, {'soft': 0, 'gas': True, 'speed': 1., 'plan': 'go'}), (1, {'gas': False, 'speed': .5}),
    (60, {'speed': 0.})], held),
  ('red stop then soft hold, green, gas, release at 1 m/s: departs as before', STOPPED + [
    (20, {'soft': 1, 'plan': 'go'}), (10, {'soft': 0, 'gas': True, 'speed': 1.}), (40, {'gas': False, 'speed': 1.})], free),
  ('a second press after a creep, while the go plan persists', STOPPED + [
    (10, {'gas': True, 'speed': 1., 'plan': 'go'}), (1, {'gas': False, 'speed': .5}), (30, {'speed': 0.}),
    (5, {'gas': True, 'speed': 1.}), (1, {'gas': False, 'speed': .5}), (60, {'speed': 0.})], held),
  ('a tap during the slow-roll hold under a go plan', SLOW_APPROACH + [
    (15, {'plan': 'go'}), (3, {'gas': True}), (1, {'gas': False}), (60, {'speed': 0.})], held),
  ('creep, brake into soft hold, gas again under the same go plan', STOPPED + [
    (10, {'gas': True, 'speed': 1., 'plan': 'go'}), (1, {'gas': False, 'speed': .5}), (20, {'speed': 0., 'soft': 1}),
    (5, {'soft': 0, 'gas': True, 'speed': 1.}), (1, {'gas': False, 'speed': .5}), (60, {'speed': 0.})], held),
  # --- release below 3 m/s: restore and wait for a red the raw plan confirms
  ('r1-831 1-3 frame tap at standstill under a go plan', STOPPED + [
    (2, {'gas': True, 'speed': .4, 'plan': 'go'}), (1, {'gas': False, 'speed': .2}), (60, {'speed': 0.})], held),
  ('a-r1 B4 short tap: waits through go, red at the line, then departs on green', STOPPED + [
    (2, {'gas': True, 'speed': .4, 'plan': 'go'}), (30, {'gas': False, 'speed': 0.}), (20, {'plan': 'red', 'dist': 3.}),
    (20, {'plan': 'go'})], ends_free),
  # --- release at speed
  ('r1-774 12 go frames under the pedal, raw stop on release (stale filtered green)', APPROACH + [
    (12, {'gas': True, 'plan': 'go', 'dist': 140.}), (20, {'gas': False, 'plan': 'red', 'dist': 29.})],
   held_not_replanned),
  ('v2r1-833 false red tapped, go plan on release: no obstacle from the release frame', [
    (20, {'speed': 10., 'plan': 'red', 'dist': 15.}), (2, {'gas': True}), (20, {'gas': False, 'plan': 'go', 'dist': 70.})], free),
  ('go under the pedal, go 3 frames after release, then a real red at 29 m', APPROACH + [
    (12, {'gas': True, 'plan': 'go', 'dist': 140.}), (3, {'gas': False}), (30, {'plan': 'red', 'dist': 29.})],
   ends_stopped),
  ('released into a go plan, then a slowing plan that is not a stop: no stop frame', [
    (20, {'speed': 5.5, 'plan': 'red', 'dist': 40.}), (5, {'gas': True}), (5, {'gas': False, 'plan': 'go'}),
    (30, {'plan': 'slow'})], free),
  ('r3-673 release into a path that is both go and slowing', APPROACH + [
    (5, {'gas': True}), (25, {'gas': False, 'plan': 'taper', 'dist': 70.})], ends_free),
  ('a slowing plan that is not a stop releases a stop restored at 5.5 m/s', [
    (20, {'speed': 5.5, 'plan': 'red', 'dist': 40.}), (5, {'gas': True}), (30, {'gas': False, 'plan': 'slow'})],
   ends_without_obstacle),
  # --- signal detection off
  ('r1-809 detection mode 0 under the pedal', SLOW_APPROACH + [
    (5, {'gas': True}), (1, {'detect': 0}), (40, {'gas': False, 'speed': 0.})], free),
  ('r1-809 High driving mode under the pedal', SLOW_APPROACH + [
    (5, {'gas': True}), (1, {'detect': 'high'}), (40, {'gas': False, 'speed': 0.})], free),
  ('v2r1-660 detection off after a slow release', SLOW_APPROACH + [
    (2, {'gas': True}), (3, {'gas': False}), (40, {'detect': 0, 'speed': 0.})], ends_free),
  # --- lead
  ('r1-771 lead beyond the latched point while the model plans 120 m', SLOW_APPROACH + [
    (30, {'gas': True, 'plan': 'go', 'dist': 120.}), (1, {'lead': 80.}), (5, {'gas': False})], ends_stopped),
  ('r3-678 lead past a nearer red the model confirms under the pedal', SLOW_APPROACH + [
    (30, {'gas': True, 'dist': 20.}), (40, {'gas': False, 'lead': 28.})], ends_at_nearer_red),
  ('v2r1-679 release on the frame the raw plan shows a nearer red, lead past it', SLOW_APPROACH + [
    (30, {'gas': True, 'plan': 'go', 'dist': 120.}), (40, {'gas': False, 'plan': 'red', 'dist': 20., 'lead': 28.})], ends_stopped),
  ('a lead before the latched point takes over', APPROACH + [
    (3, {'gas': True}), (3, {'lead': 20.}), (3, {'gas': False})], ends_lead),
  # --- navigation signal
  ('r1-482 CarrotMan red to green under the pedal', [
    (20, {'speed': 10., 'plan': 'red', 'dist': 40., 'carrot': 1}), (3, {'gas': True}), (2, {'carrot': 2}),
    (10, {'gas': False})], free),
  # --- announcement
  ('v2r1-847 a model stop replaced by soft hold the next update is not announced', [
    (20, {'speed': 15., 'plan': 'go', 'dist': 80.}), (4, {'plan': 'red'}),  # enters on the 4th red frame
    (40, {'speed': 0., 'soft': 1, 'plan': 'off', 'dist': 30.})], silent),
]


@pytest.mark.parametrize('steps,check', [r[1:] for r in ROWS], ids=[r[0] for r in ROWS])
def test_gas_latch_table(steps, check):
  p, trace = drive(steps)
  assert check(p, trace), [(f.state, round(f.stop, 1)) for f in trace[:8]]
