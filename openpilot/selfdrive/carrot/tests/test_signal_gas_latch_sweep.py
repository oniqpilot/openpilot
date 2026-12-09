"""Random sweep of the gas latch against the release planner (permanent, fixed seed).

Oracle taken from inputs and the release trace only: until the first frame where the driver presses gas below 3 m/s
while the release planner is in a signal stop (e2eStop / e2eStopped), the latch cannot have armed, so every frame
(state, stop distance, cruise target) must equal the release planner's. Invariants checked on the branch planner on
every frame: no stop origin outside a stop state, nothing latched above 3 m/s or while detection is off.
The release source is pinned by commit; a missing commit fails the test instead of skipping it.
"""
import random
import subprocess
from types import SimpleNamespace as NS

from tools.signal_analysis.replay_signal_assist import REPO, planner_class
from tools.signal_analysis.test_signal_assist_planner import inputs
from openpilot.selfdrive.carrot.tests.test_signal_gas_latch_table import render

RELEASE_COMMIT = 'c384db1'  # the release this branch was cut from
PATH = 'openpilot/selfdrive/carrot/carrot_functions.py'
STOP = ('e2eStop', 'e2eStopped')
SEED, RUNS = 20261209, 1500


def source_at_release():
  out = subprocess.run(['git', 'show', f'{RELEASE_COMMIT}:{PATH}'], cwd=REPO, capture_output=True, check=False)
  assert out.returncode == 0, f'release source {RELEASE_COMMIT} not found: {out.stderr.decode()[:200]}'
  return out.stdout.decode('utf-8')


def make(src):
  cls, ns = planner_class(src)
  ns['get_carrot_man'] = lambda sm: sm.get('carrotMan')
  return cls()


def generate(rng):
  menu = {'speed': [0., .4, 1., 2., 5.5, 10.], 'plan': ['red', 'go', 'taper', 'slowoff', 'slow', 'off'],
          'dist': [3., 20., 40., 120.], 'gas': [False, True], 'soft': [0, 1], 'lead': [None, 5., 28., 80.],
          'detect': [2, 1, 0, 'high'], 'carrot': [0, 1, 2], 'blinker': [False, True]}
  steps = []
  for _ in range(rng.randint(3, 9)):
    change = {k: rng.choice(v) for k, v in menu.items() if rng.random() < .35}
    steps.append((rng.choice([1, 2, 3, 5, 10, 20]), change))
  return steps


def run_pair(release, branch, steps):
  """Drive both planners with the same inputs. Returns (frames compared, invariant violations)."""
  sms = [inputs() for _ in range(2)]
  for sm in sms:
    sm['radarState'].leadOne = NS(status=False, dRel=0., vLead=0.)
  s = {'speed': 0., 'plan': 'go', 'dist': 120.}
  compared, violations, may_differ = 0, [], False
  for n, change in steps:
    for k, v in change.items():
      for p, sm in ((release, sms[0]), (branch, sms[1])):
        if k in s:
          s[k] = v
        elif k == 'gas':
          sm['carState'].gasPressed = v
        elif k == 'soft':
          sm['carState'].softHoldActive = v
        elif k == 'blinker':
          sm['carState'].leftBlinker = v
        elif k == 'lead':
          sm['radarState'].leadOne = NS(status=v is not None, dRel=v or 0., vLead=2.)
        elif k == 'detect':
          p.trafficLightDetectMode = 2 if v == 'high' else v
          p.myDrivingMode = type(p.myDrivingMode).High if v == 'high' else type(p.myDrivingMode).Normal
        elif k == 'carrot':
          sm['carrotMan'] = NS(trafficState=v, atcType='', activeCarrot=0, xDistToTurn=0, desiredSpeed=250)
    for sm in sms:
      render(sm, s)
    for _ in range(n):
      armed_here = (not may_differ and sms[0]['carState'].gasPressed and s['speed'] < 3.0
                    and release.xState.name in STOP)
      release.update(sms[0], 80., 'acc')
      branch.update(sms[1], 80., 'acc')
      may_differ |= armed_here
      if not may_differ:
        a = (release.xState.name, round(float(release.stop_dist), 2), round(float(release.v_cruise), 2))
        b = (branch.xState.name, round(float(branch.stop_dist), 2), round(float(branch.v_cruise), 2))
        compared += 1
        if a != b:
          violations.append(('frame differs from release', a, b))
      if branch._stop_origin is not None and branch.xState.name not in STOP:
        violations.append(('origin outside a stop', branch.xState.name))
      if branch._gas_stop_remaining is not None and not sms[1]['carState'].gasPressed and s['speed'] >= 3.0:
        violations.append(('latched at speed', s['speed']))
      if branch._gas_stop_remaining is not None and (branch.trafficLightDetectMode == 0
                                                     or branch.myDrivingMode.name == 'High'):
        violations.append(('latched with detection off',))
      if violations:
        return compared, violations
  return compared, violations


def test_latch_sweep_matches_release_until_a_creep_arms_it():
  src = source_at_release()
  branch_src = (REPO/PATH).read_text(encoding='utf-8')
  rng = random.Random(SEED)
  total = 0
  for _ in range(RUNS):
    steps = generate(rng)
    compared, violations = run_pair(make(src), make(branch_src), steps)
    assert not violations, (violations[0], steps)
    total += compared
  assert total > 10000  # the sweep really compared frames
