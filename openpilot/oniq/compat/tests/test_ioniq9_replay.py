"""The Ioniq 9 replay comparator on a synthetic route: what it counts, pairs and classifies, log truncation, CLI.

The route is packed here (no drive data): stock CAN-FD frames, front-radar tracks and body frames, plus fork-style
carState / liveTracks records built from a reference replay of the same frames, with known differences injected.
"""
import json
import os
import pickle
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import zstandard

from opendbc.can import CANPacker
from opendbc.car import Bus
from opendbc.car.hyundai.interface import CarInterface
try:
  from opendbc.car.hyundai.ioniq9_body import BODY_DBC, Ioniq9BodyDecoder
  from opendbc.car.hyundai.radar_interface import RADAR_CANFD_MSG_COUNT, RADAR_CANFD_START_ADDR
except ImportError as e:
  raise ImportError("opendbc has no Ioniq 9 port: opendbc_repo is not at its pin (git submodule update --init opendbc_repo; guard.py pins)") from e
from opendbc.car.hyundai.values import CAR, DBC
from openpilot.oniq.compat import ioniq9_replay as R
from openpilot.oniq.compat.ioniq9_replay import RadarCompare

E, A, CAM = 0, 1, 2
DT_NS = 10_000_000  # 100 Hz
STEPS = 300
SEGMENT_SPLIT = 150
STARTUP_S = 1.0  # shorter than the real 10 s so the synthetic route is mostly "drive"

GEAR_DIFF_STEPS = {200, 210, 220, 230, 240}  # fork logged another gear: decode differences
ANGLE_LAG_STEPS = {205, 215, 225}  # fork logged the angle of 5 packets earlier: timing
UNPAIRED_STEP = 250  # fork vEgoRaw matches no recent stock packet
RADAR_DIFF_STEP = 264  # a radar step (i % 5 == 4): one fork track dRel off by 1 m


class Route:
  """Synthetic Ioniq 9 harness frames, one CAN packet per 10 ms."""

  def __init__(self):
    self.pt = CANPacker(DBC[CAR.HYUNDAI_IONIQ_9][Bus.pt])
    self.radar = CANPacker(DBC[CAR.HYUNDAI_IONIQ_9][Bus.radar])
    self.body = CANPacker(BODY_DBC)

  def packet(self, i):
    pt = {
      # wheel speed steps by one DBC unit per packet, so each packet has its own vEgoRaw (the pairing key)
      'WHEEL_SPEEDS': {f'WHL_Spd{w}Val': 30.0 + 0.03125 * i for w in ('FL', 'FR', 'RL', 'RR')},
      'ACCELERATOR': {'GEAR': 5, 'ACCELERATOR_PEDAL': 0},
      'TCS': {'DriverBraking': 0, 'ACCEnable': 0, 'ESC_PrkBrkActvSta': 0},
      'DOORS_SEATBELTS': {'DRIVER_DOOR': 0, 'DRIVER_SEATBELT': 1},
      'STEERING_SENSORS': {'STEERING_ANGLE': 1.0, 'STEERING_RATE': 8.0},
      'MDPS': {'MDPS_EstStrAnglVal': 0.1 * i, 'MDPS_StrTqSnsrVal': 0, 'MDPS_OutTqVal': 0},
      'BLINKERS': {'USE_ALT_LAMP': 1, 'LEFT_LAMP_ALT': int(i % 100 < 50), 'RIGHT_LAMP_ALT': 0},
      'CRUISE_BUTTONS_ALT': {'DISTANCE_UNIT': 0},
      'CRUISE_BUTTONS': {'CRUISE_BUTTONS': 0},
      'MANUAL_SPEED_LIMIT_ASSIST': {'MSLA_ENABLED': 0},
    }
    out = [self.pt.make_can_msg(name, E, v) for name, v in pt.items()]
    out += [self.pt.make_can_msg('SCC_CONTROL', CAM, {'ACCMode': 0, 'VSetDis': 0}),
            self.pt.make_can_msg('ADAS_CMD_50_50ms', CAM, {'BCW_LtIndSta': 0, 'BCW_RtIndSta': 0})]
    out += [self.body.make_can_msg('TPMS', E, {'PRESSURE_FL': 38, 'PRESSURE_FR': 38, 'PRESSURE_RL': 37, 'PRESSURE_RR': 37,
                                                'UNIT': 0, 'STATUS_TPMS': 0}),
            self.body.make_can_msg('DOORS_LOCKS', E, {'UNLOCKED_1': 0, 'UNLOCKED_2': 0, 'UNLOCKED_3': 0})]
    if i % 5 == 4:  # radar at 20 Hz; the last slot triggers the RadarData
      for slot in range(RADAR_CANFD_MSG_COUNT):
        track = {'VALID_CNT': 20, 'LONG_DIST': 20.0 + slot + 0.05 * i, 'LAT_DIST': 0.5, 'REL_SPEED': -1.0} if slot < 2 else {'VALID_CNT': 0}
        out.append(self.radar.make_can_msg(f'RADAR_TRACK_{RADAR_CANFD_START_ADDR + slot:x}', A, track))
    return [(addr, bytes(dat), bus) for addr, dat, bus in out]


