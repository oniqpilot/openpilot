"""「정지합니다」 is announced only once a model signal stop has held, not on its first frame.

Route 9 (2026-12-07): stop entries that collapsed after 0.2-0.7 s still announced, e.g. a side-lane red at a tunnel
entrance and 02:23:08.6, 84 m out, dropped 0.2 s later. Entry and braking are unchanged; only the voice waits.
"""
from types import SimpleNamespace as NS

from tools.signal_analysis.replay_signal_assist import REPO, planner_class
from tools.signal_analysis.test_signal_assist_planner import inputs


def planner():
  cls, _ = planner_class((REPO/'openpilot/selfdrive/carrot/carrot_functions.py').read_text(encoding='utf-8'))
  return cls()


def scene():
  sm = inputs(speed=15., distance=80.)
  sm['radarState'].leadOne = NS(status=False, dRel=0., vLead=0.)
  return sm


def plan(sm, red):
  sm['modelV2'].velocity.x = [15.] + ([0.] * 32 if red else [15.] * 32)


def run(p, sm, n):
  announced, states = [], []
  for _ in range(n):
    p.update(sm, 80., 'acc')
    announced.append('trafficStopping' in p.events.events)
    states.append(p.xState.name)
  return announced, states


def test_a_stop_that_collapses_within_the_delay_is_not_announced():
  p, sm = planner(), scene()
  run(p, sm, 20)  # green cruise
  plan(sm, red=True)
  announced, states = run(p, sm, 20)
  entry = states.index('e2eStop')
  announced = announced[:entry + 4]
  p, sm = planner(), scene()  # replay the same frames, then drop the stop 0.2 s after entry
  run(p, sm, 20)
  plan(sm, red=True)
  run(p, sm, entry + 4)
  assert p.xState.name == 'e2eStop'  # braking starts on the first red frame, as before
  plan(sm, red=False)
  more, states = run(p, sm, 40)
  assert states[-1] == 'e2eCruise'
  assert not any(announced + more)


def test_a_held_stop_is_announced_once_after_the_delay():
  p, sm = planner(), scene()
  run(p, sm, 20)
  plan(sm, red=True)
  announced, states = run(p, sm, 40)
  entry = states.index('e2eStop')
  first = announced.index(True)
  assert 0.7 <= (first - entry) * .05 <= 0.85
  assert announced.count(True) == 1
