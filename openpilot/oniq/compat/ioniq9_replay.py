#!/usr/bin/env python3
"""Replay recorded Ioniq 9 CAN (fork rlogs) through the STOCK opendbc Hyundai port and compare with what the fork logged.

Run with the python of a checkout whose opendbc_repo is at the pin in openpilot/oniq/baseline/pins.tsv (our fork, which
carries the Ioniq 9 receive path):

  <stock>/.venv/bin/python openpilot/oniq/compat/ioniq9_replay.py --fork-schema <dir> --out report.json <route_dir_prefix> [--max-segments N]

`--fork-schema` is the vendored fork schema (openpilot/oniq/schema/fork from feature/s-base, or any directory holding
cereal/{log,custom,deprecated}.capnp, cereal/include/c++.capnp, car/car.capnp, car/include/c++.capnp from b5f3039c).
Nothing is written but the JSON summary: counts, a few distinct values and the first mismatch of each field; no frames,
no positions. Keep the logs and the JSON out of git.

Also compares the fork's body / tire / brake-light fields with opendbc.car.hyundai.ioniq9_body (stock has no CarState
field for them). The first STARTUP_S of a route is reported apart: the fork registered some messages late.

Field classes are fixed here BEFORE looking at any result (see FIELD_CLASSES):
  must        same CAN signal and same rule in fork and stock: must be equal frame for frame
  rule        same signal, a documented rule difference (below): reported under a name that states the rule;
              boolean mismatches are split by direction (mismatch_dirs) so a one-sided explanation can be checked
  config      depends on the car configuration the fork ran with (openpilot long, Carrot cruise logic): reported only
  fork_only   the fork fills it, stock CarState has no such field or stock never fills it: availability only
"""
import argparse
import itertools
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict

import pickle
import subprocess

import capnp
import zstandard

FIELD_CLASSES = {
  'must': ['vEgo', 'aEgo',
           'gasPressed', 'brakePressed', 'doorOpen', 'seatbeltUnlatched', 'gearShifter', 'steeringAngleDeg',
           'steeringTorque', 'steeringTorqueEps', 'leftBlinker', 'rightBlinker', 'parkingBrake'],
  'rule': ['standstill', 'steeringRateDeg', 'steerFaultTemporary', 'leftBlindspot', 'rightBlindspot'],
  'config': ['cruiseState.enabled', 'cruiseState.available', 'cruiseState.speed', 'cruiseState.standstill',
             'cruiseState.nonAdaptive', 'accFaulted', 'brakeHoldActive'],
  'fork_only': ['wheelSpeeds.fl', 'wheelSpeeds.fr', 'wheelSpeeds.rl', 'wheelSpeeds.rr', 'brakeLights',
                'tpms.fl', 'tpms.fr', 'tpms.rl', 'tpms.rr', 'gearStep', 'yawRate', 'vCluRatio', 'speedLimit', 'blinkerLamp'],
}
# Rule differences (only |steeringRateDeg| is compared after a rule: magnitudes):
#  standstill: fork = FL and RR wheel <= threshold, stock = all four wheels: stock's own rule against the fork value
#  steeringRateDeg: 0x125 STEERING_RATE is an unsigned magnitude; the fork signs it from the angle, stock does not
#  steerFaultTemporary: fork ORs MDPS LKA_FAULT (=MDPS_LkaFailSta bit 54) with LFA2_FAULT (bit 149)
#  blindspots: both read 0x1BA on the camera bus; the fork also sets them from corner-radar distances under 7 m, which
#              stock has no source for: reported only


def load_fork_schema(root):
  return capnp.load(os.path.join(root, 'cereal/log.capnp'), imports=[os.path.join(root, 'car'), os.path.join(root, 'cereal')])


def _plain(obj, dotted):
  try:
    for part in dotted.split('.'):
      obj = getattr(obj, part)
  except (AttributeError, capnp.KjException):
    return None
  if isinstance(obj, (bool, int, float, str)):
    return obj
  return str(obj)


