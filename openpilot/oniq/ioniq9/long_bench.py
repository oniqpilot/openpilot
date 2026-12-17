#!/usr/bin/env python3
"""Alpha-long bench replay for the Ioniq 9 (checks B1-B5 of the alpha-long readiness report), before any road test.

Recorded drives (fork 0.x rlogs) run through the stock car port with OUR opendbc in alpha long (panda param 1037, the
angle camera-SCC harness) and through libsafety (the C safety this checkout pins, ALLOW_DEBUG build):

  RX   every frame of buses 0-2 -> the panda RX hook and the car port (CarInterface.update), in log order, 100 Hz
  FWD  every camera frame of interest (bus 2: 0x160, 0x1A0) -> the panda forward hook, before its RX (as on the panda)
  TX   the logged openpilot's carControl (12.16 fork) -> our controller (CarInterface.apply) -> each frame -> the TX hook

  .venv/bin/python -m openpilot.oniq.ioniq9.long_bench --out r.json <route prefix> [--camera-only] [--stall]

What it can show, and what it cannot (stated first, as in the report):
  - The camera never sees our 0x1A0 and the logged ESC answered 12.16's frames, not ours. So this shows only whether our
    ESC-facing output stays inside what this ESC took from 12.16, and how long a drive would sit in camera-visible states
    that 12.16 never tested. It cannot show that the camera or the ESC would not fault.
  - The forward hook sees bus and address only, never the payload. "Every camera 0x160 is forwarded byte for byte" is
    therefore a property of the address (B1 counts it per frame and splits the non-idle FCA frames out, nothing more).
  - "Ours" is our controller driven by the 12.16 openpilot's engagement and accel, not by S4's own engage logic.

Checks (all per route; `aggregate` sums routes):
  B1  camera 0x160: frames forwarded / blocked, the non-idle (FCA) ones apart; our 0x160 TX (expected none).
  B2  our 0x1A0: every DBC signal's values against 12.16's sent frames (src 128) and the camera's own (src 2), counter
      +1 per frame, checksum, accel inside the panda's [-3.5, 2.0]; values 12.16 never sent are listed.
  B3  camera-visible exposure: a camera SCC model (CameraModel) against our accepted ACCMode; run lengths of "ours active,
      camera not engaged" against the 2.76 s that 12.16 shows the camera tolerated. Two brackets: the camera MAIN as the
      driver's real presses leave it (b3_model: these drivers never pressed MAIN, 12.16 did) and MAIN always on
      (b3_model_main_on). The model is a bracket, not a bound: it re-engages on every SET / RES release (the stock drive
      shows one ignored RES), checks no held brake at re-engage, and knows none of the camera's own refusals. 12.16's own
      sent ACCMode 1/2 against the logged camera 0 with ACC_REQ 1, and camera 4 (b3_1216, b3_1216_cam4), must give the
      report's 13 runs / 24.2 s / 2.76 s and 0 s: that calibrates the run accounting. `seconds` gives, per route, how much of 12.16's engaged time our
      accepted frames cover (the panda here engages on the driver's buttons, 12.16's did not always).
  B4  (--stall) card stalls of 1, 3, 10, 50 of our 0x1A0 frames while engaged: the camera's 0x1A0 stays blocked (a gap,
      not a takeover) and what our first frame after the stall carries.
  B5  every real brake rising edge while ours is active: the panda drops controls on that frame, and our next 0x1A0 is
      ACCMode 0 / aReq 0 and accepted.
Keep logs and outputs out of git.
"""
import argparse
import json
import os
import pickle
import subprocess
import sys
from collections import Counter, defaultdict

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
FORK_SCHEMA = os.path.join(REPO, 'openpilot', 'oniq', 'schema', 'fork')

CC_FIELDS = ('enabled', 'latActive', 'longActive', 'actuators.steeringAngleDeg', 'actuators.accel', 'actuators.longControlState',
             'cruiseControl.cancel', 'cruiseControl.resume', 'cruiseControl.override', 'hudControl.setSpeed',
             'hudControl.leadDistanceBars')
SCC_CONTROL, ADRV_0x160 = 0x1A0, 0x160
FCA_IDLE = bytes.fromhex('0000000000fffc0100a8001000')  # bytes 3-15 of the camera's idle 0x160 on this car (report §2.1)
ACCEL_MIN, ACCEL_MAX = -3.5, 2.0       # the panda's HYUNDAI_LONG_LIMITS
TOLERATED_S = 2.76                     # longest "ours active, camera off" 12.16 ran with no camera fault (report §2.2)
STALL_FRAMES = (1, 3, 10, 50)          # our 0x1A0 frames (50 Hz) a card stall drops
ENGAGED = (1, 2)                       # SCC ACCMode: 1 active, 2 override (gas)
DISTINCT_CAP = 256                     # a signal with more distinct values is compared by range
STALE_S = 0.1                          # our last accepted 0x1A0 older than this: the ESC is getting none from us
GAP_S = 0.5                            # log time without samples that ends a run (cut segment, missing data)


def esc_mode(last_accepted: int, frame_mode: int, accepted: bool) -> int:
  """The ACCMode the ESC last received: a refused frame never reaches it."""
  return frame_mode if accepted else last_accepted


