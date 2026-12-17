"""The alpha-long bench: its helpers (DBC decode, the camera SCC model, run accounting, envelope comparison), and the
replay itself on synthetic Ioniq 9 routes (the car port's own test bench frames, a logged-panda state, a carControl
stream): forward hook, stall, calibration across a cut segment, camera-model start, end of input."""
import json
import os
import tempfile
import unittest
from collections import Counter

from opendbc.can.dbc import DBC
from opendbc.can.packer import CANPacker
from opendbc.car.hyundai.tests.test_hyundai_ioniq9 import CAM, DT, Bench
from openpilot.oniq.ioniq9.long_bench import CameraModel, Runs, Values, aggregate, decode, esc_mode, replay, unseen


def step(m, logged=1, logged_main=True, main_press=False, brake_edge=False, set_release=False, v=10.):
  return m.step(logged, logged_main, main_press, brake_edge, set_release, v)


class TestDecode(unittest.TestCase):
  def test_scc_control_round_trip(self):
    values = {'ACCMode': 2, 'MainMode_ACC': 1, 'aReqValue': -1.25, 'aReqRaw': 0.5, 'JerkLowerLimit': 5.0, 'JerkUpperLimit': 3.0,
              'SET_ME_3': 3, 'OBJ_STATUS': 2, 'DISTANCE_SETTING': 4, 'StopReq': 1}
    _, dat, _ = CANPacker('hyundai_canfd_generated').make_can_msg('SCC_CONTROL', 0, values)
    sigs = decode(DBC('hyundai_canfd_generated').name_to_msg['SCC_CONTROL'], dat)
    for k, v in values.items():
      self.assertAlmostEqual(sigs[k], v, places=6, msg=k)


class TestCameraModel(unittest.TestCase):
  def test_brake_takes_the_camera_to_4_until_a_set_release(self):
    m = CameraModel(v_engage_min=1.5)
    self.assertEqual(step(m), 1)
    self.assertEqual(step(m, brake_edge=True), 4)
    self.assertEqual(m.cause, 'brake')
    self.assertEqual(step(m, logged=1), 4)                # 12.16 kept the logged camera engaged (brake hidden): ignored
    self.assertEqual(step(m, set_release=True, v=1.0), 4)  # below the lowest engage speed of the stock drive
    self.assertEqual(step(m, set_release=True, v=1.5), 1)
    self.assertEqual(m.cause, 'set')

  def test_main_follows_the_drivers_presses_only(self):
    m = CameraModel(v_engage_min=0.)
    self.assertEqual(step(m, logged=0, logged_main=False), 0)    # booted with MAIN off
    self.assertEqual(step(m, logged=1, logged_main=True), 0)     # 12.16 pressed MAIN / SET for it: not the driver
    self.assertEqual(step(m, set_release=True), 0)               # SET with MAIN off engages nothing
    self.assertEqual(step(m, main_press=True), 0)                # the driver's MAIN: on, not engaged yet
    self.assertEqual(step(m, set_release=True), 1)
    self.assertEqual(step(m, main_press=True), 0)                # MAIN off again
    self.assertEqual(m.cause, 'main_off')

  def test_main_press_in_the_first_sample_is_not_applied_twice(self):
    # review r2 :406: the first logged sample already shows the press's MAIN on
    m = CameraModel(v_engage_min=0.)
    self.assertEqual(step(m, logged=0, logged_main=True, main_press=True), 0)
    self.assertTrue(m.main)
    self.assertEqual(step(m, logged=0, set_release=True), 1)

  def test_main_press_with_the_first_sample_before_it_is_applied(self):
    # review r3 :108: the first sample still shows MAIN off (the state before the press): the press turns it on
    m = CameraModel(v_engage_min=0.)
    self.assertEqual(step(m, logged=0, logged_main=False, main_press=True), 0)
    self.assertTrue(m.main)
    self.assertEqual(step(m, logged=0, logged_main=True, set_release=True), 1)

  def test_main_on_variant(self):
    m = CameraModel(v_engage_min=0., main_on=True)
    self.assertEqual(step(m, logged=0, logged_main=False), 0)
    self.assertEqual(step(m, main_press=True, set_release=True), 1)  # MAIN presses are ignored, MAIN stays on

  def test_own_exit_only_with_main_still_on(self):
    m = CameraModel(v_engage_min=0.)
    step(m, logged=1)
    self.assertEqual(step(m, logged=4), 4)
    self.assertEqual(m.cause, 'camera_own_exit')
    m = CameraModel(v_engage_min=0.)
    step(m, logged=1)
    self.assertEqual(step(m, logged=0, logged_main=False), 1)  # a logged MAIN-off exit is 12.16's synthetic MAIN press

  def test_override_counts_as_engaged(self):
    m = CameraModel(v_engage_min=0.)
    self.assertEqual(step(m, logged=2), 1)
    self.assertEqual(step(m, logged=1), 1)


