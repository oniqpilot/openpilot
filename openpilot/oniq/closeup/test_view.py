"""What counts as something between us and the car ahead, and that the crop reads the pixels it says it reads."""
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

  def test_the_loop_sends_a_valid_result_for_every_picture(self):
    class Stop(Exception):
      pass
    sent, clock = [], [100.0]
    inputs = self.sm(age=0.0)
    inputs |= {'deviceState': NS(thermalStatus='ok'), 'modelV2': NS(frameDropPerc=0.0)}
    inputs.update = lambda timeout: None
    inputs.logMonoTime = {'radarState': 1e18}  # never old

    class Publisher:
      def __init__(self, services):
        pass

      def send(self, service, msg):
        sent.append((service, msg.valid, msg.oniqGapView.count, msg.oniqGapView.captureNs, msg.oniqGapView.empty))
        if len(sent) == 3:
          raise Stop

    class Camera:
      frame_id, timestamp_sof = 0, 0

      def __init__(self, *args):
        pass

      def connect(self, wait):
        return True

      def recv(self):
        clock[0] += 0.05
        if self.frame_id > 40:
          raise Stop
        self.frame_id += 1
        self.timestamp_sof = int(clock[0]*1e9)
        return NS(frame_id=self.frame_id)

    out = np.zeros((1, 1, 52*28 + 26*14 + 13*7, 85), np.float32)[0]
    session = NS(outputs_meta=[], run=lambda *a: [out[None]])
    with (patch('openpilot.cereal.messaging.SubMaster', return_value=inputs), patch('openpilot.cereal.messaging.PubMaster', Publisher),
          patch('msgq.visionipc.VisionIpcClient', Camera), patch('openpilot.oniq.person.sidecar.load_session', return_value=session),
          patch.object(watcher, 'crop', return_value=np.zeros((detect.H, detect.W, 3), np.uint8)), patch.object(watcher, 'signal'),
          patch.object(watcher.time, 'monotonic', side_effect=lambda: clock[0]),
          patch.multiple(watcher.os, create=True, nice=lambda n: 0, sched_setaffinity=lambda *a: None, sched_setscheduler=lambda *a: None,
                         sched_param=lambda n: None, SCHED_IDLE=5)):
      self.assertRaises(Stop, watcher.run, NS(event=lambda *a, **k: None))
    self.assertEqual(len(sent), 3)
    begin, first, second = sent
    self.assertEqual(begin[:3], (control.SERVICE, False, 0))
    self.assertEqual((first[:3], first[4]), ((control.SERVICE, True, 1), True))
    self.assertEqual((second[1:3], round((second[3] - first[3])/50e6)), ((True, 2), watcher.FRAMES))
