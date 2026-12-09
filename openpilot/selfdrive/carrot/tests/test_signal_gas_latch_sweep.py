# ruff: noqa: E701, E501, C408, B905  # sweep 2 is the twin oracle kept verbatim from the oracle review
"""Random sweeps of the gas latch (permanent, fixed seeds).

Sweep 1 compares against the release planner; sweep 2 (twin oracle, R2/R3/R5) compares each scenario with a copy of the
branch planner that never sees the gas pedal, so a latch that never restores (R5) or never lets go (R3) fails.

Sweep 1:

Oracle taken from inputs and the release trace only: until the first frame where the driver presses gas below 3 m/s
while the release planner is in a signal stop (e2eStop / e2eStopped), the latch cannot have armed, so every frame
(state, stop distance, cruise target) must equal the release planner's. Invariants checked on the branch planner on
every frame: no stop origin outside a stop state, nothing latched above 3 m/s or while detection is off.
The release source is pinned by commit; a missing commit fails the test instead of skipping it.
"""
import random
import subprocess
from types import SimpleNamespace as NS

import collections
from tools.signal_analysis.replay_signal_assist import REPO, planner_class
from tools.signal_analysis.test_signal_assist_planner import inputs
from openpilot.selfdrive.carrot.tests.test_signal_gas_latch_table import render

RELEASE_COMMIT = 'c384db1'  # the release this branch was cut from
PATH = 'openpilot/selfdrive/carrot/carrot_functions.py'
STOP = ('e2eStop', 'e2eStopped')
SEED, RUNS = 20261209, 1500
TWIN_SEED, TWIN_RUNS = 20261210, 1000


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


# --- sweep 2: gas-stripped twin oracle (rules R2 twin holds/new free, R3 new holds/twin free, R5 no restore) ---
def twin_render(sm, s):
  speed, kind, dist = s['speed'], s['plan'], s['dist']
  sm['carState'].vEgo = sm['carState'].vEgoCluster = speed
  m = sm['modelV2']
  m.position.y = [0.] * 33
  if kind == 'red':
    m.velocity.x = [speed] + [0.] * 32
  elif kind == 'go':
    m.velocity.x = [speed] + [15.] * 32
  elif kind == 'taper':
    m.velocity.x = [speed] + [10. - 4.*i/31 for i in range(32)]
    m.position.y = [6.*i/32 for i in range(33)]
  elif kind == 'slow':
    m.velocity.x = [speed] + [4.5] * 32
  elif kind == 'slowside':  # v2r2-415: slows to 4.5 m/s on a path that leaves the lane
    m.velocity.x = [speed] + [4.5] * 32
    m.position.y = [6.*i/32 for i in range(33)]
  elif kind == 'off':
    m.velocity.x = [speed] + [1.] * 32
  m.position.x = [dist*i/32 for i in range(33)]


def twin_make(src):
  cls, ns = planner_class(src)
  ns['get_carrot_man'] = lambda sm: sm.get('carrotMan')
  return cls()


def twin_apply(p, sm, s, ch, gas_ok):
  for k, v in ch.items():
    if k in ('speed', 'plan', 'dist'): s[k] = v
    elif k == 'gas': sm['carState'].gasPressed = v and gas_ok
    elif k == 'soft': sm['carState'].softHoldActive = v
    elif k == 'blinker': sm['carState'].leftBlinker = v
    elif k == 'lead': sm['radarState'].leadOne = NS(status=v is not None, dRel=v or 0., vLead=2.)
    elif k == 'detect':
      p.trafficLightDetectMode = 2 if v == 'high' else v
      p.myDrivingMode = type(p.myDrivingMode).High if v == 'high' else type(p.myDrivingMode).Normal
    elif k == 'carrot': sm['carrotMan'] = NS(trafficState=v, atcType='', activeCarrot=0, xDistToTurn=0, desiredSpeed=250)
    else: raise KeyError(k)