class TestRuns(unittest.TestCase):
  def test_lengths_and_long_runs(self):
    r = Runs(limit=2.76)
    for i in range(1000):
      t = i * 0.01
      r.step(t, 1.0 <= t < 1.4 or 3.0 <= t < 6.0 or t >= 9.5, {'cause': 'brake'})
    r.finish()
    s = r.summary()
    self.assertEqual(s['runs'], 3)
    self.assertAlmostEqual(s['longest_s'], 3.0, places=2)
    self.assertEqual(s['hist'], {'<=0.5s': 2, '>2.76s': 1})
    self.assertEqual([(o['t'], o['seconds'], o['cause']) for o in s['over_2.76s']], [(3.0, 3.0, 'brake')])


class TestUnseenEnvelope(unittest.TestCase):
  """Review r1 :172 / :188: an overflowed reference is compared by range, and our extrema always count."""

  def test_integer_keys_match_exactly(self):
    # review r2 :202: a value stored as '1' is the same value as 1.0
    a, b = Values(), Values()
    a.add({'ACCMode': 1})
    b.add({'ACCMode': 1})
    self.assertEqual(unseen(a.to_json(), b.to_json()), {})
    b2 = Values()
    b2.add({'ACCMode': 2})
    self.assertIn('ACCMode', unseen(a.to_json(), b2.to_json()))

  def test_overflow_marker_survives(self):
    ref, ours = Values(), Values()
    for i in range(257):  # -2.56 .. 0.00 once each: 0.00 is the 257th, kept only as _other
      ref.add({'aReqValue': round(-2.56 + i / 100, 2)})
    ours.add({'aReqValue': 0.0})
    self.assertIn('_other', ref.to_json()['aReqValue']['values'])
    self.assertEqual(unseen(ours.to_json(), ref.to_json()), {})

  def test_our_extrema_count_when_both_overflow(self):
    ref, ours = Values(), Values()
    for i in range(300):  # ref -3.00 .. -0.01
      ref.add({'aReqValue': round(-3.0 + i / 100, 2)})
    for i in range(301):  # ours -3.00 .. 0.00: 0.00 is past our cap, only our max holds it
      ours.add({'aReqValue': round(-3.0 + i / 100, 2)})
    out = unseen(ours.to_json(), ref.to_json())
    self.assertEqual(list(out['aReqValue']['ours_unseen']), ['0.0'])

  def test_ours_overflow_against_an_exact_reference_is_flagged(self):
    ref, ours = Values(), Values()
    ref.add({'x': 1.0})
    for i in range(600):
      ours.add({'x': 1.0 if i % 2 else 1.0 + i})
    self.assertTrue(unseen(ours.to_json(), ref.to_json())['x']['ours_overflow'])


