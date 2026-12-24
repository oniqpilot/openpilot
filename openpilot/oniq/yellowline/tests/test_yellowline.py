"""The yellow line log: what it reads, what it would have asked for, and that it stays a log."""
import itertools
import math
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from openpilot.cereal import log, messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.transformations.camera import view_frame_from_device_frame
from openpilot.oniq.yellowline import law, recorder, view
from openpilot.oniq.yellowline.reader import HOLD, NEED, OFFSETS, Reader, stripes
from openpilot.system.manager import process_config as pc

ASPHALT, WHITE, YELLOW = (110, 95), (230, 205), (190, 60)   # luma, blue
LAMP = (1., .45)                                            # a street light with little blue
DT = .2


def road(*lines, light=(1., 1.)):
  """A strip with painted lines, each (offset, colour)."""
  out = np.empty((len(view.AHEAD), len(OFFSETS), 2), np.float32)
  out[:] = ASPHALT
  for offset, colour in lines:
    out[:, abs(OFFSETS - offset) < .07] = colour
  return out * np.array(light, np.float32)


class TestReader(unittest.TestCase):
  def read(self, *strips, reader=None, t=0.):
    reader = reader or Reader()
    return [reader.step(t + DT*i, stripes(s)) for i, s in enumerate(strips)]

  def test_yellow_line(self):
    got = self.read(*[road((-1.3, YELLOW), (1.6, WHITE))]*6)
    self.assertEqual(got[:NEED - 1], [None]*(NEED - 1))
    for y in got[NEED - 1:]:
      self.assertAlmostEqual(y, -1.3, delta=.03)

  def test_white_line_is_unknown_in_any_light(self):
    for light in ((1., 1.), LAMP, (.2, .2)):
      with self.subTest(light):
        self.assertEqual(set(self.read(*[road((-1.3, WHITE), light=light)]*8)), {None})

  def test_yellow_under_a_street_light(self):
    self.assertAlmostEqual(self.read(*[road((-1.3, YELLOW), light=LAMP)]*6)[-1], -1.3, delta=.03)

  def test_a_railing_behind_a_white_line(self):
    self.assertEqual(set(self.read(*[road((-2.2, YELLOW), (-1.3, WHITE))]*8)), {None})

  def test_keeps_the_line_past_a_bus_bay(self):
    reader = Reader()
    self.read(*[road((-1.4, YELLOW))]*5, reader=reader)
    for y in self.read(*[road((-1.4, YELLOW), (-.7, WHITE))]*5, reader=reader, t=1.):
      self.assertAlmostEqual(y, -1.4, delta=.03)

  def test_crossing(self):
    reader = Reader()
    self.read(*[road((-1.3, YELLOW))]*5, reader=reader)
    self.assertEqual(self.read(road(*[(x, YELLOW) for x in np.arange(-2.5, 2.5, .7)]), reader=reader, t=1.), [None])

  def test_never_jumps(self):
    reader = Reader()
    self.read(*[road((-1.3, YELLOW))]*5, reader=reader)
    self.assertEqual(self.read(road((-1.8, YELLOW)), reader=reader, t=1.), [None])

  def test_nearer_line_of_a_pair_after_a_gap_in_the_readings(self):
    reader = Reader()
    self.read(*[road((-1.5, YELLOW))]*5, reader=reader)
    got = self.read(*[road((-1.5, YELLOW), (-1.2, YELLOW))]*8, reader=reader, t=1.)
    self.assertIn(None, got)
    self.assertAlmostEqual(got[-1], -1.2, delta=.03)
    self.assertTrue(all(b is None or a is None or abs(a - b) < .1 for a, b in itertools.pairwise(got)))

  def test_forgets_a_line_out_of_sight(self):
    reader = Reader()
    self.read(*[road((-1.3, YELLOW))]*5, reader=reader)
    self.assertEqual(self.read(road((-1.3, YELLOW)), reader=reader, t=5*DT + HOLD + .1), [None])

  def test_empty_and_black(self):
    self.assertEqual(stripes(road()), [])
    self.assertEqual(stripes(np.zeros((len(view.AHEAD), len(OFFSETS), 2), np.float32)), [])