BODY_FIELDS = {  # fork bodyState field -> Ioniq9Body attribute
  'bodyState.lowBeam': 'low_beam', 'bodyState.highBeam': 'high_beam', 'bodyState.locked': 'locked',
  'bodyState.frontLeftDoorOpen': 'front_left_door_open', 'bodyState.frontRightDoorOpen': 'front_right_door_open',
  'bodyState.rearLeftDoorOpen': 'rear_left_door_open', 'bodyState.rearRightDoorOpen': 'rear_right_door_open',
  'bodyState.trunkOpen': 'tailgate_open',
}
CS_FIELDS = sorted({f for cls in FIELD_CLASSES.values() for f in cls} | {'leftBlindspot', 'rightBlindspot', 'vEgoRaw'} | set(BODY_FIELDS))
# Pairing: the fork's card can publish carState after the next CAN packet arrived, so a logged carState is matched to
# the stock state of the latest CAN packet before it, or of one of the two packets before that, whichever has the
# exact same vEgoRaw (the alignment key; it is not itself a test). With several candidates (car stopped), a field
# counts as equal when it equals any candidate. Unmatched carStates are counted, not compared.
PAIR_LAGS = (0, 1, 2)
# The fork's card drained 0 to 10 CAN packets per carState (12/13 segment 0: 0 x2047, 1 x2641, 2 x893, 3+ x412), so
# some carStates cannot be paired from the log alone. A mismatch whose fork value equals the stock value of any of
# the last TIMING_WINDOW packets is counted as `timing`; only the rest are decode differences.
TIMING_WINDOW = 10
STARTUP_S = 10.0  # the fork registers some messages (ACCELERATOR: gear, gas) only after it first sees them


def extract(schema_root, path):
  """Child process: the stock capnp schemas (opendbc structs) and the fork ones share ids, so they never meet in one
  process. Emits plain python records on stdout (pickle stream)."""
  log = load_fork_schema(schema_root)
  out = sys.stdout.buffer
  data, truncated = read_log_bytes(path)
  events = log.Event.read_multiple_bytes(data, traversal_limit_in_words=2**63 - 1, nesting_limit=1000)
  while True:
    try:
      ev = next(events)
    except StopIteration:
      break
    except Exception:  # the cut-off last event of a log whose writer stopped mid-segment
      truncated = True
      break
    w = ev.which()
    if w == 'can':
      rec = ('can', ev.logMonoTime, [(m.address, bytes(m.dat), m.src) for m in ev.can])
    elif w == 'carState':
      rec = ('cs', ev.logMonoTime, {f: _plain(ev.carState, f) for f in CS_FIELDS})
    elif w == 'liveTracks':
      rec = ('lt', ev.logMonoTime, [{k: _plain(p, k) for k in ('trackId', 'dRel', 'yRel', 'vRel', 'aRel', 'yvRel', 'radarSource')}
                                    for p in ev.liveTracks.points])
    elif w == 'carParams':
      cp = ev.carParams
      rec = ('cp', ev.logMonoTime, {k: _plain(cp, k) for k in ('carFingerprint', 'flags', 'steerControlType', 'openpilotLongitudinalControl',
                                                              'pcmCruise', 'radarUnavailable', 'mass', 'wheelbase', 'steerRatio',
                                                              'fingerprintSource', 'dashcamOnly')} |
             {'safetyConfigs': [(str(s.safetyModel), s.safetyParam) for s in cp.safetyConfigs], 'carFw': len(cp.carFw)})
    else:
      continue
    pickle.dump(rec, out, protocol=pickle.HIGHEST_PROTOCOL)
  if truncated:
    pickle.dump(('truncated', 0, path), out, protocol=pickle.HIGHEST_PROTOCOL)
  out.flush()


ZSTD_CHUNK = 1 << 16  # compressed bytes fed per call


def _feed(frame, data, pos, step, out):
  """Feed data[pos:] to one zstd frame decoder in step-sized calls until the frame ends.

  Returns (position reached, start of the call that raised or None). A call that raises loses its own output.
  """
  while pos < len(data) and not frame.eof:
    end = min(pos + step, len(data))
    try:
      out.append(frame.decompress(data[pos:end]))
    except zstandard.ZstdError:
      return pos, pos
    pos = end
  return pos, None