def twin_run(src, steps, gas_ok):
  p, sm = twin_make(src), inputs()
  sm['radarState'].leadOne = NS(status=False, dRel=0., vLead=0.)
  s = dict(speed=0., plan='go', dist=120.)
  out = []
  for n, ch in steps:
    twin_apply(p, sm, s, ch, gas_ok)
    twin_render(sm, s)
    v = sm['modelV2'].velocity.x
    for _ in range(n):
      p.update(sm, 80., 'acc')
      out.append(NS(state=p.xState.name, stop=float(p.stop_dist), cruise=float(p.v_cruise), ts=p.trafficState.name,
                    gas=bool(sm['carState'].gasPressed) if gas_ok else None, speed=s['speed'],
                    det_off=p.trafficLightDetectMode == 0 or p.myDrivingMode.name == 'High',
                    carrot=getattr(sm.get('carrotMan'), 'trafficState', 0), soft=sm['carState'].softHoldActive,
                    lead=sm['radarState'].leadOne.dRel if sm['radarState'].leadOne.status else None,
                    raw_go=v[-1] > 5.0 or v[-1] > v[0] + 2.0))
  return out


def held(f):
  return f.state in STOP and (f.stop < 300. or f.cruise < .1 or bool(f.soft))


def twin_check(new, twin):
  """Violations of the pedal rules: a list of (frame, rule). Inputs and the twin only, never the planner's latch."""
  bad = []
  ep_red = pressed_in_ep = det_off_since_press = False
  win = False
  press = None
  through_until = -1
  go_frames = 0
  twin_lead_exit = False  # the twin left its stop to follow a lead: the restored stop's stricter handover (r1-771)
  rel_speed = None  # speed at the last release: without the pedal the car does not speed up past it
  for i, (a, b) in enumerate(zip(new, twin)):
    go_frames = go_frames + 1 if a.raw_go else 0
    prev_a = new[i-1] if i else None
    prev_b = twin[i-1] if i else None
    if held(b) and not (prev_b and held(prev_b)):  # a twin stop episode starts: a model red, or a soft hold
      ep_red = b.state == 'e2eStop' and not b.soft
      pressed_in_ep = det_off_since_press = False
    if not held(b):
      pressed_in_ep = det_off_since_press = False
      if prev_b is not None and held(prev_b):
        twin_lead_exit = b.state == 'lead'
    else:
      twin_lead_exit = False
    nav_green = prev_a is not None and prev_a.carrot == 1 and a.carrot == 2
    if nav_green and press is not None and a.gas:
      press.nav = True
      press.eligible = False  # navigation red->green under the pedal ends the latch (10 s lock)
    if a.gas and not (prev_a and prev_a.gas):
      j = max(i - 1, 0)
      accepted = (any(t.ts == 'green' for t in twin[j:i + 1])
                  and any(t.state == 'e2eCruise' for t in twin[j:j + 11]))  # the stop departs on this green anyway
      press = NS(new_held=prev_a is not None and held(prev_a), left=False, win=win, twin_red=(ep_red and held(twin[j])) or win,
                 accepted=accepted, start_speed=a.speed, det_off=a.det_off, point=(twin[j].stop if twin[j].stop < 300. else 0.) if held(twin[j]) else None,
                 through=False, nav=False, in_stop=prev_a is not None and prev_a.state == 'e2eStop', travelled=0.)
      press.eligible = (press.start_speed < 3. and prev_a is not None and prev_a.state in STOP and not press.det_off
                        and press.twin_red and not press.accepted)
    if a.gas:
      pressed_in_ep = pressed_in_ep or held(b)
      det_off_since_press = det_off_since_press or a.det_off
      press.travelled += a.speed * .05
      if a.speed >= 3.:  # 023d309 scope: crossing 3 m/s under the pedal drops the latch with the 10 s lock
        press.through = True
        press.eligible = False
        through_until = max(through_until, i + 200)
      if a.state == 'e2eStop' and not press.eligible:  # a red met under the pedal: release's entry + 10 s lock
        through_until = max(through_until, i + 201)
      press.left = press.left or not held(a)
      press.det_off = press.det_off or a.det_off
      press.eligible = press.eligible and not press.det_off
      if press.in_stop and (press.start_speed >= 3. or press.det_off or press.accepted or not ep_red):
        through_until = max(through_until, i + 200)  # E6 a press the latch does not take: e2eStop's 10 s red lock
      if press.point is not None and press.travelled > press.point and a.speed > 3.:
        press.through = True
        through_until = max(through_until, i + 200)  # E4 drove past the stop point under the pedal: release's 10 s override
      continue
    det_off_since_press = det_off_since_press or (pressed_in_ep and a.det_off)
    if prev_a is not None and prev_a.gas and press is not None:
      rel_speed = a.speed
      win = (a.speed < 3. and press.start_speed < 3. and press.new_held and press.left and not press.det_off
             and not press.through and not press.nav
             and (press.win or (press.twin_red and not press.accepted)))
    if win and ((b.ts == 'red' and not a.raw_go) or a.det_off or nav_green):
      win = False
    if a.soft or (rel_speed is not None and a.speed > rel_speed + .5):
      continue  # the car's own hold, or a speed-up no planner state can cause
    if win and not held(a):
      if a.state != 'lead':
        bad.append((i, 'R5 released below 3 m/s at a red, new free'))
      win = False
    if held(b) and b.ts == 'red' and not held(a):  # holds without a red are the wait window's (R5)
      if a.raw_go and b.ts == 'red' and go_frames <= 20:
        pass  # E1 the model plans go now; the twin holds on a filtered state that lags it
      elif pressed_in_ep and (det_off_since_press or not ep_red):
        pass  # E2/E3 pedal in a stop with detection off, or in a stop no model red made: as release
      elif i < through_until:
        pass
      elif a.state == 'lead' and a.lead is not None and a.lead <= b.stop + 2.:
        pass  # E5 following a lead that stops short of the twin's stop point
      else:
        bad.append((i, 'R2 twin holds, new free'))
    if (held(a) and not held(b) and not win and b.state != 'lead' and not twin_lead_exit and press is not None and press.eligible  # a lead past the latched point (r1-771)
        and not any(held(t) for t in twin[max(0, i - 12):i])):  # e2eStopped's 0.5 s departure count, offset
      bad.append((i, 'R3 new holds, twin free'))
  return bad