# ---- pure parts (tested in tests/test_long_bench.py) --------------------------------------------------------------

def decode(msg, dat: bytes) -> dict:
  """Every signal of a DBC message, physical value (opendbc's own bit extraction)."""
  out = {}
  for name, s in msg.sigs.items():
    v = s.get_raw_value(dat)
    if s.is_signed and v >> (s.size - 1):
      v -= 1 << s.size
    out[name] = round(v * s.factor + s.offset, 6)
  return out


class CameraModel:
  """The camera's SCC state as S4 would leave it (no brake hiding, no synthetic buttons), conservatively. 12.16 pressed MAIN
  and SET for the camera, so the logged camera state is used only where those presses cannot explain it:
    - MAIN: the logged one at the start (or always on, `main_on`), then toggled by the driver's real MAIN presses only;
      off -> 0. The stock drive (12-17) booted with the camera MAIN off; it came on at the driver's MAIN press.
    - a real driver-brake rising edge while engaged -> 4 (stock drive: within ~40 ms, n=2)
    - the logged camera leaving 1/2 with its MAIN still on (its own cancel; 12.16 hid the brake, so not a brake) -> that state
    - back to 1 only on the release of a real SET / RES press with MAIN on, at or above the lowest speed the camera engaged
      at in the stock drive (there it engaged ~60 ms after the release, 4 of 4, and once ignored a RES from 4)
    - otherwise it keeps its state; its first state is the logged one. A MAIN press in that same step is applied unless
      the first sample already shows MAIN on (the state after the press), so it is never applied twice nor dropped.
  1 stands for engaged (1 or 2: the gas override is the camera's own, and engaged either way)."""

  def __init__(self, v_engage_min: float, main_on: bool = False):
    self.v_engage_min = v_engage_min
    self.main_on = main_on
    self.state: int | None = None
    self.main: bool | None = None
    self.prev_logged: int | None = None
    self.cause = 'start'

  def step(self, logged: int, logged_main: bool, main_press: bool, brake_edge: bool, set_release: bool, v_ego: float) -> int:
    first = self.state is None
    if first:
      self.main = True if self.main_on else logged_main
      self.state = (1 if logged in ENGAGED else logged) if self.main else 0
    if main_press and not self.main_on and not (first and logged_main):
      self.main = not self.main
    if not self.main:
      if self.state != 0:
        self.state, self.cause = 0, 'main_off'
    elif brake_edge and self.state == 1:
      self.state, self.cause = 4, 'brake'
    elif self.state == 1 and self.prev_logged in ENGAGED and logged not in ENGAGED and logged_main:
      self.state, self.cause = logged, 'camera_own_exit'
    elif set_release and self.state != 1 and v_ego >= self.v_engage_min:
      self.state, self.cause = 1, 'set'
    self.prev_logged = logged
    return self.state


class Runs:
  """Lengths of the runs a condition holds, in seconds of log time; runs past `limit` are kept with their context."""

  def __init__(self, limit: float, keep: int = 100):
    self.limit, self.keep = limit, keep
    self.start: float | None = None
    self.ctx: dict = {}
    self.last_t = 0.
    self.total = 0.
    self.count = 0
    self.longest = 0.
    self.hist: Counter = Counter()
    self.long: list = []

  def step(self, t: float, holds: bool, ctx: dict | None = None):
    if self.start is not None and t - self.last_t > GAP_S:  # no samples in between (a cut segment): end at the last one
      self._close(self.last_t)
    if holds and self.start is None:
      self.start, self.ctx = t, dict(ctx or {})
    elif not holds and self.start is not None:
      self._close(t)
    self.last_t = t

  def finish(self):
    if self.start is not None:
      self._close(self.last_t)

  def _close(self, t: float):
    d = t - self.start
    self.total += d
    self.count += 1
    self.longest = max(self.longest, d)
    self.hist['<=0.5s' if d <= 0.5 else '<=1s' if d <= 1 else f'<={self.limit}s' if d <= self.limit else f'>{self.limit}s'] += 1
    if d > self.limit and len(self.long) < self.keep:
      self.long.append({'t': round(self.start, 2), 'seconds': round(d, 2), **self.ctx})
    self.start = None

  def summary(self) -> dict:
    return {'runs': self.count, 'seconds': round(self.total, 2), 'longest_s': round(self.longest, 2), 'hist': dict(self.hist),
            f'over_{self.limit}s': self.long}


class Values:
  """Per-signal distinct values (capped) and range."""

  def __init__(self):
    self.vals: dict = defaultdict(Counter)
    self.lo: dict = {}
    self.hi: dict = {}

  def add(self, sigs: dict):
    for k, v in sigs.items():
      if len(self.vals[k]) < DISTINCT_CAP or v in self.vals[k]:
        self.vals[k][v] += 1
      else:
        self.vals[k]['_other'] += 1
      self.lo[k] = min(self.lo.get(k, v), v)
      self.hi[k] = max(self.hi.get(k, v), v)

  def to_json(self) -> dict:
    # every kept value and the overflow marker: at most DISTINCT_CAP + 1 entries, so nothing is cut here
    return {k: {'min': self.lo[k], 'max': self.hi[k], 'values': {str(v): n for v, n in c.items()}} for k, c in self.vals.items()}


