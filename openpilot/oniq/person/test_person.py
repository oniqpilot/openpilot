import ast
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from . import observer, review, sidecar
from .detect import H, W, X0, Y0, boxes, crop
from .rule import Rule, ground, riding

CAL = ([0., 0., 0.], 1.31)
STRAIGHT = [0.]*7


def person(z, x, height=1.7, score=.8):
  """Box of someone standing z metres ahead and x to the right."""
  f = 1141.5
  return ('p', score, [672+f*(x-.25)/z, 380+f*(1.31-height)/z, 672+f*(x+.25)/z, 380+f*1.31/z])


def walk(offsets, v=4.7, z=14., step=.4, extra=(), tracks=(), steer=0., score=.8):
  rule, out = Rule(), []
  for i, x in enumerate(offsets):
    distance = z-v*step*i
    out.append(rule.update(100+i*step, v, steer, STRAIGHT, [person(distance, x, score=score), *extra], tracks, *CAL))
  return out


class TestDetect(TestCase):
  def test_crop_reads_the_right_pixels(self):
    stride, offset = 1408, 1408*768
    data = np.full(1408*1152, 128, np.uint8)
    data[:offset] = 16
    for dy in range(2):
      for dx in range(2):
        data[(Y0+2*3+dy)*stride + X0+2*5+dx] = 235
    image = crop(SimpleNamespace(data=data, width=1344, height=760, stride=stride, uv_offset=offset))
    self.assertEqual(image.shape, (H, W, 3))
    self.assertEqual(np.argwhere(image.sum(2) > 0).tolist(), [[3, 5]])
    self.assertTrue((image[3, 5] == 255).all())
    data[offset + (Y0//2+3)*stride + X0+2*5 + 1] = 255  # red chroma of the same pixel
    image = crop(SimpleNamespace(data=data, width=1344, height=760, stride=stride, uv_offset=offset))
    self.assertGreater(int(image[3, 5, 2]), int(image[3, 5, 1]))

  def test_crop_refuses_other_cameras(self):
    with self.assertRaises(ValueError):
      crop(SimpleNamespace(data=b'', width=1928, height=1208, stride=2048, uv_offset=0))

  def test_boxes(self):
    out = np.zeros((52*28+26*14+13*7, 85), np.float32)
    out[52*2+3, 4:6] = 1, .9
    out[52*2+4, :6] = -1, 0, 0, 0, 1, .8  # the same box from the next cell
    out[52*9+3, [4, 6]] = 1, .7  # bicycle
    out[52*20+3, [4, 7]] = 1, .9  # car, ignored
    found = boxes(out)
    self.assertEqual([(c, round(s, 1)) for c, s, _ in found], [('p', .9), ('b', .7)])
    self.assertEqual(found[0][2], [X0+2*20, Y0+2*12, X0+2*28, Y0+2*20])


class TestRule(TestCase):
  def test_ground(self):
    z, x, height = ground(person(12, 2)[2], *CAL)
    self.assertAlmostEqual(z, 12, 3)
    self.assertAlmostEqual(x, 2, 3)
    self.assertAlmostEqual(height, 1.7, 3)

  def test_coming_in(self):
    results = walk([3.2, 2.7, 2.2])
    self.assertEqual([hit and hit['rule'] for _, hit, _ in results], [None, None, 'enter'])
    self.assertEqual(results[-1][2], -1.)

  def test_standing_beside(self):
    self.assertFalse(any(hit for _, hit, _ in walk([2.5]*4)))

  def test_in_path_after_three(self):
    results = walk([.3]*3, v=3.)
    self.assertEqual([hit and hit['rule'] for _, hit, _ in results], [None, None, 'in'])
    self.assertLess(results[-1][2], 0)

  def test_never_stronger_than_the_promise(self):
    for v in (2., 6., 10.):
      for _, _, request in walk([.3]*5, v=v, z=20.):
        self.assertTrue(-1. <= request <= 0.)

  def test_limits(self):
    for change in ({'v': 1.2, 'z': 5.}, {'v': 11.5, 'z': 30.}, {'steer': 250.}, {'score': .4}):
      self.assertFalse(any(hit for _, hit, _ in walk([3.2, 2.7, 2.2, 1.7], **change)), change)

  def test_rider(self):
    box = person(9, 1.)[2]
    bike = ('b', .8, [box[0]-20, box[1]+60, box[2]+20, box[3]+5])
    self.assertTrue(riding(box, [bike]))
    self.assertFalse(riding(box, [('b', .8, [box[0]+400, box[1]+60, box[2]+420, box[3]])]))

  def test_rider_history_is_no_evidence(self):
    rule = Rule()
    for i in range(3):
      z = 12-1.2*i
      box = person(z, .2)[2]
      bike = [('b', .8, [box[0]-20, box[1]+60, box[2]+20, box[3]+5])] if i < 2 else []
      _, hit, request = rule.update(i*.4, 3., 0., STRAIGHT, [person(z, .2), *bike], [], *CAL)
    self.assertEqual((hit, request), (None, 0))

  def test_in_needs_three_in_a_row(self):
    rule = Rule()
    for i in (0, 1, 3):
      _, hit, _ = rule.update(i*.4, 3., 0., STRAIGHT, [person(12-1.2*i, .2)], [], *CAL)
    self.assertIsNone(hit)

  def test_request_ends_outside_the_envelope(self):
    for v, steer in ((1.2, 0.), (12., 0.), (3., 250.)):
      rule = Rule()
      for i in range(3):
        rule.update(i*.4, 3., 0., STRAIGHT, [person(12-1.2*i, .2)], [], *CAL)
      self.assertLess(rule.request, 0)
      self.assertEqual(rule.update(1.2, v, steer, STRAIGHT, [], [], *CAL)[2], 0)

  def test_request_ends(self):
    rule = Rule()
    for i in range(3):
      _, _, request = rule.update(i*.4, 3., 0., STRAIGHT, [person(12-1.2*i, .2)], [], *CAL)
    self.assertLess(request, 0)
    self.assertLess(rule.update(1.2, 3., 0., STRAIGHT, [], [], *CAL)[2], 0)
    self.assertEqual(rule.update(2.0, 3., 0., STRAIGHT, [], [], *CAL)[2], 0)

  def test_radar_agreement(self):
    walking, parked_elsewhere = (7, 12.3, -2., -4.7), (8, 12.3, 2., -4.7)
    self.assertEqual(walk([2.], tracks=[walking, parked_elsewhere])[0][0][0]['radar'], (7, 12.3, -4.7))
    self.assertIsNone(walk([2.], tracks=[(7, 12.3, -2., 3.)])[0][0][0]['radar'])


class TestObserver(TestCase):
  def test_output_is_only_the_log(self):
    nodes = list(ast.walk(ast.parse(Path(observer.__file__).read_text())))
    names = {n.attr for n in nodes if isinstance(n, ast.Attribute)} | {n.id for n in nodes if isinstance(n, ast.Name)}
    self.assertFalse(names & {'PubMaster', 'pub_sock', 'put', 'put_bool', 'put_nonblocking', 'write_text', 'write_bytes', 'open', 'send'})

  def test_services_exist_and_leave_car_state_alone(self):
    import runpy
    registry = runpy.run_path(str(Path(__file__).parents[2] / 'cereal/services.py'))
    self.assertFalse(set(observer.SERVICES) - registry['SERVICE_LIST'].keys())
    self.assertNotIn('carState', observer.SERVICES)  # near the 25-reader limit, see observer.py

  def test_gate(self):
    self.assertIsNone(observer.gate(True, True, 5., 0., False))
    for arguments, reason in (((False, True, 5., 0., False), 'inputs'), ((True, False, 5., 0., False), 'calibration'), ((True, True, .5, 0., False), 'speed'),
                              ((True, True, 12., 0., False), 'speed'), ((True, True, 5., .07, False), 'turn'), ((True, True, 5., 0., True), 'signal_slot')):
      self.assertEqual(observer.gate(*arguments), reason)

  def test_slot_is_followed_without_the_other_inputs(self):
    model = SimpleNamespace(position=SimpleNamespace(x=[0.]), velocity=SimpleNamespace(x=[0.]))
    slot = observer.Slot(True)
    slot.update(model, 10., lambda m: True)
    slot.update(model, 10.2, lambda m: False)
    self.assertTrue(slot.taken(10.39))
    self.assertFalse(slot.taken(10.41))
    off = observer.Slot(False)
    off.update(model, 10., lambda m: True)
    self.assertFalse(off.taken(10.1))

  def test_old_inputs_are_not_usable(self):
    class Bus(dict):
      logMonoTime = dict.fromkeys(observer.SERVICES, int(10e9))
      all_alive = all_valid = lambda self, names: True
    bus = Bus(modelV2=SimpleNamespace(position=SimpleNamespace(x=[0.]), velocity=SimpleNamespace(x=[0.])), longitudinalPlan=SimpleNamespace(speeds=[5.]))
    self.assertTrue(observer.usable(bus, 10.1))
    self.assertFalse(observer.usable(bus, 10.4))
    self.assertFalse(observer.usable(bus, 9.9))

  def test_watchdog_period(self):
    dog = observer.Watchdog()
    for _ in range(200):
      dog.check(.27, .35, 0)
    with self.assertRaisesRegex(observer.SlowError, 'frames behind'):
      for _ in range(25):
        dog.check(.39, .45, 1)  # nine frames instead of eight, every time
    dog = observer.Watchdog()
    for _ in range(5):
      dog.check(.45, .5, 0)
    with self.assertRaisesRegex(observer.SlowError, 'cannot hold the period'):
      dog.check(.27, .35, 8)

  def test_watchdog_device(self):
    dog = observer.Watchdog()
    for drops in (.02, .019, .018):  # an old drop fading away is not ours
      dog.device('ok', drops)
    with self.assertRaisesRegex(observer.SlowError, 'dropped inputs'):
      dog.device('ok', .023)
    dog.check(.27, .35, 0, now=10.)
    dog.paused(10.5)  # the gap began right after an inference: its drop still counts
    with self.assertRaises(observer.SlowError):
      dog.device('ok', .05)
    dog.paused(11.5)
    dog.device('ok', .05)
    with self.assertRaisesRegex(observer.SlowError, 'thermal'):
      dog.device('overheated', .05)

  def test_failure_is_logged_with_its_reason(self):
    lines = []
    module = ModuleType('openpilot.common.swaglog')
    module.cloudlog = SimpleNamespace(info=lines.append)
    with patch.dict(sys.modules, {'openpilot.common.swaglog': module}), patch.object(observer, 'run', side_effect=observer.SlowError('too slow')):
      observer.main()
    self.assertEqual(len(lines), 1)
    record = json.loads(lines[0][len(observer.TAG):])
    self.assertEqual((record['kind'], record['reason']), ('off', 'SlowError: too slow'))

  def test_time_accounting(self):
    lines = []
    log = observer.Log(SimpleNamespace(info=lines.append))
    for t, state in ((0., 'speed'), (4., 'observing'), (9., 'observing'), (12., 'signal_slot'), (13., 'signal_slot')):
      log.enter(state, t)
    self.assertEqual(json.loads(lines[-1][len(observer.TAG):])['state'], 'signal_slot')
    self.assertEqual(log.totals()['seconds'], {'speed': 4., 'observing': 8., 'signal_slot': 1.})
    self.assertEqual([json.loads(x[len(observer.TAG):])['kind'] for x in lines], ['state', 'state', 'state', 'total'])

  def test_sidecar_missing_or_changed(self):
    with TemporaryDirectory() as tmp:
      root = Path(tmp)
      with self.assertRaisesRegex(ValueError, 'missing'):
        sidecar.verified_files(root, root)
      model = sidecar.manifest()['model']
      (root/model['name']).write_bytes(b'0'*model['size'])
      with patch.object(sidecar.signal_sidecar, 'manifest', return_value={'runtime': {'files': []}}), self.assertRaisesRegex(ValueError, 'hash'):
        sidecar.verified_files(root, root)


def event(t, which, value):
  return SimpleNamespace(valid=True, which=lambda: which, logMonoTime=round(t*1e9), **{which: value})


def record(t, kind, **values):
  return event(t, 'logMessage', json.dumps({'msg': observer.TAG+json.dumps({'kind': kind, 't': t, **values})}))


def result(t, **values):
  seen = {'rider': False, 'score': .8, 'z': 12., 'offset': 1.}
  base = {'capture': t-.35, 'frame': 1, 'v': 5., 'people': [seen], 'rule': None, 'distance': None, 'radar': False, 'request': 0., 'plan': 0.,
          'would_slow': False, 'long_active': True, 'infer_ms': 270, 'age_ms': 350, 'behind': 0}
  return record(t, 'result', **(base | values))


class TestReview(TestCase):
  def drive(self, records, brake_at=None, v=5., until=20.):
    out = []
    for i in range(int(until*20)):
      t = 1+i*.05
      braking = brake_at is not None and t >= brake_at
      out.append(event(t, 'carControl', SimpleNamespace(longActive=not braking)))
      out.append(event(t+.001, 'carState', SimpleNamespace(vEgo=v, brakePressed=braking, gasPressed=False)))
    return review.read(sorted(out+records, key=lambda e: e.logMonoTime))

  def test_observed_time_and_gaps(self):
    records = [record(1., 'state', state='observing')] + [result(1.4+.4*i) for i in range(24)]  # captures 1.05 to 10.25
    records += [record(11., 'state', state='signal_slot'), record(16., 'off', reason='SlowError')]
    spent = review.exposure(self.drive(records))
    self.assertAlmostEqual(spent['observed'], 9.65, delta=.1)
    self.assertAlmostEqual(spent['no_result'], .35, delta=.1)
    self.assertAlmostEqual(spent['signal_slot'], 5., delta=.1)
    self.assertAlmostEqual(spent['off'], 5., delta=.15)
    self.assertAlmostEqual(sum(spent.values()), 19.95, delta=.1)

  def test_a_later_segment_or_a_lost_state_line(self):
    results = [result(1.4+.4*i) for i in range(24)]
    spent = review.exposure(self.drive([*results, record(11., 'state', state='signal_slot')]))
    self.assertAlmostEqual(spent['observed'], 9.3, delta=.4)
    self.assertAlmostEqual(spent['signal_slot'], 10., delta=.1)
    self.assertNotIn('not_running', spent)
    # the 10 s line restores a state whose own line was lost
    spent = review.exposure(self.drive([*results, record(12., 'total', state='signal_slot', results=24, seconds={})]))
    self.assertAlmostEqual(spent['signal_slot'], 10.4, delta=.1)  # from the last result on, not credited as observed

  def test_lost_lines_never_add_observed_time(self):
    one = result(10.25, capture=10., infer_ms=200)
    begin, slot, total = record(9.5, 'state', state='observing'), record(10.3, 'state', state='signal_slot'), record(11., 'total', state='signal_slot')
    whole, alone, lost = (review.exposure(self.drive(r))['observed'] for r in ([begin, one], [one], [begin, one, total]))
    self.assertAlmostEqual(alone, whole, delta=.001)
    self.assertLessEqual(lost, review.exposure(self.drive([begin, one, slot, total]))['observed'])

  def test_a_result_does_not_reach_into_a_gap(self):
    records = [record(1., 'state', state='observing'), result(9.9, capture=9.8), record(10., 'state', state='signal_slot')]
    spent = review.exposure(self.drive(records))
    self.assertAlmostEqual(spent['observed'], .2, delta=.051)
    self.assertAlmostEqual(spent['signal_slot'], 10.95, delta=.06)

  def test_no_observer_is_no_observation(self):
    self.assertEqual(set(review.exposure(self.drive([]))), {'not_running'})

  def test_reactions_join(self):
    slow = {'would_slow': True, 'request': -1., 'rule': 'in', 'distance': 9.}
    on = record(1., 'state', state='observing')
    records = [on, result(3., **slow), result(3.4, **slow), result(9., **slow)]
    self.assertEqual([len(g) for g in review.reactions(self.drive(records))], [2, 1])
    # the same definition as the hours: speed range, pedals, and a state that observes
    self.assertEqual(review.reactions(self.drive(records, v=1.4)), [])
    self.assertEqual(len(review.reactions(self.drive(records, brake_at=5.))), 1)
    self.assertEqual(len(review.reactions(self.drive(records[1:]))), 2)  # a lost state line loses no reaction

  def test_a_decision_after_the_brake_is_no_reaction(self):
    slow = {'would_slow': True, 'request': -1., 'rule': 'enter', 'distance': 9.}
    drive = self.drive([record(1., 'state', state='observing'), result(10.18, capture=9.83, **slow)], brake_at=10.)
    self.assertEqual(review.reactions(drive), [])
    self.assertIsNone(review.brakes(drive)[0]['rule_before_brake'])

  def test_brake_seen_before_openpilot_lets_go(self):
    slow = {'would_slow': True, 'request': -1., 'rule': 'enter', 'distance': 9.}
    out = []
    for i in range(1200):
      t = 1+i*.01
      out.append(event(t, 'carControl', SimpleNamespace(longActive=t < 10.02)))
      out.append(event(t+.001, 'carState', SimpleNamespace(vEgo=5., brakePressed=t >= 10., gasPressed=False)))
    records = [record(1., 'state', state='observing'), result(10.015, capture=9.7, **slow)]
    drive = review.read(sorted(out+records, key=lambda e: e.logMonoTime))
    self.assertEqual(review.reactions(drive), [])
    brake = review.brakes(drive)[0]
    self.assertIsNone(brake['rule_before_brake'])
    self.assertEqual(brake['people'], 1)  # its frame is from before the brake
    self.assertIn('fired 0.01 s after it', review.report([('a', drive)]))

  def test_a_reaction_needs_counted_time_in_its_frame(self):
    slow = {'would_slow': True, 'request': -1., 'rule': 'in', 'distance': 9.}
    out = []
    for i in range(1200):
      t = 1+i*.01
      out.append(event(t, 'carControl', SimpleNamespace(longActive=t >= 10.12)))
      out.append(event(t+.001, 'carState', SimpleNamespace(vEgo=5., brakePressed=False, gasPressed=False)))
    records = [record(1., 'state', state='observing'), result(10.15, capture=9.65, **slow)]
    drive = review.read(sorted(out+records, key=lambda e: e.logMonoTime))
    self.assertEqual(review.exposure(drive)['observed'], 0)
    self.assertEqual(review.reactions(drive), [])

  def test_a_catch_must_come_from_the_observed_approach(self):
    old = result(7.1, rule='enter', distance=9.)
    drive = self.drive([record(1., 'state', state='observing'), old, *[result(8.+.4*i) for i in range(5)]], brake_at=10.)
    self.assertIsNone(review.brakes(drive)[0]['rule_before_brake'])

  def test_a_hole_in_the_car_data_is_unknown_time(self):
    slow = {'would_slow': True, 'request': -1., 'rule': 'in', 'distance': 9.}
    drive = self.drive([record(1., 'state', state='observing'), result(9.9, **slow)])
    drive.car = [c for c in drive.car if not 9.7 < c[0] < 10.4]
    self.assertEqual(review.reactions(drive), [])
    self.assertAlmostEqual(sum(review.exposure(drive).values()), 19.2, delta=.12)

  def test_lost_control_messages_are_not_openpilot_time(self):
    out = [event(1., 'carControl', SimpleNamespace(longActive=True))]
    out += [event(1.01+i*.05, 'carState', SimpleNamespace(vEgo=5., brakePressed=False, gasPressed=False)) for i in range(100)]
    self.assertLess(sum(review.exposure(review.read(out)).values()), .25)

  def test_driver_brakes(self):
    on = record(1., 'state', state='observing')
    seen = [result(8.+.4*i) for i in range(5)]
    self.assertEqual(review.brakes(self.drive([], brake_at=10.))[0]['observed'], 0)
    missed = review.brakes(self.drive([on, *seen], brake_at=10.))[0]
    self.assertGreater(missed['observed'], .8)
    self.assertEqual((missed['people'], missed['rule_before_brake']), (5, None))
    caught = review.brakes(self.drive([on, *seen[:-1], result(9.6, rule='enter', distance=9.)], brake_at=10.))[0]
    self.assertAlmostEqual(caught['rule_before_brake'], .4, delta=.06)
    after = review.brakes(self.drive([on, result(10.8, rule='enter', distance=9.)], brake_at=10.))[0]
    self.assertEqual((after['observed'], after['people'], after['rule_before_brake']), (0, 0, None))
    self.assertIn('NOT OBSERVED', review.report([('a', self.drive([on, result(10.8, rule='enter', distance=9.)], brake_at=10.))]))
    self.assertIn('MISSED (too slow for the rule)', review.report([('a', self.drive([on, *seen], brake_at=10., v=1.2))]))

  def test_exit_and_start_failure_are_gaps(self):
    for text in ('persond exited with -14 (watchdog timeout); disabled until the next drive', 'persond start failed; disabled until the next drive'):
      drive = self.drive([record(1., 'state', state='observing'), event(5., 'logMessage', json.dumps({'msg': text}))])
      self.assertAlmostEqual(review.exposure(drive)['off'], 16., delta=.1)
      self.assertIn(text, review.report([('a', drive)]))
