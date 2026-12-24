from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from . import observer, status
from .detect import boxes, crop, paired
from .observer import SERVICE, SERVICES, GapWatch, Vote, healthy


class TestObserver(TestCase):
  def test_registered_services(self):
    import runpy
    registry = runpy.run_path(str(Path(__file__).parents[2] / 'cereal/services.py'))
    self.assertFalse(set(SERVICES) - registry['SERVICE_LIST'].keys())

  def test_drop_and_heat(self):
    for state, drops, allowed in [('ok', 0., True), ('ok', .001, False), ('overheated', 0., False), ('critical', 0., False)]:
      self.assertEqual(healthy(SimpleNamespace(thermalStatus=state), SimpleNamespace(frameDropPerc=drops)), allowed)

  def test_leaves_the_cores_while_the_gap_is_watched(self):
    class SubMaster:
      def __init__(self, services):
        self.seen, self.logMonoTime = {SERVICE: False}, {SERVICE: 0}

      def update(self, timeout):
        pass
    gap_watch = GapWatch(True, SimpleNamespace(SubMaster=SubMaster))
    self.assertFalse(gap_watch.looking(.5))
    gap_watch.sm.seen[SERVICE], gap_watch.sm.logMonoTime[SERVICE] = True, 10*10**9
    self.assertTrue(gap_watch.looking(11.1))  # the slowest spacing of results on 2026-12-24 was 1.0 s
    self.assertFalse(gap_watch.looking(12.1))
    self.assertFalse(GapWatch(False, None).looking(10.))

  def test_the_loop_takes_no_picture_while_the_gap_is_watched(self):
    class Stop(Exception):
      pass
    plan = SimpleNamespace(action=SimpleNamespace(desiredAcceleration=-1., shouldStop=True), frameDropPerc=0.,
                           position=SimpleNamespace(x=[0., 5.]), velocity=SimpleNamespace(x=[1., 0.]))

    for looking, expected in ((False, 'picture'), (True, 'rest')):
      class SubMaster(dict):
        def __init__(self, services, looking=looking):
          super().__init__(modelV2=plan, deviceState=SimpleNamespace(thermalStatus='ok'))
          self.seen, self.logMonoTime = {SERVICE: looking}, {SERVICE: observer.time.monotonic()*1e9}

        def update(self, timeout):
          pass

        def all_alive(self, services=None):
          return True
        all_valid = all_alive
      did = []

      def stop(what, did=did):
        did.append(what)
        raise Stop
      client = SimpleNamespace(connect=lambda wait: True, recv=lambda stop=stop: stop('picture'))
      with (patch('openpilot.cereal.messaging.SubMaster', SubMaster), patch('msgq.visionipc.VisionIpcClient', return_value=client),
            patch.object(observer, 'load_session', return_value=SimpleNamespace(outputs_meta=[])),
            patch.object(observer, 'Params', return_value=SimpleNamespace(get_bool=lambda key: True)),
            patch.object(observer, 'signal'), patch.object(observer.time, 'sleep', side_effect=lambda s, stop=stop: stop('rest')),
            patch.multiple(observer.os, create=True, nice=lambda n: 0, sched_setaffinity=lambda *a: None, sched_setscheduler=lambda *a: None,
                           sched_param=lambda n: None, SCHED_IDLE=5)):
        self.assertRaises(Stop, observer.run, None)
      self.assertEqual(did, [expected])

  def test_vote_deadline(self):
    for age in [-1, 250_000_001]:
      vote = Vote()
      for i in range(2):
        self.assertFalse(vote.update(i*400_000_000, 200_000_000, True, -2., False))
      self.assertFalse(vote.update(800_000_000, age, True, -1., False))
      self.assertIsNone(vote.cap)
      self.assertFalse(vote.update(1_200_000_000, 200_000_000, True, -1., False))

  def test_vote_three(self):
    vote = Vote()
    for i in range(3):
      self.assertEqual(vote.update(i*400_000_000, 250_000_000, True, -2.+i, False), i == 2)
    self.assertEqual(vote.cap, -2.)
    vote.update(1_200_000_000, 200_000_000, True, -1., True)
    self.assertIsNone(vote.cap)
    self.assertFalse(vote.update(2_000_000_000, 200_000_000, True, -1., False))
    self.assertFalse(vote.update(2_400_000_000, 200_000_000, False, -1., False))

  def test_status(self):
    with TemporaryDirectory() as tmp, patch.object(status, 'PATH', Path(tmp)/'state'), patch.object(status.time, 'monotonic_ns', return_value=10**9):
      self.assertFalse(status.visible_red())
      status.publish(900_000_000)
      self.assertTrue(status.visible_red())
      for t in [0, 1, 2*10**9]:
        status.publish(t)
        self.assertFalse(status.visible_red())
      status.PATH.write_text('broken')
      self.assertFalse(status.visible_red())

  def test_padded_crop(self):
    data = np.full(1408 * 1152, 128, np.uint8)
    data[:1408*768] = 16
    data[144*1408+464] = 235
    a = crop(SimpleNamespace(data=data, width=1344, height=760, stride=1408, uv_offset=1408*768))
    self.assertEqual(a.shape, (192, 416, 3))
    self.assertEqual(int(a.sum()), 765)

  def test_scene(self):
    image = np.zeros((192, 416, 3), np.uint8)
    image[61:65, 122:127, 2] = image[61:65, 242:247, 2] = 255
    heads = [(120, 60, 150, 70, 0, .9), (240, 60, 270, 70, 0, .9)]
    self.assertTrue(paired(image, heads, 208))
    self.assertFalse(paired(image, heads, 70))
    self.assertFalse(paired(image, heads[:1]*3, 208))
    for c in range(1, 5):
      self.assertFalse(paired(image, heads+[(1, 2, 10, 6, c, .8)], 208))
    image[61:65, 122:127, 1] = 220
    self.assertFalse(paired(image, heads, 208))

  def test_decode(self):
    y = np.zeros((1638, 12))
    y[53, 4:6] = (1, .5)
    self.assertEqual(list(boxes(y)), [(4., 4., 12., 12., 0, .5)])