def unseen(ours: dict, ref: dict, skip=('CHECKSUM', 'COUNTER')) -> dict:
  """Signals whose values in `ours` the reference never had (Values.to_json of both): exact for a signal the reference
  holds every value of, by range once the reference overflowed (`_other`: values it saw but did not keep). Our extrema
  are exact even when our kept values are not, so they are always checked; when ours overflowed against an exact
  reference, values we did not keep cannot be checked and the signal says so (ours_overflow)."""
  out = {}
  for k, o in ours.items():
    if k in skip:
      continue
    r = ref.get(k)
    if r is None:
      out[k] = {'ours': o['values'], 'ref': 'absent'}
      continue
    ref_partial = '_other' in r['values']
    ref_exact = {float(x) for x in r['values'] if x != '_other'}  # by value: the keys may be '1' or '1.0'

    def seen(v: float) -> bool:
      return r['min'] <= v <= r['max'] if ref_partial else float(v) in ref_exact  # noqa: B023
    bad = {v: n for v, n in o['values'].items() if v != '_other' and not seen(float(v))}
    for ext in (o['min'], o['max']):
      if not seen(ext):
        bad.setdefault(str(ext), o['values'].get(str(ext), 'extreme'))
    if bad or ('_other' in o['values'] and not ref_partial):
      out[k] = {'ours_unseen': bad, 'ref_min': r['min'], 'ref_max': r['max'], 'ours_overflow': '_other' in o['values']}
  return out


# ---- log reading (child process: the fork schema and the stock one share capnp ids) ---------------------------------

def _plain(obj, dotted):
  for part in dotted.split('.'):
    obj = getattr(obj, part)
  return str(obj) if hasattr(obj, 'raw') or type(obj).__name__ == '_DynamicEnum' else obj


def extract(path, with_cc):
  from openpilot.oniq.compat.ioniq9_replay import load_fork_schema, read_log_bytes
  log = load_fork_schema(FORK_SCHEMA)
  out = sys.stdout.buffer
  data, truncated = read_log_bytes(path)
  events = log.Event.read_multiple_bytes(data, traversal_limit_in_words=2**63 - 1, nesting_limit=1000)
  while True:
    try:
      ev = next(events)
    except StopIteration:
      break
    except Exception:  # the cut-off last event of a segment the device stopped writing
      truncated = True
      break
    w = ev.which()
    if w == 'can':
      rec = ('can', ev.logMonoTime, [(m.address, bytes(m.dat), m.src) for m in ev.can])
    elif w == 'carControl' and with_cc:
      rec = ('cc', ev.logMonoTime, {f: _plain(ev.carControl, f) for f in CC_FIELDS})
    elif w == 'pandaStates':
      rec = ('ps', ev.logMonoTime, [(str(p.safetyModel), bool(p.controlsAllowed)) for p in ev.pandaStates])
    else:
      continue
    pickle.dump(rec, out, protocol=pickle.HIGHEST_PROTOCOL)
  if truncated:
    pickle.dump(('truncated', 0, path), out, protocol=pickle.HIGHEST_PROTOCOL)
  out.flush()


def read_segment(path, with_cc):
  proc = subprocess.Popen([sys.executable, '-m', 'openpilot.oniq.ioniq9.long_bench', '--extract', path] + (['--with-cc'] if with_cc else []),
                          stdout=subprocess.PIPE, cwd=REPO)
  out = []
  with proc.stdout:
    while True:
      try:
        out.append(pickle.load(proc.stdout))
      except EOFError:
        break
  assert proc.wait() == 0, path
  return out


# ---- the replay ------------------------------------------------------------------------------------------------------