def read_log_bytes(path):
  """(bytes, truncated): the whole log, or every byte that decompresses when the device stopped writing mid-segment.

  A zstd stream is complete only when every frame reached its end (frame epilogue, checksum included): a reader that
  just hits end of input on a cut frame returns what it has without an error, so the frame end is checked, not errors.
  A decompress call that raises loses its own output, so when one does the frame is decoded again up to that call and
  the failing input goes in a byte at a time: a bad checksum or a damaged block costs no byte decoded before it.
  """
  with open(path, 'rb') as f:
    rest = f.read()
  if not path.endswith('.zst'):
    return rest, False
  chunks = []
  while rest:
    frame = zstandard.ZstdDecompressor().decompressobj()
    pos, failed = _feed(frame, rest, 0, ZSTD_CHUNK, chunks)
    if failed is not None:
      frame = zstandard.ZstdDecompressor().decompressobj()
      _feed(frame, rest[:failed], 0, ZSTD_CHUNK, [])
      _feed(frame, rest, failed, 1, chunks)
      return b''.join(chunks), True
    if not frame.eof:
      return b''.join(chunks), True
    rest = frame.unused_data + rest[pos:]
  return b''.join(chunks), False


TRUNCATED = []


def read_events(schema_root, path):
  proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), '--extract', path, '--fork-schema', schema_root],
                          stdout=subprocess.PIPE)
  with proc.stdout:
    while True:
      try:
        rec = pickle.load(proc.stdout)
      except EOFError:
        break
      if rec[0] == 'truncated':
        TRUNCATED.append(os.path.basename(os.path.dirname(rec[2])))
      else:
        yield rec
  assert proc.wait() == 0, f'extract failed: {path}'


def segments(prefix, max_segments):
  """<prefix>--<n>/rlog.zst for n = 0, 1, ... while contiguous: replay must start at segment 0 and not skip one, so
  filters and latches match the fork's. The prefix is a plain path (no glob: a directory may be named "Logs [Dec]"), and
  only directories named exactly <route>--<digits> count (route--backup or a longer route name are not segments)."""
  parent, route = os.path.split(prefix)
  name = re.compile(re.escape(route) + r'--([0-9]+)')
  found = {}
  for entry in os.listdir(parent or '.'):
    m = name.fullmatch(entry)
    path = os.path.join(parent, entry, 'rlog.zst')
    if m and os.path.isfile(path):
      found[int(m.group(1))] = path
  out = []
  while len(out) in found:
    out.append(found[len(out)])
  return out[:max_segments] if max_segments else out


def get(obj, dotted):
  for part in dotted.split('.'):
    obj = getattr(obj, part)
  return obj


def norm(v):
  if hasattr(v, 'raw'):  # stock enum
    return str(v).split('.')[-1]
  if not isinstance(v, (bool, int, float, str)):
    return str(v).split('.')[-1]
  return v


class WithBody:
  """A stock CarState plus the Ioniq 9 body decoder output of the same CAN packet."""
  def __init__(self, cs, body):
    self.cs, self.body = cs, body

  def __getattr__(self, name):
    return getattr(self.cs, name)


def equal(a, b):
  if a is None or b is None:
    return a is b
  if isinstance(a, float) or isinstance(b, float):
    a, b = float(a), float(b)
    if math.isnan(a) and math.isnan(b):
      return True
    return abs(a - b) <= 1e-4 * max(1.0, abs(b)) + 1e-6
  return a == b


class Stats:
  def __init__(self):
    self.n = Counter()
    self.bad = Counter()
    self.example = {}
    self.max_abs = defaultdict(float)
    self.timing = Counter()
    self.nonnull = Counter()  # frames where the fork value is set: an all-None match proves nothing
    self.distinct = defaultdict(set)  # a few fork values, so a constant match is visible
    self.dirs = defaultdict(Counter)  # boolean mismatches by direction, to test a one-sided rule explanation

  def add(self, name, ok, a=None, b=None, frame=None):
    self.n[name] += 1
    if b is not None:
      self.nonnull[name] += 1
      if len(self.distinct[name]) < 6:
        self.distinct[name].add(str(b if not isinstance(b, float) else round(b, 2)))
    if not ok:
      self.bad[name] += 1
      self.example.setdefault(name, {'frame': frame, 'stock': a, 'fork': b})
      if isinstance(a, bool) and isinstance(b, bool):
        self.dirs[name][f'stock {a} / fork {b}'] += 1
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
      try:
        self.max_abs[name] = max(self.max_abs[name], abs(float(a) - float(b)))
      except (TypeError, ValueError):
        pass

  def table(self):
    return {k: {'frames': self.n[k], 'mismatch': self.bad[k], 'of_which_timing': self.timing[k],
                'decode_diff': self.bad[k] - self.timing[k], 'max_abs_diff': round(self.max_abs.get(k, 0.0), 6),
                'fork_set': self.nonnull[k], 'fork_values': sorted(map(str, self.distinct[k])),
                **({'mismatch_dirs': dict(self.dirs[k])} if self.dirs[k] else {}),
                **({'first_mismatch': self.example[k]} if k in self.example else {})} for k in sorted(self.n)}