class TestEscMode(unittest.TestCase):
  def test_refused_frame_keeps_the_last_accepted_mode(self):
    # review r1 :443: accepted mode 1, then a refused mode 0: the ESC still has mode 1
    self.assertEqual(esc_mode(1, 0, accepted=False), 1)
    self.assertEqual(esc_mode(1, 0, accepted=True), 0)
    self.assertEqual(esc_mode(0, 1, accepted=False), 0)


class TestRunsGap(unittest.TestCase):
  def test_a_gap_ends_the_run_at_its_last_sample(self):
    r = Runs(limit=2.76)
    r.step(59.00, True)
    r.step(59.01, True)
    r.step(63.00, True)  # 4 s without samples: the run before it ends at 59.01, a new one starts
    r.step(63.01, False)
    r.finish()
    self.assertEqual(r.summary()['runs'], 2)
    self.assertLess(r.summary()['longest_s'], 0.1)


S = 1_000_000_000


class Route:
  """A synthetic Ioniq 9 route: Bench frames every 10 ms, the logged panda's state, the logged carControl, and the
  12.16 frames (src 128) the calibration reads."""

  def __init__(self):
    self.bench = Bench(alpha_long=True)
    self.bench.values['TCS']['ACC_REQ'] = 0
    self.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1, 'ACCMode': 1})
    self.pk = self.bench.pt
    self.t = S
    self.segs: list[list] = [[]]
    self.cc = {'enabled': False, 'latActive': False, 'longActive': False, 'actuators.steeringAngleDeg': 0.,
               'actuators.accel': 0., 'actuators.longControlState': 'off', 'cruiseControl.cancel': False,
               'cruiseControl.resume': False, 'cruiseControl.override': False, 'hudControl.setSpeed': 20.,
               'hudControl.leadDistanceBars': 2}
    self.camera_scc = True
    self.corrupt: set = set()  # (address, src) whose frames go out with a broken checksum
    self.freeze: set = set()   # (address, src) of 8-byte frames that repeat their last counter (a broken counter)
    self.counters: dict = {}
    self.sent_1216 = None  # ACCMode of 12.16's own 0x1A0 (src 128), or none sent

  def panda_on(self):
    self.segs[-1].append(('ps', self.t + 1, [('hyundaiCanfd', False)]))  # the panda runs from the next CAN batch

  def step(self, n=1, extra=()):
    for _ in range(n):
      self.t += DT
      frames = [(f.address, bytes(f.dat), f.src) for f in self.bench.frames()
                if self.camera_scc or not (f.address == 0x1A0 and f.src == CAM)]
      frames = [(a, bytes([d[0] ^ 0xFF]) + d[1:] if (a, src) in self.corrupt else d, src) for a, d, src in frames]
      for i, (a, d, src) in enumerate(frames):
        if (a, src) in self.freeze:
          frames[i] = (a, d[:1] + bytes([(self.counters[(a, src)] << 4) | (d[1] & 0xF)]) + d[2:], src)
        elif len(d) == 8:
          self.counters[(a, src)] = d[1] >> 4
      if self.sent_1216 is not None:
        frames.append((0x1A0, self.pk.make_can_msg('SCC_CONTROL', 0, {'ACCMode': self.sent_1216})[1], 128))
      self.segs[-1].append(('cc', self.t, dict(self.cc)))
      self.segs[-1].append(('can', self.t, frames + list(extra)))

  def press_set(self):
    self.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 2
    self.step(5)
    self.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 0
    self.step(5)

  def engage(self):
    self.press_set()
    self.cc.update({'enabled': True, 'latActive': True, 'longActive': True, 'actuators.accel': 0.5,
                    'actuators.longControlState': 'pid'})

  def new_segment(self, gap_s=0.):
    self.t += int(gap_s * S)
    self.segs.append([])

  def run(self, **kw):
    segs = [f'seg{i}' for i in range(len(self.segs))]
    return replay('synthetic', segs=segs, reader=lambda path, _cc: self.segs[int(path[3:])], v_engage_min=0., **kw)