def replay(prefix, camera_only=False, stall=False, v_engage_min=0., max_segments=0, segs=None, reader=None, safety_param=None):
  """One route. `segs` / `reader(path, with_cc)` replace the log files and `safety_param` the panda's (tests: control
  runs where the forward hook answers differently)."""
  import opendbc
  from opendbc.can.dbc import DBC
  from opendbc.car import structs
  from opendbc.car.can_definitions import CanData
  from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
  from opendbc.safety.tests.libsafety import libsafety_py
  from openpilot.oniq.compat.ioniq9_replay import fingerprint_from, segments

  # the code under test is this checkout's, not another worktree's
  assert os.path.realpath(opendbc.__file__).startswith(os.path.realpath(REPO) + os.sep), opendbc.__file__
  assert os.path.realpath(libsafety_py.__file__).startswith(os.path.realpath(REPO) + os.sep), libsafety_py.__file__

  dbc = DBC('hyundai_canfd_generated')
  scc_msg = dbc.name_to_msg['SCC_CONTROL']
  lib = libsafety_py.libsafety
  read = reader or read_segment
  segs = segs or segments(prefix, max_segments)
  assert segs, prefix
  first = read(segs[0], not camera_only)
  finger, _ = fingerprint_from([r for r in first if r[0] == 'can'])
  CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, finger, [], alpha_long=True, is_release=False, docs=False)
  assert not CP.dashcamOnly and CP.openpilotLongitudinalControl
  param = CP.safetyConfigs[-1].safetyParam if safety_param is None else safety_param
  panda_long = bool(param & HyundaiSafetyFlags.LONG)  # without it (stock long) the panda passes only a cancel, ACCMode 4
  CI = CarInterface(CP)
  split_prev, last_button, model_prev_agree = False, None, True
  initialized = False  # the panda runs from the logged panda's first hyundaiCanfd state: before it the harness relay is
                      # open and the camera's own frames are on bus 0 (a relay malfunction for a panda already in the mode)

  st = {'route': os.path.basename(prefix), 'param': param, 'segments': len(segs), 'truncated': [], 'steps': 0,
        'b1': Counter(), 'b2': Counter(), 'b4': [], 'b5': Counter(), 'b5_fail': [], 'tx': Counter(), 'tx_refused': Counter(),
        'engage_speeds': [], 'cc_vs_1216': Counter(), 'engage_split_examples': [], 'model_vs_logged': Counter(),
        'model_disagree_examples': [], 'controls_logged_vs_ours': Counter(), 'seconds': Counter(),
        'gate': Counter(), 'gate_examples': [], 'accmode_refused_examples': []}
  button_prev = 0  # the driver's CRUISE_BUTTONS as the panda last read it (0x1CF)
  # our accepted 0x1A0, 12.16's (src 128), the camera's (src 2); engaged (ACCMode 1/2) and not (the ESC gets those too)
  ours_v, sent_v, cam_v = Values(), Values(), Values()
  ours_off, sent_off, cam_off = Values(), Values(), Values()
  ours_vs_cam = Counter()  # signal -> frames ours differs from the camera's latest frame
  exposure_model, exposure_logged = Runs(TOLERATED_S), Runs(TOLERATED_S)
  # 12.16's own sent ACCMode 1/2 against the logged camera 0 with the ESC's ACC_REQ 1, and camera 4: the report's
  # 13 runs, 24.2 s, longest 2.76 s, and 0 s (camera-fault long_runs.txt; there a run also ends at a segment boundary)
  exposure_1216, exposure_1216_cam4 = Runs(TOLERATED_S), Runs(TOLERATED_S)
  cam_on_ours_off = Runs(TOLERATED_S)
  sent_mode = acc_req = 0
  model, model_main_on = CameraModel(v_engage_min), CameraModel(v_engage_min, main_on=True)
  exposure_main_on = Runs(TOLERATED_S)
  cam = {'ACCMode': 0, 'MainMode_ACC': 0}
  cam_last: dict = {}  # also: no camera SCC frame seen yet -> the camera's state is unknown and nothing camera-based is counted
  fork_cc = None
  last_tick = None
  ours_mode, ours_counter, ours_accepted_t = 0, None, None
  brake_prev = False
  pending_brake = None    # B5: a brake edge waiting for our next 0x1A0
  stall_left, stall_plan, stall_cur, backlog = 0, list(STALL_FRAMES) if stall else [], None, []
  engaged_since = None
  t0 = prev_ts = None

  for seg_i, path in enumerate(segs):
    records = first if seg_i == 0 else read(path, not camera_only)
    if any(r[0] == 'truncated' for r in records):
      st['truncated'].append(seg_i)
    order = {'ps': 0, 'cc': 1, 'can': 2}
    for kind, t, rec in sorted((r for r in records if r[0] != 'truncated'), key=lambda r: (r[1], order[r[0]])):
      t0 = t0 or t
      if kind == 'ps':
        if not initialized and rec and rec[0][0] == 'hyundaiCanfd':
          assert lib.set_safety_hooks(structs.CarParams.SafetyModel.hyundaiCanfd, param) == 0
          lib.set_alternative_experience(0)  # card sets CP.alternativeExperience = 0
          initialized = True
          st['panda_from_s'] = round((t - t0) / 1e9, 2)
        elif initialized and rec:  # the logged panda (12.16's safety) against ours: where engagement differs
          ours_ca = bool(lib.get_controls_allowed())
          st['controls_logged_vs_ours'][f'logged={rec[0][1]},ours={ours_ca}'] += 1
          split = rec[0][1] and not ours_ca
          if split and not split_prev and len(st['engage_split_examples']) < 60:
            st['engage_split_examples'].append({'seg': seg_i, 't': round((t - t0) / 1e9, 2), 'last_button': last_button,
                                                'brake': brake_prev, 'camera': int(cam['ACCMode']), 'sent_1216': sent_mode})
          split_prev = split
        continue
      if kind == 'cc':
        fork_cc = rec
        continue
      if not initialized:
        CI.update([(t, [CanData(a, d, s) for a, d, s in rec])])
        continue
      ts = (t - t0) / 1e9
      lib.set_timer((t // 1000) & 0xFFFFFFFF)
      if last_tick is None or t - last_tick >= 1_000_000_000:
        lib.safety_tick()
        last_tick = t
      ca_before = bool(lib.get_controls_allowed())
      for a, d, s in rec:
        if s == 2 and a == ADRV_0x160:
          fwd = lib.safety_fwd_hook(2, a)
          idle = d[3:] == FCA_IDLE
          st['b1'][f'camera_0x160_{"idle" if idle else "FCA"}_{"forwarded" if fwd == 0 else "BLOCKED"}'] += 1
        elif s == 2 and a == SCC_CONTROL:
          blocked = lib.safety_fwd_hook(2, a) == -1
          st['b1'][f'camera_0x1a0_{"blocked" if blocked else "FORWARDED"}'] += 1
          if stall_cur is not None:
            stall_cur['camera_0x1a0_seen_during'] += 1
            stall_cur['camera_0x1a0_forwarded_during'] += not blocked
          sigs = decode(scc_msg, d)
          cam.update(sigs)
          cam_last = sigs
          (cam_v if sigs['ACCMode'] in ENGAGED else cam_off).add(sigs)
        elif s == 0 and a == 0x175:  # TCS: the ESC's ACC_REQ, which the camera sees (forwarded as is)
          acc_req = (d[8] >> 4) & 1
        elif s == 128 and a == SCC_CONTROL:
          sigs = decode(scc_msg, d)
          sent_mode = int(sigs['ACCMode'])
          (sent_v if sent_mode in ENGAGED else sent_off).add(sigs)
        if s <= 2:
          ca_frame, main_frame = bool(lib.get_controls_allowed()), bool(lib.get_acc_main_on())
          valid = lib.safety_rx_hook(libsafety_py.make_CANPacket(a, s, d))
          # the camera MAIN gate (panda): which frame ended controls, and SET / RES releases it refused.
          # camera_main_unknown: this frame found the camera's MAIN stale (MDPS frames or clock) or its check invalid
          if ca_frame and not lib.get_controls_allowed():
            cause = ('rx_invalid' if not valid else 'camera_main_off' if (s, a) == (2, SCC_CONTROL) else
                     'camera_main_unknown' if main_frame and not lib.get_acc_main_on() else 'other')
            st['gate'][f'exit_{cause}'] += 1
            if cause != 'other' and len(st['gate_examples']) < 60:
              st['gate_examples'].append({'seg': seg_i, 't': round((t - t0) / 1e9, 2), 'exit': cause, 'addr': hex(a),
                                          'sent_1216': sent_mode, 'camera': int(cam.get('ACCMode', -1))})
          if valid and (s, a) == (0, 0x1CF):  # the panda reads only valid frames: a rejected one leaves its last button
            button = d[2] & 0x7
            if button_prev in (1, 2) and button != button_prev and button != 4:  # SET / RES released
              granted = bool(lib.get_controls_allowed())
              st['gate']['set_release_granted' if granted else
                         'set_release_REFUSED_main_off' if not lib.get_acc_main_on() else 'set_release_refused_other'] += 1
              if not granted and not lib.get_acc_main_on() and len(st['gate_examples']) < 60:
                st['gate_examples'].append({'seg': seg_i, 't': round((t - t0) / 1e9, 2), 'refused': 'set_release',
                                            'sent_1216': sent_mode, 'camera_main': int(cam.get('MainMode_ACC', -1))})
            button_prev = button
      ca_after = bool(lib.get_controls_allowed())

      packet = (t, [CanData(a, d, s) for a, d, s in rec])
      if stall_left > 0:  # card is stalled: the panda keeps running, card reads the backlog when it resumes
        backlog.append(packet)
        stall_left -= 1
        continue
      CS = CI.update(backlog + [packet])
      backlog = []
      brake_edge = CS.brakePressed and not brake_prev
      brake_prev = CS.brakePressed
      set_release = any(not be.pressed and str(be.type) in ('accelCruise', 'decelCruise', 'resumeCruise', 'setCruise')
                        for be in CS.buttonEvents)
      main_press = any(be.pressed and str(be.type) == 'mainCruise' for be in CS.buttonEvents)
      for be in CS.buttonEvents:
        last_button = (str(be.type), bool(be.pressed), round(ts, 2))

      # B3 inputs, and the camera's own engage speeds (stock drive: our port's vEgo when the camera goes to 1/2). The models
      # start from the first logged camera frame, not from defaults
      cam_known = bool(cam_last)
      logged = int(cam['ACCMode'])
      if camera_only and model.prev_logged is not None and model.prev_logged not in ENGAGED and logged in ENGAGED:
        st['engage_speeds'].append(round(CS.vEgo, 2))
      cam_state = cam_state_main_on = None
      if cam_known:
        cam_state = model.step(logged, bool(cam['MainMode_ACC']), main_press, brake_edge, set_release, CS.vEgo)
        cam_state_main_on = model_main_on.step(logged, bool(cam['MainMode_ACC']), main_press, brake_edge, set_release, CS.vEgo)

      if brake_edge and ours_mode in ENGAGED:
        st['b5']['brake_edges_while_active'] += 1
        st['b5']['panda_controls_dropped_this_frame' if ca_before and not ca_after else
                 'panda_was_not_allowed' if not ca_before else 'PANDA_KEPT_CONTROLS'] += 1
        pending_brake = {'t': round(ts, 2), 'seg': seg_i}

      if camera_only and cam_known:  # the stock drive is the only unspoofed camera: score the model against it
        lg = 1 if logged in ENGAGED else logged
        st['model_vs_logged'][f'model={cam_state},logged={lg}'] += 1
        if cam_state != lg and model_prev_agree and len(st['model_disagree_examples']) < 40:
          st['model_disagree_examples'].append({'seg': seg_i, 't': round(ts, 2), 'model': cam_state, 'logged': lg,
                                                'cause': model.cause, 'v_ego': round(CS.vEgo, 2), 'last_button': last_button})
        model_prev_agree = cam_state == lg
      if camera_only or fork_cc is None:
        continue
      CC = structs.CarControl()
      CC.enabled = bool(fork_cc['enabled'])
      CC.latActive = bool(fork_cc['latActive']) and CC.enabled
      CC.longActive = bool(fork_cc['longActive']) and CC.enabled
      CC.actuators.steeringAngleDeg = float(fork_cc['actuators.steeringAngleDeg'] or 0.)
      CC.actuators.accel = float(fork_cc['actuators.accel'] or 0.)
      if fork_cc['actuators.longControlState'] in ('off', 'pid', 'stopping', 'starting'):
        CC.actuators.longControlState = fork_cc['actuators.longControlState']
      CC.cruiseControl.cancel = bool(fork_cc['cruiseControl.cancel'])
      CC.cruiseControl.resume = bool(fork_cc['cruiseControl.resume'])
      CC.cruiseControl.override = bool(fork_cc['cruiseControl.override'])
      CC.hudControl.setSpeed = float(fork_cc['hudControl.setSpeed'] or 0.)
      CC.hudControl.leadDistanceBars = int(fork_cc['hudControl.leadDistanceBars'] or 0)
      _, sends = CI.apply(CC.as_reader(), t)
      st['steps'] += 1
      st['cc_vs_1216'][f'enabled={CC.enabled},longActive={CC.longActive},sent_1216={sent_mode},camera={logged}'] += 1
      for addr, dat, bus in sends:
        dat = bytes(dat)
        ok = bool(lib.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, dat)))
        st['tx'][f'{bus}:{addr:#x}'] += 1
        if not ok:
          st['tx_refused'][f'{bus}:{addr:#x}'] += 1
        if addr == ADRV_0x160:
          st['b1'][f'our_0x160_tx_{"ACCEPTED" if ok else "refused"}'] += 1
        if addr != SCC_CONTROL:
          continue
        sigs = decode(scc_msg, dat)
        st['b2']['frames'] += 1
        st['b2']['accepted' if ok else 'REFUSED'] += 1
        if ours_counter is not None and (sigs['COUNTER'] - ours_counter) % 256 != 1:
          st['b2']['COUNTER_GAP'] += 1
        ours_counter = sigs['COUNTER']
        if int.from_bytes(dat[0:2], 'little') != hkg_can_fd_checksum(addr, None, bytearray(dat)):
          st['b2']['BAD_CHECKSUM'] += 1
        if not (ACCEL_MIN <= sigs['aReqValue'] <= ACCEL_MAX and ACCEL_MIN <= sigs['aReqRaw'] <= ACCEL_MAX):
          st['b2']['ACCEL_OUT_OF_RANGE'] += 1
        # what the ESC gets: a refused frame never reaches it, so "ours" is the last accepted frame's mode
        if not ok:
          why = f'refused_mode={int(sigs["ACCMode"])},controls_allowed={bool(lib.get_controls_allowed())},cc_enabled={CC.enabled}'
          st['b2'][why] += 1
          # the accel check alone would pass, and only the mode's ACCMode rule refuses (no relay fault): in long, an engaged
          # ACCMode without controls; in stock long, any ACCMode but the cancel (4), with controls or not
          acc_mode = int(sigs['ACCMode'])
          mode_refused = (acc_mode != 0 and not lib.get_controls_allowed()) if panda_long else acc_mode != 4
          if (mode_refused and sigs['aReqRaw'] == 0 and sigs['aReqValue'] == 0 and not lib.get_relay_malfunction()):
            st['b2']['REFUSED_ONLY_FOR_ACCMODE'] += 1
            if len(st['accmode_refused_examples']) < 60:
              st['accmode_refused_examples'].append({'seg': seg_i, 't': round(ts, 2), 'mode': int(sigs['ACCMode']),
                                                     'cc_enabled': CC.enabled, 'sent_1216': sent_mode})
        prev_mode, ours_mode = ours_mode, esc_mode(ours_mode, int(sigs['ACCMode']), ok)
        if ok:
          ours_accepted_t = ts
        # an engaged mode must not pass without controls; the ACCMode rule (opendbc 812eaed2) refuses it, so this stays 0
        panda_ca = bool(lib.get_controls_allowed())
        if ok and int(sigs['ACCMode']) in ENGAGED and not panda_ca:
          st['b2']['ACCEPTED_ENGAGED_MODE_WITHOUT_CONTROLS'] += 1
        if ok and ours_mode not in ENGAGED:
          ours_off.add(sigs)
        if ok and ours_mode in ENGAGED:
          ours_v.add(sigs)
          if cam_last:
            for k, v in sigs.items():
              if k not in ('CHECKSUM', 'COUNTER') and cam_last.get(k) != v:
                ours_vs_cam[k] += 1
            ours_vs_cam['_frames'] += 1
        engaged_since = (engaged_since if prev_mode in ENGAGED else ts) if ours_mode in ENGAGED else None

        if pending_brake is not None:  # B5: our first 0x1A0 at or after the brake edge
          good = ok and sigs['ACCMode'] == 0 and sigs['aReqValue'] == 0 and sigs['aReqRaw'] == 0
          st['b5']['next_0x1a0_mode0_areq0_accepted' if good else 'NEXT_0X1A0_NOT_OFF'] += 1
          if not good and len(st['b5_fail']) < 50:
            st['b5_fail'].append({**pending_brake, 'mode': int(sigs['ACCMode']), 'aReqValue': sigs['aReqValue'], 'ok': ok})
          pending_brake = None

        if stall_cur is not None:  # B4: our first 0x1A0 after a stall
          stall_cur.update({'resume_t': round(ts, 3), 'resume_ok': ok, 'resume_mode': int(sigs['ACCMode']), 'resume_aReqValue': sigs['aReqValue'],
                            'resume_aReqRaw': sigs['aReqRaw'], 'jump': round(sigs['aReqValue'] - stall_cur['aReq_before'], 3),
                            'panda_controls': bool(lib.get_controls_allowed())})
          st['b4'].append(stall_cur)
          stall_cur = None
          engaged_since = ts  # the next stall waits for another 5 s engaged, also within one long engagement
        elif (stall_plan and ok and panda_ca and ours_mode in ENGAGED and engaged_since is not None and ts - engaged_since > 5 and
              not CS.brakePressed and not CS.gasPressed):
          n = stall_plan.pop(0)
          stall_left = 2 * n  # 100 Hz steps: our 0x1A0 goes out every second one
          stall_cur = {'t': round(ts, 3), 'seg': seg_i, 'frames': n, 'aReq_before': sigs['aReqValue'],
                       'camera_0x1a0_seen_during': 0, 'camera_0x1a0_forwarded_during': 0}

      ours_active = ours_mode in ENGAGED
      st['seconds']['camera_unknown'] += 0 if cam_known else (0.01 if prev_ts is None else min(ts - prev_ts, 0.1))
      exposure_model.step(ts, cam_known and ours_active and cam_state not in ENGAGED,
                          {'seg': seg_i, 'cause': model.cause, 'v_ego': round(CS.vEgo, 1), 'logged_cam': logged})
      exposure_main_on.step(ts, cam_known and ours_active and cam_state_main_on not in ENGAGED,
                            {'seg': seg_i, 'cause': model_main_on.cause, 'v_ego': round(CS.vEgo, 1), 'logged_cam': logged})
      exposure_logged.step(ts, cam_known and ours_active and logged not in ENGAGED, {'seg': seg_i, 'v_ego': round(CS.vEgo, 1)})
      exposure_1216.step(ts, cam_known and sent_mode in ENGAGED and logged == 0 and acc_req == 1, {'seg': seg_i, 'v_ego': round(CS.vEgo, 1)})
      exposure_1216_cam4.step(ts, cam_known and sent_mode in ENGAGED and logged == 4, {'seg': seg_i, 'v_ego': round(CS.vEgo, 1)})
      dt = 0.01 if prev_ts is None else min(ts - prev_ts, 0.1)
      prev_ts = ts
      st['seconds']['1216_sent_engaged'] += dt * (sent_mode in ENGAGED)
      st['seconds']['ours_accepted_engaged'] += dt * ours_active
      # of that, the ESC's last frame from us is older than 0.1 s (ours refused since): engaged only as last received
      st['seconds']['ours_engaged_stale'] += dt * (ours_active and ours_accepted_t is not None and ts - ours_accepted_t > STALE_S)
      st['seconds']['both'] += dt * (sent_mode in ENGAGED and ours_active)
      st['seconds']['1216_only'] += dt * (sent_mode in ENGAGED and not ours_active)
      st['seconds']['ours_only'] += dt * (ours_active and sent_mode not in ENGAGED)
      cam_on_ours_off.step(ts, cam_known and cam_state in ENGAGED and not ours_active, {'seg': seg_i})
    # the calibration it reproduces (camera-fault long_runs.txt) ends every run at a segment boundary (finding r1 :482)
    exposure_1216.finish()
    exposure_1216_cam4.finish()
    print(st['route'], seg_i, dict(st['tx_refused']), flush=True)

  for r in (exposure_model, exposure_main_on, exposure_logged, exposure_1216, exposure_1216_cam4, cam_on_ours_off):
    r.finish()
  if pending_brake is not None:  # a brake edge whose next 0x1A0 never came: neither pass nor fail, but never dropped
    st['b5']['UNRESOLVED_AT_END_OF_INPUT'] += 1
    st['b5_fail'].append({**pending_brake, 'unresolved': 'end of input'})
  if stall_cur is not None:
    st['b4'].append({**stall_cur, 'unresolved': 'end of input'})
  st.update({'b2_ours': ours_v.to_json(), 'b2_sent_1216': sent_v.to_json(), 'b2_camera': cam_v.to_json(),
             'b2_ours_off': ours_off.to_json(), 'b2_sent_1216_off': sent_off.to_json(), 'b2_camera_off': cam_off.to_json(),
             'b2_ours_vs_camera_frames': dict(ours_vs_cam), 'b3_model': exposure_model.summary(),
             'b3_model_main_on': exposure_main_on.summary(), 'b3_logged': exposure_logged.summary(),
             'b3_1216': exposure_1216.summary(), 'b3_1216_cam4': exposure_1216_cam4.summary(),
             'b3_camera_on_ours_off': cam_on_ours_off.summary()})
  return st