def tri(v):
  """Fork bodyState enum name -> bool, None when unknown."""
  return {'yes': True, 'no': False}.get(v)


def compare_carstate(st, cands, history, fcs, frame, fork_only):
  """One logged fork carState against its stock candidates (see PAIR_LAGS) and the recent stock history."""
  def cmp(name, fn, fork_value):
    vals = [fn(c) for c in cands]
    # the candidate that matched is the stock value of this comparison (also for max_abs_diff); with none, the newest
    match = next((i for i, v in enumerate(vals) if equal(v, fork_value)), None)
    st.add(name, match is not None, vals[0 if match is None else match], fork_value, frame)
    if match is None and any(equal(fn(c), fork_value) for c in history):
      st.timing[name] += 1

  for name in FIELD_CLASSES['must']:
    cmp(name, lambda c, n=name: norm(get(c, n)), fcs[name])
  cmp('standstill(stock rule)', lambda c: bool(c.standstill), fcs['standstill'])
  cmp('|steeringRateDeg|', lambda c: abs(c.steeringRateDeg), abs(fcs['steeringRateDeg']))
  cmp('steerFaultTemporary(stock: LKA fail only)', lambda c: bool(c.steerFaultTemporary), fcs['steerFaultTemporary'])
  for name in ('leftBlindspot', 'rightBlindspot'):
    cmp(name + ' (report only)', lambda c, n=name: get(c, n), fcs[name])
  for name in FIELD_CLASSES['config']:
    cmp('config:' + name, lambda c, n=name: norm(get(c, n)), fcs[name])

  # fork-only fields against the body decoder (the fork's rule recomputed where it mixed sources)
  for fork_name, attr in BODY_FIELDS.items():
    if fcs.get(fork_name) is not None:
      cmp('body:' + attr, lambda c, a=attr: getattr(c.body, a), tri(fcs[fork_name]))
  for w in ('fl', 'fr', 'rl', 'rr'):
    cmp('body:tires.' + w, lambda c, w=w: None if c.body.tires is None else round(getattr(c.body.tires, w), 4),
        None if not fcs['tpms.' + w] else round(fcs['tpms.' + w], 4))
  cmp('body:brakeLights(fork rule)',
      lambda c: bool(c.brakePressed or c.body.tcs_brake_light or c.body.stop_lamp or c.aEgo < -0.5), fcs['brakeLights'])
  cmp('body:brakeLights(stop_lamp only, report)', lambda c: bool(c.body.stop_lamp), fcs['brakeLights'])
  for name in FIELD_CLASSES['fork_only']:
    if fcs.get(name) not in (None, 0, False, 0.0):
      fork_only[name] += 1
  fork_only['frames'] += 1


def fingerprint_from(records):
  """(fingerprint, fork CarParams record) of the first segment: like card, every non-echo frame of the first 2 s,
  address -> length per bus."""
  from opendbc.car import gen_empty_fingerprint

  finger = gen_empty_fingerprint()
  fork_cp = None
  t0 = None
  for kind, t, rec in sorted(records, key=lambda r: r[1]):
    if kind == 'cp' and fork_cp is None:
      fork_cp = rec
    if kind == 'can':
      t0 = t0 or t
      if t - t0 > 2e9:
        continue
      for addr, dat, src in rec:
        if src < 128:
          finger.setdefault(src, {})[addr] = len(dat)  # like card: a source past the preallocated buses gets its own entry
  return finger, fork_cp


RADAR_PENDING = 4  # stock RadarData snapshots a fork liveTracks frame may still pair with