TWIN_VALS = dict(speed=[0., .4, 1., 2., 5.5, 10.], plan=['red', 'go', 'taper', 'slow', 'slowside', 'off'],
            dist=[3., 15., 20., 40., 120.], gas=[False, True], soft=[0, 1], lead=[None, 5., 28., 80.],
            detect=[2, 2, 1, 0, 'high'], carrot=[0, 1, 2], blinker=[False, True])
TWIN_PREFIX = [[], [(20, {'speed': 10., 'plan': 'red', 'dist': 40.})],
          [(20, {'speed': 10., 'plan': 'red', 'dist': 40.}), (20, {'speed': 0., 'dist': 3.})],
          [(20, {'speed': 2., 'plan': 'red', 'dist': 40.})]]


def twin_generate(rng):
  steps = list(rng.choice(TWIN_PREFIX))
  speed = steps[-1][1]['speed'] if steps else 0.
  gas = False
  for _ in range(rng.randint(3, 9)):
    ch = {}
    for k, vals in TWIN_VALS.items():
      p = .5 if k in ('gas', 'speed', 'plan') else .15
      if rng.random() < p:
        ch[k] = rng.choice(vals)
    # physical: the car speeds up only under a pedal already down, and soft hold only at standstill
    if 'speed' in ch and ((ch['speed'] > speed and not (gas and ch.get('gas', gas))) or ch.get('gas', gas) != gas):
      del ch['speed']  # no speed change on the step the pedal goes down or up
    if ch.get('soft') and gas:
      del ch['soft']  # soft hold needs the pedal up for a while
    if ch.get('soft'):
      ch['speed'], ch['gas'] = 0., False
    elif ch.get('speed') or ch.get('gas'):
      ch['soft'] = 0
    speed, gas = ch.get('speed', speed), ch.get('gas', gas)
    steps.append((rng.choice([1, 2, 3, 5, 10, 20, 40]), ch))
  return steps




def test_latch_twin_oracle_sweep():
  src = (REPO/PATH).read_text(encoding='utf-8')
  rng = random.Random(TWIN_SEED)
  counts = collections.Counter()
  first = {}
  for _ in range(TWIN_RUNS):
    steps = twin_generate(rng)
    bad = twin_check(twin_run(src, steps, True), twin_run(src, steps, False))
    for frame, rule in bad:
      counts[rule] += 1
      first.setdefault(rule, (frame, steps))
  assert not counts, (dict(counts), first)