def aggregate(paths):
  """Sum per-route JSONs into the B1-B5 verdict lines."""
  routes = []
  for p in paths:
    with open(p) as f:
      routes.append(json.load(f))
  out = {'routes': [r['route'] for r in routes], 'segments': sum(r['segments'] for r in routes)}
  for key in ('b1', 'b2', 'b5', 'tx', 'tx_refused', 'controls_logged_vs_ours', 'seconds', 'cc_vs_1216', 'gate'):
    c = Counter()
    for r in routes:
      c.update(r.get(key, {}))
    out[key] = {k: round(v, 2) if isinstance(v, float) else v for k, v in c.items()}
  out['seconds_by_route'] = {r['route']: {k: round(v, 1) for k, v in r['seconds'].items()} for r in routes}
  merged = {}
  for name in ('b2_ours', 'b2_sent_1216', 'b2_camera', 'b2_ours_off', 'b2_sent_1216_off', 'b2_camera_off'):
    m: dict = {}
    for r in routes:
      for k, v in r.get(name, {}).items():
        e = m.setdefault(k, {'min': v['min'], 'max': v['max'], 'values': Counter()})
        e['min'], e['max'] = min(e['min'], v['min']), max(e['max'], v['max'])
        e['values'].update(v['values'])
    merged[name] = {k: {**e, 'values': dict(e['values'])} for k, e in m.items()}
    out[name + '_ranges'] = {k: [e['min'], e['max'], len(e['values'])] for k, e in merged[name].items()}
  out['b2_unseen_vs_1216'] = unseen(merged['b2_ours'], merged['b2_sent_1216'])
  out['b2_unseen_vs_camera'] = unseen(merged['b2_ours'], merged['b2_camera'])
  out['b2_off_unseen_vs_1216'] = unseen(merged['b2_ours_off'], merged['b2_sent_1216_off'])
  out['b2_off_unseen_vs_camera'] = unseen(merged['b2_ours_off'], merged['b2_camera_off'])
  for name in ('b3_model', 'b3_model_main_on', 'b3_logged', 'b3_1216', 'b3_1216_cam4', 'b3_camera_on_ours_off'):
    rs = [r[name] for r in routes if name in r]
    hist = Counter()
    for x in rs:
      hist.update(x['hist'])
    over = [dict(o, route=r['route']) for r in routes if name in r for o in r[name][f'over_{TOLERATED_S}s']]
    out[name] = {'runs': sum(x['runs'] for x in rs), 'seconds': round(sum(x['seconds'] for x in rs), 2),
                 'longest_s': max((x['longest_s'] for x in rs), default=0), 'hist': dict(hist),
                 f'over_{TOLERATED_S}s': sorted(over, key=lambda o: -o['seconds'])}
  out['b4'] = [dict(s, route=r['route']) for r in routes for s in r['b4']]
  out['b5_fail'] = [dict(s, route=r['route']) for r in routes for s in r['b5_fail']]
  out['gate_examples'] = [dict(s, route=r['route']) for r in routes for s in r.get('gate_examples', [])]
  out['accmode_refused_examples'] = [dict(s, route=r['route']) for r in routes for s in r.get('accmode_refused_examples', [])]
  speeds = [v for r in routes for v in r['engage_speeds']]
  out['camera_engage_speeds'] = {'n': len(speeds), 'min': min(speeds, default=None)}
  return out


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument('route_prefix', nargs='*')
  ap.add_argument('--out')
  ap.add_argument('--camera-only', action='store_true', help='no controller: the stock drive (camera engage speeds, B1)')
  ap.add_argument('--stall', action='store_true', help='B4: inject card stalls (changes what follows; run apart)')
  ap.add_argument('--v-engage-min', type=float, default=0., help='B3: lowest speed the camera engages at (m/s)')
  ap.add_argument('--max-segments', type=int, default=0)
  ap.add_argument('--aggregate', action='store_true', help='route_prefix are per-route JSONs to sum')
  ap.add_argument('--extract')
  ap.add_argument('--with-cc', action='store_true')
  args = ap.parse_args()
  if args.extract:
    return extract(args.extract, args.with_cc)
  if args.aggregate:
    res = aggregate(args.route_prefix)
  else:
    assert len(args.route_prefix) == 1
    res = replay(args.route_prefix[0], args.camera_only, args.stall, args.v_engage_min, args.max_segments)
  with open(args.out, 'w') as f:
    json.dump(res, f, indent=1, default=lambda o: dict(o) if isinstance(o, Counter) else str(o))


if __name__ == '__main__':
  main()