class RadarCompare:
  """Pairs each fork liveTracks frame with ONE stock RadarData snapshot, in order and one to one, and compares the
  slot set and every field of the slots both have.

  The pair is the oldest pending snapshot that agrees with the fork frame on one KEY: dRel of every common slot, or
  (yRel, vRel) of every common slot. Frames with no slot in common agree only when both are empty (12/13 drive, route 13: stock
  queued empty snapshots the fork skipped, and a full fork frame must not pair with them). A field can only differ
  under a pair the other key chose, so no field picks the snapshot it is scored against (as vEgoRaw aligns carState),
  and one decode difference in a key field neither skips the frame nor leaves its snapshot behind to shift later
  frames. The slot set is compared, never a key.

  Consumption: the paired snapshot and the ones before it go (the fork skipped those). A fork frame no snapshot agrees
  with on either key is counted unpaired and takes the oldest pending snapshot with it: the fork publishes after stock
  on the same trigger (0x3C4), so its own snapshot is pending and no later fork frame can belong to an older one.

  Known limit (review r3): with yRel / vRel constant, an older snapshot whose fork frame was skipped and that has an
  extra slot can win on (yRel, vRel) and show false slot-set / dRel mismatches; 0 on the 12/13 drive, routes 11 and 13."""
  KEYS = {'dRel': ('dRel',), 'yRel+vRel': ('yRel', 'vRel')}
  FIELDS = ('dRel', 'yRel', 'vRel')

  def __init__(self):
    self.stats = Stats()
    self.frames = Counter()
    self.pending = []

  def stock(self, snap):
    self.pending = (self.pending + [snap])[-RADAR_PENDING:]

  def _agrees(self, snap, fork_front):
    common = set(snap) & set(fork_front)
    if not common and (snap or fork_front):
      return []
    return [label for label, key in self.KEYS.items()
            if all(equal(snap[s][f], fork_front[s][f]) for s in common for f in key)]

  def fork(self, fork_front, frame=None):
    self.frames['fork'] += 1
    agreeing = ((i, snap, keys) for i, snap in enumerate(self.pending) if (keys := self._agrees(snap, fork_front)))
    i, snap, keys = next(agreeing, (None, None, None))
    if snap is None:
      self.frames['unpaired'] += 1
      self.pending = self.pending[1:]
      return
    self.pending = self.pending[i + 1:]
    self.frames['paired_by_' + ('both' if len(keys) == 2 else keys[0] + '_only')] += 1
    self.stats.add('front slot set', set(snap) == set(fork_front), sorted(snap), sorted(fork_front), frame)
    for slot in sorted(set(snap) & set(fork_front)):
      for f in self.FIELDS:
        sv, fv = snap[slot][f], fork_front[slot][f]
        self.stats.add(f, equal(sv, fv), sv, fv, frame)