def fork_view(cs, body):
  """A fork carState record as extract() emits it, holding what the stock replay decoded."""
  rec = {name: R.norm(R.get(cs, name)) for name in R.FIELD_CLASSES['must'] + R.FIELD_CLASSES['config']}
  rec |= {name: R.norm(R.get(cs, name)) for name in R.FIELD_CLASSES['rule']}
  rec['vEgoRaw'] = cs.vEgoRaw
  for name in R.FIELD_CLASSES['fork_only']:
    rec[name] = 0
  for fork_name, attr in R.BODY_FIELDS.items():
    rec[fork_name] = {True: 'yes', False: 'no'}.get(getattr(body, attr), 'unknown')
  for w in ('fl', 'fr', 'rl', 'rr'):
    rec['tpms.' + w] = getattr(body.tires, w)
  rec['brakeLights'] = bool(cs.brakePressed or body.tcs_brake_light or body.stop_lamp or cs.aEgo < -0.5)
  return rec


def build_route():
  """(segments of records in reversed file order, CarParams) with the injected differences."""
  route = Route()
  packets = [route.packet(i) for i in range(STEPS)]
  finger, _ = R.fingerprint_from([('can', (i + 1) * DT_NS, frames) for i, frames in enumerate(packets)])
  CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, finger, [], alpha_long=False, is_release=False, docs=False)
  assert not CP.radarUnavailable
  CI, RI, BD = CarInterface(CP), CarInterface.RadarInterface(CP), Ioniq9BodyDecoder(CP)
  from opendbc.car.can_definitions import CanData

  records, views = [], []
  for i, frames in enumerate(packets):
    t = (i + 1) * DT_NS
    pkt = [(t, [CanData(*f) for f in frames])]
    cs, body = CI.update(pkt), BD.update(pkt)
    rd = RI.update(pkt)
    views.append(fork_view(cs, body))
    rec = dict(views[-1])
    if i in GEAR_DIFF_STEPS:
      rec['gearShifter'] = 'reverse'
    if i in ANGLE_LAG_STEPS:
      rec['steeringAngleDeg'] = views[i - 5]['steeringAngleDeg']
    if i == UNPAIRED_STEP:
      rec['vEgoRaw'] = -1.0
    records += [('can', t, frames), ('cs', t + 1, rec)]
    if rd is not None:
      points = [{'trackId': addr - RI.start_addr + 32, 'dRel': pt.dRel, 'yRel': pt.yRel, 'vRel': pt.vRel,
                 'aRel': 0.0, 'yvRel': 0.0, 'radarSource': 'frontRadar'} for addr, pt in RI.pts.items()]
      if i == RADAR_DIFF_STEP:
        assert points
        points[0]['dRel'] += 1.0
      records.append(('lt', t + 2, points))
  cut = SEGMENT_SPLIT * DT_NS + DT_NS // 2
  return [[r for r in reversed(records) if r[1] < cut], [r for r in reversed(records) if r[1] >= cut]], CP