class Buffer(SimpleNamespace):
  """A narrow camera picture of a flat road with one line, in the camera's own NV12."""
  def __init__(self, offset, curvature=0., rpy=(0., .01, .01), height=1.3, yellow=True):
    w, h = view.SIZE
    stride = w + 64
    data = np.zeros(stride*h*3//2, np.uint8)
    data[:stride*h], data[stride*h:] = 90, 128
    super().__init__(width=w, height=h, stride=stride, uv_offset=stride*h, data=data, frame_id=0)
    s = np.arange(4., 14., .004)
    for side in np.arange(-.07, .071, .004):
      x, y, a = s, curvature*s**2/2, np.arctan(curvature*s)
      p = np.stack([x - (offset + side)*np.sin(a), y + (offset + side)*np.cos(a), np.full(len(s), height)])
      u, v, z = view.INTRINSICS @ view_frame_from_device_frame @ view.rot_from_euler(np.array(rpy)) @ p
      px, py = (u/z).astype(int), (v/z).astype(int)
      ok = (px >= 0) & (px < w) & (py >= 0) & (py < h)
      px, py = px[ok], py[ok]
      data[py*stride + px] = 190
      if yellow:
        data[stride*h + py//2*stride + px//2*2] = 60
        data[stride*h + py//2*stride + px//2*2 + 1] = 150


class TestView(unittest.TestCase):
  def test_a_line_beside_the_path_stands_upright_where_it_is(self):
    for offset, curvature in ((-1.3, 0.), (-1.2, -.015), (-1.6, .01)):
      with self.subTest(offset=offset, curvature=curvature):
        x = np.arange(0., 60., 2.)
        where = view.layout(x, curvature*x**2/2, np.array([0., .01, .01]), 1.3)
        found = [s for s in stripes(view.strip(Buffer(offset, curvature), where)) if s.contrast > .1]
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].yellow)
        self.assertAlmostEqual(found[0].offset, offset, delta=.05)

  def test_white_paint_is_white(self):
    x = np.arange(0., 60., 2.)
    found = stripes(view.strip(Buffer(-1.3, yellow=False), view.layout(x, 0*x, np.array([0., .01, .01]), 1.3)))
    self.assertEqual([s.yellow for s in found], [False])

  def test_another_camera_is_refused(self):
    buf = Buffer(-1.3)
    buf.width = 1928
    with self.assertRaises(ValueError):
      view.strip(buf, view.layout(np.arange(0., 60.), np.zeros(60), np.zeros(3), 1.3))


class TestLaw(unittest.TestCase):
  def push(self, left, right=1., v=7., bend=-.01, n=40):
    p = law.Push()
    return [p.step(i*DT, v, bend, left, right) for i in range(n)]

  def test_only_away_from_the_line_and_never_over_the_cap(self):
    for left, right, v in itertools.product(np.arange(-.5, 1.6, .1), np.arange(-.5, 1.6, .1), (4.2, 8., 16.6)):
      got = self.push(left, right, v)
      self.assertGreaterEqual(min(got), 0.)
      self.assertLessEqual(max(got)*v**2, law.MOST + 1e-9)

  def test_none_with_room_or_without_room_on_the_right(self):
    for left, right in ((.4, 1.), (.1, .3), (.2, .15), (.3, .3), (math.nan, 1.), (0., math.nan)):
      self.assertEqual(max(self.push(left, right)), 0., (left, right))

  def test_left_bends_only(self):
    self.assertGreater(self.push(0.)[-1], 0.)
    for bend in (0., .01, -1/700):
      self.assertEqual(max(self.push(0., bend=bend)), 0.)

  def test_slow_in_and_fades_out_on_unknown(self):
    p = law.Push()
    up = [p.step(i*DT, 7., -.01, 0., 1.) for i in range(20)]
    self.assertEqual(up[0], 0.)
    self.assertLess(up[1], .35*up[-1])
    down = [p.step((20 + i)*DT, 7., -.01, math.nan, 1.) for i in range(20)]
    self.assertTrue(all(a > b for a, b in itertools.pairwise([up[-1], *down])))
    self.assertLess(down[-1], .01*up[-1])


def model(v=8., frame=0, drops=0.):
  x = [float(i*i)/16 for i in range(33)]
  line = lambda y: SimpleNamespace(x=x, y=[y]*33)  # noqa: E731
  return SimpleNamespace(frameId=frame, frameDropPerc=drops, position=SimpleNamespace(x=x, y=[0.]*33), velocity=SimpleNamespace(x=[v]*33),
                         laneLines=[line(y) for y in (-4.5, -1.2, 1.6, 4.5)], action=SimpleNamespace(desiredCurvature=-.01))


class Device:
  """Camera, messages and clock for recorder.run(): the camera gives a frame per 50 ms, the model answers 60 ms later."""
  def __init__(self, seconds=6., **state):
    self.now, self.end, self.sent, self.cpu, self.reads = 100., 100. + seconds, [], 0., 0
    self.state = {'latActive': True, 'v': 8., 'thermal': 'ok', 'model_late': .06, 'cpu_per_read': 0., 'overwritten': False,
                  'drops_from': math.inf, 'capture_age': 0., 'stale': None, 'calibration': 'calibrated'} | state
    self.buf = Buffer(-1.3)

  frame_id = property(lambda s: s.frame)
  timestamp_sof = property(lambda s: int((s.frame*.05 - s.state['capture_age'])*1e9))

  def monotonic(self):
    if self.now > self.end:
      raise KeyboardInterrupt
    return self.now

  def sleep(self, s):
    self.now += s

  def connect(self, _block):
    return True

  def recv(self):
    self.now = (math.floor(self.now/.05 + 1e-6) + 1)*.05
    self.frame = round(self.now/.05)
    self.buf.frame_id = self.frame + self.state['overwritten']
    return self.buf

  # SubMaster
  valid = alive = property(lambda s: dict.fromkeys(recorder.SERVICES, True))

  def update(self, ms):
    self.now += ms/1000

  def all_alive(self, _names=None):
    return True

  all_valid = all_alive

  @property
  def logMonoTime(self):
    return {s: int((self.now - (.3 if s == self.state['stale'] else 0.))*1e9) for s in recorder.SERVICES}

  def __getitem__(self, name):
    if name == 'modelV2':
      return model(self.state['v'], math.floor((self.now - self.state['model_late'])/.05 + 1e-6),
                   drops=float(self.now - 100. > self.state['drops_from']))
    return {'carControl': SimpleNamespace(latActive=self.state['latActive']), 'deviceState': SimpleNamespace(thermalStatus=self.state['thermal']),
            'extrinsicsCalibration': SimpleNamespace(calStatus=self.state['calibration'], rpyCalib=[0., .01, .01], height=[1.3])}[name]

  def send(self, name, msg):
    assert name == recorder.SERVICE
    self.cpu += self.state['cpu_per_read']
    self.sent.append(log.Event.from_bytes(msg.to_bytes()).__enter__())


class TestRecorder(unittest.TestCase):
  def run_with(self, error=KeyboardInterrupt, **state):
    dev = Device(**state)
    clock = SimpleNamespace(monotonic=dev.monotonic, sleep=dev.sleep, process_time=lambda: dev.cpu)
    fake_os = SimpleNamespace(nice=MagicMock(), sched_setaffinity=MagicMock(), sched_setscheduler=MagicMock(), sched_param=MagicMock(), SCHED_IDLE=5)
    with (patch.object(recorder, 'time', clock), patch.object(recorder, 'os', fake_os), patch.object(recorder, 'signal'),
          patch('msgq.visionipc.VisionIpcClient', return_value=dev), patch.object(messaging, 'SubMaster', return_value=dev),
          patch.object(messaging, 'PubMaster', return_value=dev), self.assertRaises(error)):
      recorder.run(MagicMock())
    fake_os.nice.assert_called_once_with(19)
    self.assertEqual(fake_os.sched_setscheduler.call_args[0][1], fake_os.SCHED_IDLE)
    return [m.oniqYellowLine for m in dev.sent]

  def test_reads_and_logs_the_push(self):
    got = self.run_with()
    self.assertTrue(20 <= len(got) <= 31, len(got))   # 6 s at no more than 5 Hz
    last = got[-1]
    self.assertTrue(last.found and last.left.seen)
    self.assertAlmostEqual(last.offset, -1.3, delta=.05)
    self.assertAlmostEqual(last.modelLeft, -1.2, delta=.01)
    self.assertGreater(last.pushAccel, 0.)
    self.assertLessEqual(last.pushAccel, law.MOST)
    self.assertEqual((last.version, last.count, last.frames), (recorder.VERSION, len(got), 4))

  def test_silent_when_it_should_not_look(self):
    for state in ({'latActive': False}, {'v': 4.}, {'v': 17.}, {'model_late': 1.}, {'overwritten': True},
                  {'capture_age': .5}, {'stale': 'modelV2'}, {'stale': 'carControl'}, {'calibration': 'uncalibrated'}):
      with self.subTest(state):
        self.assertEqual(self.run_with(seconds=1.5, **state), [])

  def test_ends_when_the_device_is_warm(self):
    self.assertEqual(self.run_with(recorder.SlowError, thermal='overheated'), [])

  def test_ends_when_the_driving_model_falls_behind(self):
    self.assertTrue(self.run_with(recorder.SlowError, drops_from=2.))

  def test_ends_when_no_picture_can_be_used(self):
    self.assertEqual(self.run_with(TimeoutError, seconds=5., overwritten=True), [])

  def test_an_error_ends_it_quietly_with_the_reason_in_the_log(self):
    for error in (TimeoutError('no camera at start'), recorder.SlowError('thermal status overheated')):
      with (self.subTest(error), patch.object(recorder, 'run', side_effect=error), patch.object(recorder, 'signal') as signal,
            patch('openpilot.common.swaglog.cloudlog') as cloudlog):
        recorder.main()
        cloudlog.event.assert_called_once_with('oniq_yellow_line', state='off', reason=f'{type(error).__name__}: {error}')
        signal.alarm.assert_called_with(0)

  def test_slows_down_to_its_share_of_a_core(self):
    got = self.run_with(seconds=60., cpu_per_read=.010)   # 5 % at 5 Hz
    self.assertEqual([k for k, _ in itertools.groupby(m.frames for m in got)], [4, 6, 8])
    self.assertLessEqual(got[-1].coreShare, recorder.Budget.SHARE)

  def test_ends_when_the_slowest_rate_costs_too_much(self):
    self.run_with(recorder.SlowError, seconds=120., cpu_per_read=.2)


class TestStaysALog(unittest.TestCase):
  def setUp(self):
    pc._at_start.clear()
    self.addCleanup(pc._at_start.clear)

  def test_a_change_in_park_applies_from_the_next_ignition(self):
    off, on = (SimpleNamespace(get_bool=lambda key, on=on: on and key == 'OniqYellowLineLog') for on in (False, True))
    with patch.dict(pc.managed_processes):
      for before, after in ((off, on), (on, off)):
        pc.sync_observers(True, before)
        pc.sync_observers(True, after)
        self.assertEqual('yellowlined' in pc.managed_processes, before is on)
        pc.sync_observers(False, after)
        pc.sync_observers(True, after)
        self.assertEqual('yellowlined' in pc.managed_processes, after is on)
        pc.sync_observers(False, after)

  def test_registered_as_an_optional_process_that_is_on_by_default(self):
    self.assertTrue(Params().get_default_value('OniqYellowLineLog'))
    self.assertEqual(pc.OBSERVERS['yellowlined'], ('openpilot.oniq.yellowline.recorder', 'OniqYellowLineLog'))
    params = SimpleNamespace(get_bool=lambda key: key == 'OniqYellowLineLog')
    before = dict(pc.managed_processes)
    with patch.dict(pc.managed_processes):
      pc.sync_observers(False, params)
      self.assertEqual(pc.managed_processes, before)
      pc.sync_observers(True, params)
      self.assertEqual(pc.managed_processes.keys() - before.keys(), {'yellowlined'})
      self.assertFalse(pc.managed_processes['yellowlined'].get_process_state_msg().shouldBeRunning)

  def test_rlog_only(self):
    self.assertTrue(SERVICE_LIST[recorder.SERVICE].should_log)
    self.assertIsNone(SERVICE_LIST[recorder.SERVICE].decimation)
    self.assertEqual(log.Event.schema.fields[recorder.SERVICE].proto.ordinal.explicit, 142)

  def test_reads_no_bus_and_nothing_reads_it(self):
    self.assertFalse({'can', 'sendcan', 'carState'} & set(recorder.SERVICES))
    root = Path(BASEDIR) / 'openpilot'
    for path in root.rglob('*.py'):
      name = str(path.relative_to(root))
      if name.startswith('oniq/yellowline/') or name == 'cereal/services.py':
        continue
      self.assertIsNone(re.search(r'oniqYellowLine\b', path.read_text(errors='ignore')), name)


if __name__ == '__main__':
  unittest.main()