def compare_route(segment_records, CI, RI, BD):
  """Replay the CAN records of each segment (in order) through stock CI / RI / the body decoder and compare with the
  fork's carState / liveTracks records of the same segment. Records are (kind, logMonoTime, payload) as extract() emits
  them; each segment's records may come in file order. Returns the comparison part of the report."""
  from opendbc.car.can_definitions import CanData

  cs_stats, startup_stats, can_valid = Stats(), Stats(), Counter()
  fork_only = Counter()
  radar = RadarCompare()
  invalid_msgs = Counter()
  history = []  # stock CarState of the last CAN packets, newest last
  frame = 0
  t_start = None
  unaligned = Counter()
  order = {'can': 0, 'cp': 1, 'cs': 2, 'lt': 3}
  for records in segment_records:
    # loggerd writes each socket in arrival order, so the file is not time ordered (12/13 segment 0: 1289 carStates
    # before an earlier CAN packet). Replay in logMonoTime order: a carState only sees CAN packets logged before it.
    records = sorted(records, key=lambda r: (r[1], order[r[0]]))
    for kind, t, rec in records:
      if kind == 'can':
        t_start = t_start or t
        pkt = [(t, [CanData(addr, dat, src) for addr, dat, src in rec])]
        cs = WithBody(CI.update(pkt), BD.update(pkt))
        history = (history + [cs])[-TIMING_WINDOW:]
        rd = RI.update(pkt)
        if rd is not None:
          radar.frames['stock_canError'] += int(rd.errors.canError)
          radar.frames['stock_published'] += 1
          radar.stock({addr - RI.start_addr: {f: getattr(pt, f) for f in ('dRel', 'yRel', 'vRel')} for addr, pt in RI.pts.items()})
        frame += 1
        can_valid['valid' if cs.canValid else 'invalid'] += 1
        if not cs.canValid and frame > 300:
          for bus, cp in CI.can_parsers.items():
            if cp is not None and not cp.can_valid:
              for addr, st in cp.message_states.items():
                if not st.valid(t, cp.bus_timeout):
                  invalid_msgs[f'{bus}:{addr:#x}'] += 1
      elif kind == 'cs' and history:
        fcs = rec
        cands = [history[-1 - lag] for lag in PAIR_LAGS if lag < len(history) and equal(history[-1 - lag].vEgoRaw, fcs['vEgoRaw'])]
        window = 'startup' if (t - t_start) / 1e9 < STARTUP_S else 'drive'
        if not cands:
          unaligned[window] += 1
          continue
        unaligned[window + '_aligned'] += 1
        st = cs_stats if window == 'drive' else startup_stats

        compare_carstate(st, cands, history, fcs, frame, fork_only)
      elif kind == 'lt':
        # the fork publishes on the same trigger message (0x3C4) as stock, but late: see RadarCompare
        radar.fork({p['trackId'] - 32: p for p in rec if p['radarSource'] == 'frontRadar'}, frame)

  report = {}
  report['pairing'] = dict(unaligned)
  report['carstate'] = cs_stats.table()
  report['carstate_startup'] = startup_stats.table()
  report['canValid'] = dict(can_valid)
  report['canValid_invalid_parsers'] = dict(invalid_msgs.most_common(20))
  report['fork_only_nonzero_frames'] = dict(fork_only)
  report['radar'] = {'frames': dict(radar.frames), 'fields': radar.stats.table()}
  return report


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument('route_prefix', nargs='?', help='path prefix of the route segments: <logs>/<route> for <logs>/<route>--<n>/rlog.zst')
  ap.add_argument('--fork-schema', required=True)
  ap.add_argument('--max-segments', type=int, default=0)
  ap.add_argument('--out')
  ap.add_argument('--extract', help=argparse.SUPPRESS)
  args = ap.parse_args()
  if args.extract:
    return extract(args.fork_schema, args.extract)
  if not args.route_prefix or not args.out:
    ap.error('a replay needs route_prefix and --out')

  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR, HyundaiFlags
  from opendbc.car.hyundai.ioniq9_body import Ioniq9BodyDecoder

  segs = segments(args.route_prefix, args.max_segments)
  assert segs, 'no segment 0'

  TRUNCATED.clear()
  first = list(read_events(args.fork_schema, segs[0]))  # read once: fingerprint and comparison
  finger, fork_cp = fingerprint_from(first)
  CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, finger, [], alpha_long=False, is_release=False, docs=False)
  CI = CarInterface(CP)
  RI = CarInterface.RadarInterface(CP)
  BD = Ioniq9BodyDecoder(CP)

  report = {
    'route_segments': len(segs),
    'truncated_segments': TRUNCATED,
    'stock_carparams': {
      'carFingerprint': CP.carFingerprint, 'flags': [f.name for f in HyundaiFlags if CP.flags & f],
      'steerControlType': str(CP.steerControlType), 'dashcamOnly': CP.dashcamOnly,
      'alphaLongitudinalAvailable': CP.alphaLongitudinalAvailable, 'openpilotLongitudinalControl': CP.openpilotLongitudinalControl,
      'pcmCruise': CP.pcmCruise, 'radarUnavailable': CP.radarUnavailable, 'wheelbase': CP.wheelbase,
      'steerRatio': CP.steerRatio, 'safetyConfigs': [(str(s.safetyModel), s.safetyParam) for s in CP.safetyConfigs],
    },
    'fork_carparams': fork_cp,
    'fingerprint_buses': {b: len(v) for b, v in finger.items() if v},
  }

  report |= compare_route(itertools.chain([first], (read_events(args.fork_schema, path) for path in segs[1:])), CI, RI, BD)
  with open(args.out, 'w') as f:
    json.dump(report, f, indent=1, default=str)
  print(json.dumps({k: report[k] for k in ('stock_carparams', 'canValid')}, indent=1, default=str))


if __name__ == '__main__':
  main()