class TestReplay(unittest.TestCase):
  def test_forward_hook_and_stall(self):
    r = Route()
    r.step(150)  # fingerprint (2 s of frames before the panda state)
    r.panda_on()
    r.step(10)
    r.engage()
    fca = r.pk.make_can_msg('ADRV_0x160', CAM, {'AEB_SETTING': 1})[1]
    r.step(100, extra=[(0x160, fca, CAM)])
    r.step(2500)  # long enough for the 1 / 3 / 10 / 50 frame stalls, 5 s of engagement apart
    st = r.run(stall=True)
    self.assertEqual(st['b1']['camera_0x160_FCA_forwarded'], 100)
    self.assertNotIn('camera_0x160_FCA_BLOCKED', st['b1'])
    self.assertEqual(st['b1'].get('camera_0x1a0_FORWARDED', 0), 0)
    self.assertNotIn('our_0x160_tx_ACCEPTED', st['b1'])
    self.assertEqual(st['b2']['REFUSED'] if 'REFUSED' in st['b2'] else 0, 0)
    stalls = [s for s in st['b4'] if 'unresolved' not in s]
    self.assertEqual([s['frames'] for s in stalls], [1, 3, 10, 50])
    for s in stalls:
      # our SCC goes out every second step: a stall of n frames skips exactly n of them, so the next one is 2 (n + 1) steps on
      self.assertAlmostEqual(s['resume_t'] - s['t'], 2 * (s['frames'] + 1) * DT / S, places=6, msg=s)
      self.assertGreater(s['camera_0x1a0_seen_during'], 0)
      self.assertEqual(s['camera_0x1a0_forwarded_during'], 0)
      self.assertTrue(s['resume_ok'])
      self.assertEqual(s['resume_mode'], 1)
      self.assertLessEqual(abs(s['jump']), 0.1)

  def test_forward_verdicts_come_from_the_panda(self):
    # control runs: the bench reports what the forward hook answers, so a panda that blocks or forwards shows it
    fca = None
    for relay_fault in (True, False):
      r = Route()
      r.step(150)
      r.panda_on()
      r.step(300)  # the panda judges a relay fault only after its 1 s transition timeout (safety ticks)
      fca = fca or r.pk.make_can_msg('ADRV_0x160', CAM, {'AEB_SETTING': 1})[1]
      if relay_fault:  # a relay-checked address from the car bus: the panda stops forwarding anything
        r.step(1, extra=[(0x12A, r.pk.make_can_msg('LFA', 0, {})[1], 0)])
      r.step(20, extra=[(0x160, fca, CAM)])
      if relay_fault:
        st = r.run()
        self.assertEqual(st['b1']['camera_0x160_FCA_BLOCKED'], 20)
      else:  # the same route on a panda without the longitudinal flag: the camera's 0x1A0 is forwarded
        st = r.run(safety_param=1033)  # 1037 without LONG: the stock-longitudinal angle mode
        self.assertGreater(st['b1']['camera_0x1a0_FORWARDED'], 0)

  def test_refused_frames_keep_the_last_mode_but_count_stale_and_never_stall(self):
    # the panda exits (CANCEL) while the logged openpilot stays engaged: our frames are refused from then on. The ESC's last
    # frame from us was mode 1, so "ours" stays engaged, counted apart as stale, and no stall is started on refused frames
    r = Route()
    r.step(150)
    r.panda_on()
    r.step(10)
    r.engage()
    r.step(200)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 4
    r.step(5)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 0
    r.step(800)
    st = r.run(stall=True)
    self.assertGreater(st['b2']['REFUSED'], 300)
    self.assertAlmostEqual(st['seconds']['ours_engaged_stale'], 8.0, delta=0.2)
    self.assertEqual(st['b4'], [])

  def test_engaged_mode_with_zero_accel_is_refused_without_controls_and_never_stalls(self):
    # after the panda's exit the logged openpilot holds aReq 0: the accel check alone would pass our ACCMode 1 frames; the
    # angle mode's ACCMode rule refuses them, the bench counts them apart, and no stall starts on them
    r = Route()
    r.step(150)
    r.panda_on()
    r.step(10)
    r.engage()
    r.step(200)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 4
    r.step(5)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 0
    r.cc['actuators.accel'] = 0.
    r.step(800)
    st = r.run(stall=True)
    self.assertGreater(st['b2']['REFUSED_ONLY_FOR_ACCMODE'], 300)
    self.assertEqual(st['b2']['ACCEPTED_ENGAGED_MODE_WITHOUT_CONTROLS'], 0)
    self.assertEqual(st['b4'], [])

  def test_camera_main_gate_counted(self):
    # the camera's MAIN off: the driver's SET is refused; on: granted; switched off while engaged: the camera's frame exits
    r = Route()
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 0, 'ACCMode': 0})
    r.step(150)
    r.panda_on()
    r.step(10)
    r.press_set()
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1})
    r.step(10)
    r.engage()
    r.step(100)
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 0})
    r.step(10)
    st = r.run()
    self.assertEqual(st['gate']['set_release_REFUSED_main_off'], 1)
    self.assertEqual(st['gate']['set_release_granted'], 1)
    self.assertEqual(st['gate']['exit_camera_main_off'], 1)
    self.assertEqual([e.get('exit', e.get('refused')) for e in st['gate_examples']], ['set_release', 'camera_main_off'])

  def test_stale_camera_scc_exit_counted(self):
    r = Route()
    r.step(150)
    r.panda_on()
    r.step(10)
    r.engage()
    r.step(100)
    r.camera_scc = False
    r.step(20)
    st = r.run()
    self.assertEqual(st['gate']['exit_camera_main_unknown'], 1)

  def test_invalid_camera_scc_exit_counted(self):
    # the invalid frame itself exits (RX check); the panda's MAIN stays unknown, so the driver's SET meanwhile is refused for
    # MAIN, not counted as granted
    r = Route()
    r.step(150)
    r.panda_on()
    r.step(10)
    r.engage()
    r.step(100)
    r.corrupt.add((0x1A0, CAM))
    r.press_set()
    st = r.run()
    self.assertEqual(st['gate']['exit_rx_invalid'], 1)
    self.assertEqual(st['gate']['set_release_granted'], 1)  # only the engagement
    self.assertEqual(st['gate']['set_release_REFUSED_main_off'], 1)

  def test_rejected_button_frames_do_not_move_the_button_history(self):
    # review r1 :395: the panda keeps SET as its last button while the NONE frames after it are rejected; the bench counts
    # one release, when the first valid NONE arrives, and it is granted
    r = Route()
    r.step(150)
    r.panda_on()
    r.step(10)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 2
    r.step(5)
    r.freeze.add((0x1CF, 0))  # the counter repeats from here: past the panda's wrong-counter limit while SET is still held
    r.step(20)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 0
    r.step(10)  # NONE, all rejected
    r.freeze.clear()
    r.step(10)  # the counter runs again: NONE accepted
    st = r.run()
    self.assertEqual(dict(st['gate']), {'set_release_granted': 1})

  def test_accmode_only_refusals_exclude_a_relay_fault(self):
    # review r1 :488: with a relay fault the panda refuses every TX; those refusals are not the ACCMode rule's
    r = Route()
    r.step(150)
    r.panda_on()
    r.step(300)  # the panda judges a relay fault only after its 1 s transition timeout
    r.engage()
    r.cc['actuators.accel'] = 0.
    r.step(50)
    r.step(1, extra=[(0x12A, r.pk.make_can_msg('LFA', 0, {})[1], 0)])
    r.step(100)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 4  # CANCEL: the panda's controls end, the relay fault stays
    r.step(5)
    r.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 0
    r.step(100)
    st = r.run()
    self.assertGreater(sum(v for k, v in st['b2'].items() if k.startswith('refused_mode=1,controls_allowed=True')), 30)
    self.assertGreater(sum(v for k, v in st['b2'].items() if k.startswith('refused_mode=1,controls_allowed=False')), 30)
    self.assertNotIn('REFUSED_ONLY_FOR_ACCMODE', st['b2'])
    self.assertEqual(st['accmode_refused_examples'], [])

  def test_accmode_only_refusals_in_the_stock_long_mode(self):
    # review r2 :490: on the stock-long panda (1033) controls come from the camera's own engagement, and the panda passes only
    # a cancel (ACCMode 4): our engaged zero-accel frames are refused for ACCMode alone, with controls allowed
    r = Route()
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1, 'ACCMode': 0})
    r.step(150)
    r.panda_on()
    r.step(70)
    r.press_set()
    r.bench.cam_values['SCC_CONTROL'].update({'ACCMode': 1})  # the camera engages right after the SET press
    r.cc.update({'enabled': True, 'latActive': True, 'longActive': True, 'actuators.accel': 0.,
                 'actuators.longControlState': 'pid'})
    r.step(100)
    st = r.run(safety_param=1033)
    refused_with_controls = sum(v for k, v in st['b2'].items() if k.startswith('refused_mode=1,controls_allowed=True'))
    self.assertGreater(refused_with_controls, 30)
    # every frame we send here has aReq 0 and is refused for its ACCMode alone, before (mode 0) and after (mode 1) engaging
    refused = sum(v for k, v in st['b2'].items() if k.startswith('refused_mode='))
    self.assertGreater(refused - refused_with_controls, 30)
    self.assertEqual(st['b2']['REFUSED_ONLY_FOR_ACCMODE'], refused)

  def test_aggregate_sums_old_and_new_route_results(self):
    # review r1 :576: a route JSON from before the gate (no gate counts, no example lists) sums with ones that have them
    gate = Route()
    gate.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 0, 'ACCMode': 0})
    gate.step(150)
    gate.panda_on()
    gate.step(10)
    gate.press_set()
    gate.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1})
    gate.step(10)
    gate.engage()
    gate.step(100)
    gate.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 0})
    gate.step(10)
    accmode = Route()
    accmode.step(150)
    accmode.panda_on()
    accmode.step(10)
    accmode.engage()
    accmode.step(100)
    accmode.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 4
    accmode.step(5)
    accmode.bench.values['CRUISE_BUTTONS']['CRUISE_BUTTONS'] = 0
    accmode.cc['actuators.accel'] = 0.
    accmode.step(100)
    new_gate, new_accmode = gate.run(), accmode.run()
    old = json.loads(json.dumps(new_gate, default=dict))
    for key in ('gate', 'gate_examples', 'accmode_refused_examples'):
      del old[key]
    results = {'old': old, 'gate': new_gate, 'accmode': new_accmode}
    with tempfile.TemporaryDirectory() as d:
      paths = []
      for name, res in results.items():
        res['route'] = name
        paths.append(os.path.join(d, f'{name}.json'))
        with open(paths[-1], 'w') as f:
          json.dump(res, f, default=dict)
      out = aggregate(paths)
    self.assertEqual(out['routes'], ['old', 'gate', 'accmode'])
    self.assertEqual(out['gate'], dict(Counter(new_gate['gate']) + Counter(new_accmode['gate'])))
    self.assertEqual(out['gate']['set_release_REFUSED_main_off'], 1)
    self.assertEqual(out['gate_examples'], [dict(e, route=n) for n in ('gate', 'accmode') for e in results[n]['gate_examples']])
    self.assertEqual(len(out['gate_examples']), 2)
    self.assertEqual(out['accmode_refused_examples'],
                     [dict(e, route='accmode') for e in new_accmode['accmode_refused_examples']])
    self.assertGreater(len(out['accmode_refused_examples']), 0)
    self.assertEqual(out['b2']['REFUSED_ONLY_FOR_ACCMODE'], new_accmode['b2']['REFUSED_ONLY_FOR_ACCMODE'])
    self.assertEqual(out['b2']['REFUSED'], sum(r['b2'].get('REFUSED', 0) for r in results.values()))

  def test_stall_cut_by_the_end_of_input_is_reported(self):
    # review r2 :532: the input ends after a stall started and before our next SCC: the stall is reported, not dropped
    def route(steps_after_engage):
      r = Route()
      r.step(150)
      r.panda_on()
      r.step(10)
      r.engage()
      r.step(steps_after_engage)
      return r
    full = route(700)
    t0 = full.run(stall=True)['b4'][0]['t']
    stall_step = round(t0 * S / DT) + 1  # replay time counts from the first step
    st = route(stall_step - 170).run(stall=True)  # 170 steps up to the engagement; ends on the stall's first step
    self.assertEqual(len(st['b4']), 1)
    self.assertEqual(st['b4'][0]['unresolved'], 'end of input')
    self.assertEqual(st['b4'][0]['t'], t0)
    self.assertNotIn('resume_t', st['b4'][0])

  def test_main_press_in_the_first_camera_sample_is_not_applied_twice(self):
    # review r2 :406: no camera SCC after the panda starts, then one batch with the driver's MAIN press and the camera already
    # reporting MAIN on (ACCMode 0): the model starts with MAIN on and a SET release engages it
    r = Route()
    r.step(150)
    r.panda_on()
    r.camera_scc = False
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1, 'ACCMode': 0})
    r.step(50)
    r.camera_scc = True
    r.bench.values['CRUISE_BUTTONS']['ADAPTIVE_CRUISE_MAIN_BTN'] = 1
    r.step(1)
    r.bench.values['CRUISE_BUTTONS']['ADAPTIVE_CRUISE_MAIN_BTN'] = 0
    r.step(20)
    r.engage()
    r.step(300)
    st = r.run()
    self.assertEqual(st['b3_model']['runs'], 0)  # camera engaged with ours: no exposure
    self.assertEqual(st['b3_model_main_on']['runs'], 0)

  def test_main_press_before_the_camera_shows_it_is_not_dropped(self):
    # review r3 :108: the first camera batch still shows MAIN off (ACCMode 0) with the driver's MAIN press, the next ones
    # MAIN on: the press is applied once and a SET release engages the model
    r = Route()
    r.step(150)
    r.panda_on()
    r.camera_scc = False
    r.step(50)
    r.camera_scc = True
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 0, 'ACCMode': 0})
    r.bench.values['CRUISE_BUTTONS']['ADAPTIVE_CRUISE_MAIN_BTN'] = 1
    r.step(1)
    r.bench.values['CRUISE_BUTTONS']['ADAPTIVE_CRUISE_MAIN_BTN'] = 0
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1, 'ACCMode': 1})
    r.step(20)
    r.engage()
    r.step(300)
    st = r.run()
    self.assertEqual(st['b3_model']['runs'], 0)  # camera engaged with ours: no exposure
    self.assertEqual(st['b3_model_main_on']['runs'], 0)

  def test_camera_model_starts_from_the_first_camera_frame(self):
    # review r1 :384: after the panda starts, batches without the camera's 0x1A0, then the camera engaged with MAIN on and
    # no driver button: the model must start engaged (camera on, ours off), not from the defaults (off)
    r = Route()
    r.step(150)
    r.panda_on()
    r.camera_scc = False
    r.step(50)
    r.camera_scc = True
    r.step(400)
    st = r.run()
    self.assertGreater(st['b3_camera_on_ours_off']['seconds'], 3.5)
    self.assertEqual(st['b3_model']['runs'], 0)
    self.assertAlmostEqual(st['seconds']['camera_unknown'], 0.5, places=1)

  def test_calibration_run_ends_at_the_segment_boundary(self):
    # review r1 :482: 12.16 engaged with the camera off at the end of a cut segment, the next one starting 4 s later
    r = Route()
    r.step(150)
    r.panda_on()
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1, 'ACCMode': 0})
    r.step(100)
    r.bench.values['TCS']['ACC_REQ'] = 1
    r.sent_1216 = 1
    r.step(2)
    r.new_segment(gap_s=4.)
    r.bench.values['TCS']['ACC_REQ'] = 0
    r.sent_1216 = 0
    r.step(100)
    st = r.run()
    self.assertEqual(st['b3_1216']['runs'], 1)
    self.assertLess(st['b3_1216']['longest_s'], 0.1)

  def test_calibration_splits_a_run_at_a_contiguous_segment_boundary(self):
    # as the report's calibration: a run that goes on into the next segment, with no gap, counts as two
    r = Route()
    r.step(150)
    r.panda_on()
    r.bench.cam_values['SCC_CONTROL'].update({'MainMode_ACC': 1, 'ACCMode': 0})
    r.step(100)
    r.bench.values['TCS']['ACC_REQ'] = 1
    r.sent_1216 = 1
    r.step(150)
    r.new_segment()
    r.step(150)
    r.bench.values['TCS']['ACC_REQ'] = 0
    r.sent_1216 = 0
    r.step(10)
    st = r.run()
    self.assertEqual(st['b3_1216']['runs'], 2)
    self.assertAlmostEqual(st['b3_1216']['seconds'], 3.0, delta=0.05)

  def test_brake_edge_at_end_of_input_is_reported(self):
    # review r1 :494: a brake edge with ours engaged and no 0x1A0 after it: reported unresolved, not dropped. Whether the
    # edge's own step sends a 0x1A0 depends on the controller's frame parity, so one of two endings leaves it unresolved
    outcomes = []
    for tail in (0, 1):
      r = Route()
      r.step(150)
      r.panda_on()
      r.step(10)
      r.engage()
      r.step(300 + tail)
      r.bench.values['TCS']['DriverBraking'] = 1
      r.step(1)
      st = r.run()
      self.assertEqual(st['b5']['brake_edges_while_active'], 1)
      outcomes.append('UNRESOLVED_AT_END_OF_INPUT' in st['b5'])
      if outcomes[-1]:
        self.assertEqual(st['b5_fail'], [{'t': st['b5_fail'][0]['t'], 'seg': 0, 'unresolved': 'end of input'}])
      else:
        self.assertEqual(st['b5']['next_0x1a0_mode0_areq0_accepted'], 1)
    self.assertEqual(sorted(outcomes), [False, True])


class TestUnseen(unittest.TestCase):
  def test_exact_and_by_range(self):
    ref, ours = Values(), Values()
    for v in (1.2, 1.8, 3.0):
      ref.add({'JerkLowerLimit': v, 'COUNTER': 1})
    for v in (1.8, 5.0):
      ours.add({'JerkLowerLimit': v, 'COUNTER': 2, 'NEW': 0})
    out = unseen(ours.to_json(), ref.to_json())
    self.assertEqual(set(out), {'JerkLowerLimit', 'NEW'})
    self.assertEqual(out['JerkLowerLimit']['ours_unseen'], {'5.0': 1})
    many = Values()
    for i in range(300):
      many.add({'aReqValue': i / 100})
    ours = Values()
    ours.add({'aReqValue': 1.234})
    ours.add({'aReqValue': 3.5})
    self.assertEqual(unseen(ours.to_json(), many.to_json())['aReqValue']['ours_unseen'], {'3.5': 1})  # range: 0..2.99


if __name__ == '__main__':
  unittest.main()
