"""What counts as something between us and the car ahead, and that the crop reads the pixels it says it reads."""
from itertools import pairwise
import math
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np

from openpilot.oniq.closeup import control, view, watcher
from openpilot.oniq.person import detect

RPY, HEIGHT = [0.0, 0.0, 0.0], 1.32


def body(ahead, x, kind='p', height=1.7, width=0.5):
  """Box of someone `ahead` metres from the bumper and x to the right, cut off by the bonnet."""
  z = ahead + view.CAMERA_TO_BUMPER
  row = lambda up: view.CY + view.FOCAL*(HEIGHT - up)/z  # noqa: E731
  return kind, 0.8, [view.CX + view.FOCAL*(x - width/2)/z, max(20., row(height)), view.CX + view.FOCAL*(x + width/2)/z, min(680., row(0.))]


class TestView(unittest.TestCase):
  def blocked(self, box, gap):
    return view.blocking([box], gap, RPY, HEIGHT) is not None

  def test_people_and_two_wheelers_in_between_block(self):
    for ahead in (0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0):
      for x in (-1.0, 0.0, 1.0):
        self.assertTrue(self.blocked(body(ahead, x), 6.5), (ahead, x))
      self.assertTrue(self.blocked(body(ahead, 0.0, 'b'), 6.5), ahead)
      self.assertTrue(self.blocked(body(ahead, 0.0, height=1.2), 6.5), ahead)

  def test_people_beyond_the_car_ahead_or_beside_the_lane_do_not(self):
    self.assertFalse(self.blocked(body(12.0, 0.0), 6.0))
    self.assertFalse(self.blocked(body(5.0, 3.5), 6.0))

  def test_the_nearest_is_reported(self):
    kind, _, distance = view.blocking([body(5.0, 0.0), body(2.0, 0.5, 'm')], 6.5, RPY, HEIGHT)
    self.assertEqual(kind, 'm')
    self.assertLess(distance, 3.5)

  def test_crop(self):
    stride, offset = 1408, 1408*768
    data = np.full(1408*1152, 128, np.uint8)
    data[:offset] = 16
    for dy in range(3):
      for dx in range(3):
        data[(view.Y0 + 3*100 + dy)*stride + view.X0 + 3*200 + dx] = 235
    image = view.crop(NS(data=data, width=1344, height=760, stride=stride, uv_offset=offset))
    self.assertEqual(image.shape, (detect.H, detect.W, 3))
    self.assertEqual(np.argwhere(image.sum(2) > 0).tolist(), [[100, 200]])
    data[offset + (view.Y0 + 301)//2*stride + (view.X0 + 601)//2*2 + 1] = 255  # red chroma of the same pixel
    image = view.crop(NS(data=data, width=1344, height=760, stride=stride, uv_offset=offset))
    self.assertGreater(int(image[100, 200, 2]), int(image[100, 200, 1]))
    with self.assertRaises(ValueError):
      view.crop(NS(data=b'', width=1928, height=1208, stride=2048, uv_offset=0))

  def test_crop_is_the_plain_formula(self):
    """Every pixel against the formula written out: mean of the 3 by 3 luma, rounded down, the chroma of its middle pixel, BT.601."""
    rng = np.random.default_rng(0)
    for stride, offset, data in ((1344, 1344*760, None), (1408, 1408*768, None), (1408, 1408*768, 0), (1408, 1408*768, 255)):
      data = rng.integers(0, 256, offset + stride*380, np.uint8) if data is None else np.full(offset + stride*380, data, np.uint8)
      image = view.crop(NS(data=data, width=1344, height=760, stride=stride, uv_offset=offset))
      self.assertEqual((image.dtype, image.shape), (np.uint8, (detect.H, detect.W, 3)))
      for row, col in [(0, 0), (0, detect.W-1), (detect.H-1, 0), (detect.H-1, detect.W-1), *rng.integers(0, (detect.H, detect.W), (400, 2)).tolist()]:
        y0, x0 = view.Y0 + 3*row, view.X0 + 3*col
        y = sum(int(data[(y0 + i)*stride + x0 + j]) for i in range(3) for j in range(3)) // 9
        at = offset + (y0 + 1)//2*stride + (x0 + 1)//2*2
        u, v, luma = int(data[at]) - 128, int(data[at + 1]) - 128, 298*max(y - 16, 0) + 128
        want = [min(max(p >> 8, 0), 255) for p in (luma + 516*u, luma - 100*u - 208*v, luma + 409*v)]
        self.assertEqual(image[row, col].tolist(), want, (stride, row, col))

  def test_boxes_are_in_camera_pixels(self):
    out = np.zeros((52*28 + 26*14 + 13*7, 85), np.float32)
    out[52*2 + 3, 4:6] = 1, .9  # an 8 by 8 box centred on input pixel (24, 16)
    (kind, _, box), = view.boxes(out)
    self.assertEqual((kind, box), ('p', [48 + 3*20, 20 + 3*12, 48 + 3*28, 20 + 3*20]))


class TestPace(unittest.TestCase):
  def play(self, infers):
    """Results one after another, as the watcher makes them: the newest picture, at the earliest FRAMES after the last."""
    pace, taken, now = watcher.Pace(), None, 0.0
    for infer in infers:
      taken = now - 0.06 if taken is None else max(taken + watcher.FRAMES*0.05, now - 0.06)
      now = max(now, taken + 0.04) + infer
      pace.result(taken, now)

  def test_the_times_of_a_real_drive_are_carried(self):
    # the slowest 30 results in a row of 2026-12-24, scaled to this model: 12 of them late
    self.play([0.50, 0.40, 0.37, 0.37, 0.38, 0.41, 0.39, 0.53, 0.43, 0.40, 0.39, 0.44, 0.38, 0.58, 0.47,
               0.44, 0.41, 0.38, 0.39, 0.39, 0.41, 0.51, 0.40, 0.39, 0.38, 0.46, 0.39, 0.37, 0.33, 0.32]*3)

  def test_a_device_that_never_gets_three_in_time_gives_up(self):
    self.play([0.6]*24)
    with self.assertRaisesRegex(watcher.SlowError, 'too slow'):
      self.play([0.6]*25)

  def test_heat_and_dropped_model_inputs_still_end_it(self):
    with self.assertRaises(watcher.SlowError):
      watcher.Pace().device('overheated', 0.0)
    pace = watcher.Pace()
    pace.device('ok', 0.0)
    with self.assertRaises(watcher.SlowError):
      pace.device('ok', 0.1)


class TestWatcher(unittest.TestCase):
  def sm(self, **change):
    s = {'gap': 6.0, 'radar': True, 'active': True, 'speed': 0.0, 'status': 'calibrated', 'valid': True, 'age': 0.05} | change

    class SM(dict):
      logMonoTime = {'radarState': (100. - s['age'])*1e9}

      def all_alive(self, services):
        return True

      def all_valid(self, services):
        return s['valid']
    return SM(radarState=NS(leadOne=NS(present=True, radar=s['radar'], dRel=s['gap'])), carControl=NS(longActive=s['active']),
              longitudinalPlan=NS(speeds=[s['speed']]), extrinsicsCalibration=NS(calStatus=s['status'], rpyCalib=RPY, height=[HEIGHT]))

  def test_looks_only_while_standing_or_crawling_behind_a_car(self):
    self.assertEqual(watcher.watched_gap(self.sm(), 100.), 6.0)
    for change in ({'gap': 20.}, {'gap': 2.5}, {'radar': False}, {'active': False}, {'speed': 3.}, {'status': 'uncalibrated'},
                   {'valid': False}, {'age': .5}):
      self.assertIsNone(watcher.watched_gap(self.sm(**change), 100.), change)

  def test_result(self):
    out = np.zeros((52*28 + 26*14 + 13*7, 85), np.float32)
    cal = NS(rpyCalib=RPY, height=[HEIGHT])
    self.assertTrue(watcher.result(out, 6.0, cal)['empty'])
    out[52*14 + 26, :6] = 0, 0, np.log(12), np.log(18), 1, .9  # 96 by 144 input pixels, in the middle
    found = watcher.result(out, 6.0, cal)
    self.assertEqual((found['empty'], found['kind']), (False, 'p'))

  def play(self, until, infer=lambda now: 0.0, thermal=lambda now: 'ok', lead=lambda now: 6.0):
    """The loop on a camera with 20 pictures a second, up to the first message after `until`. Rows of (time, valid, oniqGapView), and its events."""
    class Stop(Exception):
      pass
    sent, events, clock, alarm = [], [], [100.0], [math.inf]
    inputs = self.sm(age=0.0)
    inputs |= {'modelV2': NS(frameDropPerc=0.0), 'deviceState': NS(thermalStatus='ok')}
    inputs.logMonoTime = {'radarState': 1e18}  # never old

    def update(timeout):
      inputs['deviceState'].thermalStatus = thermal(clock[0])
      inputs['radarState'].leadOne.dRel = lead(clock[0])
    inputs.update = update

    class Publisher:
      def __init__(self, services):
        pass

      def send(self, service, msg):
        assert service == control.SERVICE
        sent.append((clock[0], msg.valid, msg.as_reader().oniqGapView))
        if clock[0] > until:
          raise Stop

    class Camera:
      frame_id, timestamp_sof = 0, 0

      def __init__(self, *args):
        pass

      def connect(self, wait):
        return True

      def recv(self):
        self.frame_id = int(clock[0]/0.05 + 1e-6) + 1
        clock[0] = self.frame_id*0.05
        self.timestamp_sof = int(clock[0]*1e9)
        return NS(frame_id=self.frame_id)

    def advance(seconds):
      clock[0] += seconds
      assert clock[0] < alarm[0], 'the alarm would have ended it'

    def set_alarm(seconds):
      alarm[0] = clock[0] + seconds if seconds else math.inf

    def look(*args):
      advance(infer(clock[0]))
      return [np.zeros((1, 52*28 + 26*14 + 13*7, 85), np.float32)]

    with (patch('openpilot.cereal.messaging.SubMaster', return_value=inputs), patch('openpilot.cereal.messaging.PubMaster', Publisher),
          patch('msgq.visionipc.VisionIpcClient', Camera),
          patch('openpilot.oniq.person.sidecar.load_session', return_value=NS(outputs_meta=[], run=look)),
          patch.object(watcher, 'crop', return_value=np.zeros((detect.H, detect.W, 3), np.uint8)), patch.object(watcher, 'signal', NS(alarm=set_alarm)),
          patch.object(watcher.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(watcher.time, 'sleep', advance),
          patch.multiple(watcher.os, create=True, nice=lambda n: 0, sched_setaffinity=lambda *a: None, sched_setscheduler=lambda *a: None,
                         sched_param=lambda n: None, SCHED_IDLE=5)):
      self.assertRaises(Stop, watcher.run, NS(event=lambda name, **k: events.append((clock[0], k))))
    return sent, events

  def test_the_loop_sends_a_valid_result_for_every_picture(self):
    sent, _ = self.play(100.4)
    begin, first, second = sent
    self.assertEqual((begin[1], begin[2].count, begin[2].resting), (False, 0, False))
    self.assertEqual((first[1], first[2].count, first[2].empty), (True, 1, True))
    self.assertEqual((second[1], second[2].count, round((second[2].captureNs - first[2].captureNs)/50e6)), (True, 2, watcher.FRAMES))

  @staticmethod
  def breaks(sent):
    """[begin, end] of every row of messages that say it takes a break."""
    out, resting = [], False
    for t, _, msg in sent:
      if msg.resting:
        out = out[:-1] + [[out[-1][0], t]] if resting else out + [[t, t]]
      resting = msg.resting
    return out

  def test_too_slow_is_a_break_and_then_another_try(self):
    sent, events = self.play(175.0, infer=lambda now: 0.6 if now < 130.0 else 0.33)
    (begin, end), = self.breaks(sent)
    self.assertTrue(28.0 < end - begin <= 30.0, (begin, end))
    during = [(t, valid) for t, valid, msg in sent if msg.resting]
    self.assertFalse(any(valid for _, valid in during))  # nothing the planner could take for a picture
    self.assertLessEqual(max(b[0] - a[0] for a, b in pairwise(during)), 1.01)  # the note on the screen lives on these
    before = [msg.count for t, valid, msg in sent if valid and t <= begin]
    after = [msg.count for t, valid, msg in sent if valid and t > end]
    self.assertGreater(len(after), 20)  # it looks again and stays
    self.assertEqual(after[0], before[-1] + 1)  # the planner reads a jump in these as a lost picture
    self.assertEqual([k['state'] for _, k in events], ['ready', 'resting', 'ready'])
    self.assertIn('too slow', events[1][1]['reason'])

  def test_a_break_never_hides_the_last_result(self):
    # The planner reads the newest message once in 0.05 s: one sent right after a result replaces it, also one that saw somebody
    cases = {'slow': {'infer': lambda now: 0.6}, 'hot': {'infer': lambda now: 0.33, 'thermal': lambda now: 'overheated' if now > 110.0 else 'ok'}}
    for name, case in cases.items():
      with self.subTest(name):
        sent, _ = self.play(150.0, **case)
        self.assertTrue(self.breaks(sent))
        self.assertGreater(min(b[0] - a[0] for a, b in pairwise(sent) if a[1] and not b[1]), 0.1)

  def test_a_car_ahead_lost_for_a_moment_never_hides_the_last_result(self):
    last = [100.0]

    def flicker(now):  # away once after every result
      gone, last[0] = now - last[0] > 0.3, now
      return 50.0 if gone else 6.0
    sent, _ = self.play(110.0, infer=lambda now: 0.33, lead=flicker)
    self.assertGreater(sum(valid for _, valid, _ in sent), 15)
    self.assertFalse([b for a, b in pairwise(sent) if a[1] and not b[1] and b[0] - a[0] < 0.1])
    sent, _ = self.play(130.0, lead=lambda now: 50.0 if 110.0 < now < 115.0 else 6.0)
    self.assertEqual(len([t for t, valid, _ in sent if not valid]), 2)  # it begins to look twice: the signal observer is told each time

  def test_the_breaks_grow_to_five_minutes_and_never_last_the_drive(self):
    sent, events = self.play(2100.0, infer=lambda now: 0.6)
    lengths = [k['seconds'] for _, k in events if k['state'] == 'resting']
    self.assertGreater(len(lengths), 7)
    self.assertEqual(lengths, [30., 60., 120., 240.] + [300.]*(len(lengths) - 4))
    for (begin, end), length in zip(self.breaks(sent)[:-1], lengths, strict=False):
      self.assertAlmostEqual(end - begin, length, delta=1.5)

  def test_no_look_while_it_is_hot(self):
    sent, events = self.play(230.0, thermal=lambda now: 'overheated' if 110.0 < now < 150.0 else 'ok')
    self.assertFalse([t for t, valid, _ in sent if valid and 110.5 < t < 150.0])
    self.assertTrue([t for t, valid, _ in sent if valid and t > 205.0])
    self.assertEqual([k['seconds'] for _, k in events if k['state'] == 'resting'], [30., 30.])  # not longer: nothing was asked of the device in between

  def test_a_camera_that_stops_still_ends_it(self):
    with patch.object(watcher, 'FRAME_AGE', -1.0), self.assertRaisesRegex(TimeoutError, 'no fresh camera frame'):
      self.play(200.0)