class TestCompareRoute(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    segments, CP = build_route()
    with mock.patch.object(R, 'STARTUP_S', STARTUP_S):
      cls.report = R.compare_route(segments, CarInterface(CP), CarInterface.RadarInterface(CP), Ioniq9BodyDecoder(CP))
    cls.drive_steps = STEPS - int(STARTUP_S * 1e9 / DT_NS)

  def test_every_drive_carstate_is_paired_and_compared(self):
    pairing = self.report['pairing']
    assert pairing['drive'] == 1  # the unpaired one
    assert pairing['drive_aligned'] == self.drive_steps - 1
    for name in R.FIELD_CLASSES['must']:
      assert self.report['carstate'][name]['frames'] == self.drive_steps - 1, name

  def test_decode_difference_is_not_timing(self):
    gear = self.report['carstate']['gearShifter']
    assert (gear['mismatch'], gear['decode_diff'], gear['of_which_timing']) == (len(GEAR_DIFF_STEPS), len(GEAR_DIFF_STEPS), 0)
    assert gear['first_mismatch']['fork'] == 'reverse'

  def test_late_value_is_timing(self):
    angle = self.report['carstate']['steeringAngleDeg']
    assert (angle['mismatch'], angle['of_which_timing'], angle['decode_diff']) == (len(ANGLE_LAG_STEPS), len(ANGLE_LAG_STEPS), 0)

  def test_other_fields_equal_and_exercised(self):
    for name, row in self.report['carstate'].items():
      if name in ('gearShifter', 'steeringAngleDeg') or name.startswith('config:') or 'report' in name:
        continue
      assert row['mismatch'] == 0, (name, row)
    assert self.report['carstate']['leftBlinker']['fork_values'] == ['False', 'True']
    assert self.report['carstate']['body:tires.fl']['fork_values'] == ['38.0']

  def test_radar_pairing(self):
    frames, fields = self.report['radar']['frames'], self.report['radar']['fields']
    assert frames['fork'] == frames['stock_published'] == STEPS // 5
    # the fork frame with one dRel off by 1 m pairs by (yRel, vRel) alone and shows as one dRel mismatch
    assert (frames['paired_by_both'], frames['paired_by_yRel+vRel_only']) == (STEPS // 5 - 1, 1)
    assert 'unpaired' not in frames and 'paired_by_dRel_only' not in frames
    assert fields['dRel']['mismatch'] == 1 and fields['dRel']['frames'] == 2 * STEPS // 5  # two tracks per frame
    assert fields['yRel']['mismatch'] == fields['vRel']['mismatch'] == fields['front slot set']['mismatch'] == 0


def snap(*d_rel, y_rel=0.5, v_rel=-1.0, slots=None):
  return {slot: {'dRel': d, 'yRel': y_rel, 'vRel': v_rel} for slot, d in zip(slots or range(len(d_rel)), d_rel, strict=True)}


class TestRadarCompare(unittest.TestCase):
  def test_compared_field_does_not_choose_the_pair(self):
    # stock alternates 20 m / 21 m, the fork logs a fixed 20 m at the same cadence: half the frames differ in dRel
    rc = RadarCompare()
    for i in range(10):
      rc.stock(snap(20.0 + i % 2))
      rc.fork(snap(20.0))
    d_rel = rc.stats.table()['dRel']
    assert (d_rel['frames'], d_rel['mismatch'], d_rel['max_abs_diff']) == (10, 5, 1.0)
    assert rc.frames['paired_by_both'] == rc.frames['paired_by_yRel+vRel_only'] == 5

  def test_the_oldest_agreeing_snapshot_wins(self):
    # a newer snapshot agreeing on both keys does not beat an older one agreeing on (yRel, vRel)
    rc = RadarCompare()
    rc.stock(snap(21.0))
    rc.stock(snap(20.0))
    rc.fork(snap(20.0))
    assert rc.stats.table()['dRel']['mismatch'] == 1 and rc.frames['paired_by_yRel+vRel_only'] == 1

  def test_a_key_difference_does_not_shift_later_frames(self):
    # review r2: one track at 20..23 m, yRel off on the first fork frame only. That frame pairs by dRel (its yRel shows
    # as one mismatch) and every later distance meets its own snapshot.
    rc = RadarCompare()
    for i, d in enumerate((20.0, 21.0, 22.0, 23.0)):
      rc.stock(snap(d))
      rc.fork(snap(d, y_rel=0.5 + (i == 0)))
    table = rc.stats.table()
    assert (table['dRel']['frames'], table['dRel']['mismatch'], table['yRel']['mismatch']) == (4, 0, 1)
    assert (rc.frames['paired_by_dRel_only'], rc.frames['paired_by_both']) == (1, 3)

  def test_a_frame_differing_in_both_keys_takes_the_oldest_snapshot(self):
    # unpaired, but its snapshot goes with it: the next frame does not meet that older snapshot
    rc = RadarCompare()
    rc.stock(snap(20.0))
    rc.fork(snap(25.0, y_rel=3.0))
    rc.stock(snap(21.0))
    rc.fork(snap(21.0))
    assert rc.frames['unpaired'] == 1 and rc.frames['paired_by_both'] == 1
    assert rc.stats.table()['dRel']['mismatch'] == 0

  def test_skipped_snapshots_go(self):
    # the fork skipped the first snapshot (it agrees on neither key): pairing the second drops it, so it cannot meet a
    # later frame it happens to agree with on (yRel, vRel)
    rc = RadarCompare()
    rc.stock(snap(20.0))
    rc.stock(snap(21.0, y_rel=1.5))
    rc.fork(snap(21.0, y_rel=1.5))
    rc.stock(snap(22.0))
    rc.fork(snap(22.0))
    assert rc.frames['paired_by_both'] == 2 and rc.stats.table()['dRel']['mismatch'] == 0

  def test_pending_window(self):
    # only the last RADAR_PENDING snapshots wait: an older one that agrees is gone
    rc = RadarCompare()
    rc.stock(snap(20.0))
    for i in range(R.RADAR_PENDING):
      rc.stock(snap(30.0 + i, y_rel=3.0))
    rc.fork(snap(20.0))
    assert rc.frames['unpaired'] == 1 and 'paired_by_both' not in rc.frames

  def test_a_snapshot_pairs_once(self):
    # one stock snapshot, two fork frames that match it: the second has nothing left to pair with
    rc = RadarCompare()
    rc.stock(snap(20.0))
    rc.fork(snap(20.0))
    rc.fork(snap(20.0))
    assert rc.frames['paired_by_both'] == rc.frames['unpaired'] == 1
    assert rc.stats.table()['dRel']['frames'] == 1

  def test_late_fork_pairs_in_order(self):
    # the fork runs two snapshots behind: each frame still pairs with its own snapshot, oldest first
    rc = RadarCompare()
    rc.stock(snap(20.0))
    rc.stock(snap(21.0))
    for d in (20.0, 21.0):
      rc.fork(snap(d))
    assert rc.stats.table()['dRel']['mismatch'] == 0
    assert rc.frames['paired_by_both'] == 2

  def test_other_slot_set_is_compared(self):
    # review r2: stock slots 0 and 1, fork slot 0 only. The missing slot shows in the slot-set row, slot 0 is compared.
    rc = RadarCompare()
    rc.stock(snap(20.0, 30.0))
    rc.fork(snap(20.0))
    table = rc.stats.table()
    assert (table['front slot set']['mismatch'], table['front slot set']['fork_values']) == (1, ['[0]'])
    assert (table['dRel']['frames'], table['dRel']['mismatch']) == (1, 0)
    assert rc.frames['paired_by_both'] == 1

  def test_an_empty_snapshot_agrees_only_with_an_empty_frame(self):
    # 12/13 drive, route 13: stock queued empty snapshots the fork skipped. A full fork frame passes them (no common slot
    # is no agreement), an empty one pairs with one.
    rc = RadarCompare()
    rc.stock({})
    rc.stock({})
    rc.stock(snap(20.0))
    rc.fork(snap(20.0))
    assert rc.frames['paired_by_both'] == 1 and rc.stats.table()['front slot set']['mismatch'] == 0
    rc.stock({})
    rc.fork({})
    assert rc.frames['paired_by_both'] == 2 and rc.stats.table()['front slot set']['frames'] == 2
    rc.stock({})
    rc.fork(snap(20.0))
    assert rc.frames['unpaired'] == 1

  def test_slot_set_is_not_a_key(self):
    # a newer snapshot with the fork's slot set does not beat the older one with an extra slot
    rc = RadarCompare()
    rc.stock(snap(20.0, 30.0))
    rc.stock(snap(21.0, slots=[0]))
    rc.fork(snap(21.0, slots=[0]))
    assert rc.stats.table()['dRel']['mismatch'] == 1 and rc.stats.table()['front slot set']['mismatch'] == 1


def stub_state(angle):
  """The attributes compare_carstate reads, all zero / False except the steering angle."""
  cs = SimpleNamespace(**dict.fromkeys(R.FIELD_CLASSES['must'], 0.0), standstill=False, steeringRateDeg=0.0,
                       steerFaultTemporary=False, leftBlindspot=False, rightBlindspot=False, accFaulted=False,
                       brakeHoldActive=False, cruiseState=SimpleNamespace(enabled=False, available=False, speed=0.0,
                                                                          standstill=False, nonAdaptive=False))
  cs.steeringAngleDeg = angle
  body = SimpleNamespace(**dict.fromkeys(R.BODY_FIELDS.values()), tires=None, tcs_brake_light=False, stop_lamp=False)
  return R.WithBody(cs, body)


class TestCompareCarstate(unittest.TestCase):
  def test_max_diff_is_from_the_matching_candidate(self):
    # two candidates aligned on speed, 0.1 deg (newest) and 0 deg; the fork logged 0 deg: a match, 0 difference
    fcs = dict.fromkeys(R.CS_FIELDS, 0.0) | {'standstill': False, 'steerFaultTemporary': False, 'brakeLights': False,
                                           'leftBlindspot': False, 'rightBlindspot': False}
    fcs |= dict.fromkeys(R.BODY_FIELDS)
    st = R.Stats()
    R.compare_carstate(st, [stub_state(0.1), stub_state(0.0)], [], fcs, 0, Counter())
    angle = st.table()['steeringAngleDeg']
    assert (angle['mismatch'], angle['max_abs_diff']) == (0, 0.0)
    st = R.Stats()
    R.compare_carstate(st, [stub_state(0.3), stub_state(0.2)], [], fcs, 0, Counter())
    angle = st.table()['steeringAngleDeg']
    assert (angle['mismatch'], angle['max_abs_diff']) == (1, 0.3)  # no match: against the newest


class TestSegments(unittest.TestCase):
  def make(self, root, *names):
    for name in names:
      os.makedirs(os.path.join(root, name))
      Path(root, name, 'rlog.zst').write_bytes(b'')

  def test_plain_path_and_numeric_suffix_only(self):
    with tempfile.TemporaryDirectory() as tmp:
      logs = os.path.join(tmp, 'Logs [December]')
      self.make(logs, 'route--0', 'route--1', 'route--3', 'route--backup', 'route--2x', 'route--x--4', 'route2--2')
      found = R.segments(os.path.join(logs, 'route'), 0)
      assert [os.path.basename(os.path.dirname(p)) for p in found] == ['route--0', 'route--1']  # stops at the gap
      assert len(R.segments(os.path.join(logs, 'route'), 1)) == 1

  def test_no_segment_zero(self):
    with tempfile.TemporaryDirectory() as tmp:
      self.make(tmp, 'route--1')
      assert R.segments(os.path.join(tmp, 'route'), 0) == []


class TestReadLogBytes(unittest.TestCase):
  def write(self, data):
    f = tempfile.NamedTemporaryFile(suffix='.zst', delete=False)
    f.write(data)
    f.close()
    self.addCleanup(os.unlink, f.name)
    return f.name

  def test_complete_frames(self):
    zc = zstandard.ZstdCompressor(write_checksum=True)
    assert R.read_log_bytes(self.write(zc.compress(b'a' * 5000) + zc.compress(b'b' * 7))) == (b'a' * 5000 + b'b' * 7, False)

  def test_cut_checksum_is_truncated(self):
    # every event byte decompresses, only the frame epilogue is missing: a stream reader reports nothing
    data = zstandard.ZstdCompressor(write_checksum=True).compress(b'a' * 5000)
    assert R.read_log_bytes(self.write(data[:-1])) == (b'a' * 5000, True)

  def test_bad_checksum_keeps_the_decoded_bytes(self):
    events = os.urandom(1024) * 3072  # 3 MiB in one checksummed frame
    data = bytearray(zstandard.ZstdCompressor(write_checksum=True).compress(events))
    data[-1] ^= 0xff
    assert R.read_log_bytes(self.write(bytes(data))) == (events, True)

  def test_bad_checksum_before_another_frame_keeps_the_decoded_bytes(self):
    # the damaged frame's checksum and the next frame land in the same input chunk
    zc = zstandard.ZstdCompressor(write_checksum=True)
    events = os.urandom(1024) * 3072
    data = bytearray(zc.compress(events))
    data[-1] ^= 0xff
    data += zc.compress(b'next frame')
    assert R.read_log_bytes(self.write(bytes(data))) == (events, True)

  def test_bad_checksum_after_many_calls_keeps_the_frame(self):
    # the failing call is not the frame's first: the decoder state before it must be rebuilt, not started fresh
    zc = zstandard.ZstdCompressor(write_checksum=True)
    events = os.urandom(200_000)
    data = bytearray(zc.compress(events))
    data[-1] ^= 0xff
    data += zc.compress(b'next frame')
    with mock.patch.object(R, 'ZSTD_CHUNK', 1000):
      assert R.read_log_bytes(self.write(bytes(data))) == (events, True)

  def test_bad_checksum_after_a_damaged_block_keeps_the_frame(self):
    zc = zstandard.ZstdCompressor(write_checksum=True)
    events = os.urandom(300_000)
    data = bytearray(zc.compress(events) + zc.compress(b'next frame'))
    data[200_000] ^= 0xff  # inside the first frame's raw blocks: they decode, then its checksum fails
    with mock.patch.object(R, 'ZSTD_CHUNK', 1 << 20):  # the whole stream in one call
      out, truncated = R.read_log_bytes(self.write(bytes(data)))
    assert truncated
    assert len(out) == len(events)
    assert sum(a != b for a, b in zip(out, events, strict=True)) == 1  # the flipped byte, passed through

  def test_many_small_chunks_and_frames(self):
    zc = zstandard.ZstdCompressor(write_checksum=True)
    parts = [os.urandom(200_000), b'c' * 10, os.urandom(70_000)]
    with mock.patch.object(R, 'ZSTD_CHUNK', 1000):
      assert R.read_log_bytes(self.write(b''.join(zc.compress(p) for p in parts))) == (b''.join(parts), False)

  def test_cut_body_is_truncated(self):
    data = zstandard.ZstdCompressor().compress(os.urandom(50000))
    assert R.read_log_bytes(self.write(data[:len(data) // 2]))[1]


class TestFingerprint(unittest.TestCase):
  def test_first_two_seconds_by_time_not_file_order(self):
    # loggerd writes in arrival order per socket: a CAN record from 4 s can come before one from 1 s in the file
    records = [('can', 4_000_000_000, [(0x500, b'\x00' * 16, A)]),
               ('cp', 1_500_000_000, {'carFingerprint': 'X'}),
               ('can', 1_000_000_000, [(0x3a5, b'\x00' * 24, A), (0x1a0, b'\x00' * 32, CAM | 128)]),
               ('can', 2_900_000_000, [(0x1cf, b'\x00' * 8, E)])]
    finger, fork_cp = R.fingerprint_from(records)
    assert finger[A] == {0x3a5: 24}  # 0x500 at 4 s is past the first 2 s of the route
    assert finger[E] == {0x1cf: 8}  # 1.9 s after the first frame
    assert finger[CAM] == {}  # echo of a sent frame
    assert fork_cp == {'carFingerprint': 'X'}

  def test_source_past_the_preallocated_buses(self):
    finger, _ = R.fingerprint_from([('can', 1, [(0x100, b'\x00' * 8, 8), (0x101, b'\x00' * 8, 8 | 128)])])
    assert finger[8] == {0x100: 8}


FORK_SCHEMA = str(Path(R.__file__).resolve().parents[1] / 'schema' / 'fork')

# Runs in a child: the fork schema shares capnp ids with the stock one (opendbc structs) loaded here.
FORK_LOG_WRITER = r"""
import os, pickle, sys
import capnp
root = sys.argv[1]
log = capnp.load(os.path.join(root, 'cereal/log.capnp'), imports=[os.path.join(root, 'car'), os.path.join(root, 'cereal')])
for path, records in pickle.load(sys.stdin.buffer):
  out = []
  for kind, t, rec in records:  # file order as given
    ev = log.Event.new_message(logMonoTime=t, valid=True)
    if kind == 'can':
      for m, (addr, dat, src) in zip(ev.init('can', len(rec)), rec):
        m.address, m.dat, m.src = addr, dat, src
    elif kind == 'cs':
      cs = ev.init('carState')
      for key, value in rec.items():
        *parents, leaf = key.split('.')
        obj = cs
        for part in parents:
          obj = getattr(obj, part)
        setattr(obj, leaf, value)
    elif kind == 'lt':
      for p, d in zip(ev.init('liveTracks').init('points', len(rec)), rec):
        for k, v in d.items():
          setattr(p, k, v)
    elif kind == 'cp':
      ev.init('carParams').carFingerprint = rec['carFingerprint']
    out.append(ev.to_bytes())
  with open(path, 'wb') as f:
    f.write(b''.join(out))
"""


class TestCli(unittest.TestCase):
  def test_replay_of_a_fork_log(self):
    """The whole CLI on synthetic fork rlogs: the extract child decodes carState, liveTracks, carParams and CAN with the
    fork schema, segment 0 (only its checksum cut) is read once, and the report is written."""
    segs, _ = build_route()
    segs[0].append(('cp', 1, {'carFingerprint': 'HYUNDAI_IONIQ_9'}))
    with tempfile.TemporaryDirectory() as tmp:
      logs = os.path.join(tmp, 'Logs [December]')
      raw = []
      for n, name in enumerate(('route--0', 'route--1', 'route--backup')):
        os.makedirs(os.path.join(logs, name))
        raw.append((os.path.join(logs, name, 'rlog'), segs[n] if n < 2 else segs[1]))
      subprocess.run([sys.executable, '-c', FORK_LOG_WRITER, FORK_SCHEMA], input=pickle.dumps(raw), check=True)
      zc = zstandard.ZstdCompressor(write_checksum=True)
      for n, (path, _) in enumerate(raw):
        data = zc.compress(Path(path).read_bytes())
        Path(path + '.zst').write_bytes(data[:-4] if n == 0 else data)  # segment 0: checksum cut, events complete
      out = os.path.join(tmp, 'report.json')
      with mock.patch('sys.argv', ['ioniq9_replay.py', '--fork-schema', FORK_SCHEMA, '--out', out, os.path.join(logs, 'route')]), \
           mock.patch.object(R, 'STARTUP_S', STARTUP_S), mock.patch('builtins.print'):
        R.main()
      with open(out) as f:
        report = json.load(f)

    assert report['route_segments'] == 2
    assert report['truncated_segments'] == ['route--0']
    assert report['fork_carparams']['carFingerprint'] == 'HYUNDAI_IONIQ_9'
    drive_steps = STEPS - int(STARTUP_S * 1e9 / DT_NS)
    assert report['pairing']['drive_aligned'] == drive_steps - 1
    gear = report['carstate']['gearShifter']
    assert (gear['mismatch'], gear['decode_diff']) == (len(GEAR_DIFF_STEPS), len(GEAR_DIFF_STEPS))
    assert report['carstate']['body:tires.fl']['fork_values'] == ['38.0']
    assert report['radar']['frames']['fork'] == STEPS // 5
    assert report['radar']['fields']['dRel']['mismatch'] == 1

  def test_replay_needs_out(self):
    with mock.patch('sys.argv', ['ioniq9_replay.py', '--fork-schema', 'schema', 'route']), \
         mock.patch.object(R, 'segments', side_effect=AssertionError('replay started')), \
         self.assertRaises(SystemExit) as ctx:
      R.main()
    assert ctx.exception.code == 2


if __name__ == '__main__':
  unittest.main()
