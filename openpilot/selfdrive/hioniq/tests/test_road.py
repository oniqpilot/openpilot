import unittest
from types import SimpleNamespace as Obj

from openpilot.selfdrive.hioniq.road import RATE, RoadHub, RoadQueue, RoadReader, Tracker
from openpilot.selfdrive.hioniq.ws import Reject, Request


def event(name, t, **values):
  return Obj(which=lambda: name, logMonoTime=t, valid=True, **{name: Obj(**values)})


class TestRoad(unittest.TestCase):
  def test_causal_pose_and_restart(self):
    tracker = Tracker()
    start = 1_000_000_000
    tracker.add(event('carState', start, vEgo=10., gearShifter='drive', canValid=True))
    tracker.add(event('deviceMotion', start, angularVelocityDevice=Obj(z=-0.2, valid=True)))
    tracker.add(event('carState', start+60_000_000, vEgo=90., gearShifter='reverse', canValid=True))
    first = tracker.frame(1, start, True)
    second = tracker.frame(2, start+50_000_000, False)
    self.assertEqual(first['pose'], (0., 0., 0.))
    self.assertAlmostEqual(second['pose'][0], 0.5, places=4)
    self.assertAlmostEqual(second['pose'][2], 0.01)
    self.assertIsNone(tracker.frame(3, start+100_000_000, False)['pose'])
    tracker.add(event('carState', start+110_000_000, vEgo=10., gearShifter='drive', canValid=True))
    self.assertIsNone(tracker.frame(4, start+150_000_000, False)['pose'])
    tracker.add(event('deviceMotion', start+175_000_000, angularVelocityDevice=Obj(z=0., valid=True)))
    new = tracker.frame(5, start+200_000_000, False)
    self.assertGreater(new['epoch'], first['epoch'])
    self.assertEqual(new['pose'], first['pose'])

  def test_backpressure(self):
    q = RoadQueue()
    q.offer({'key': False}, b'x')
    self.assertTrue(q.queue.empty())
    q.offer({'key': True}, b'y')
    self.assertEqual(q.queue.qsize(), 1)
    q.offer({'key': False}, bytes(RATE))
    q.offer({'key': False}, b'z')
    self.assertTrue(q.queue.empty())
    self.assertTrue(q.need_key)

  def test_no_reader_without_client(self):
    reader = RoadReader()
    reader.hub = RoadHub()
    reader.receive(None, [])
    self.assertFalse(reader.sockets)

  def test_auth_and_opt_in(self):
    from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster
    out = DiagnosticBroadcaster('test')
    out.road_hub = RoadHub()
    req = Request('/', {}, {'hioniq-protocol-min': ['1'], 'hioniq-protocol-max': ['2'], 'hioniq-road': ['1']}, 'local')
    self.assertIsInstance(out.handle(req), Reject)
    req.query['token'] = 'test'
    self.assertIn('road.v1', out.handle(req).headers['Hioniq-Capabilities'])
    req.headers.pop('hioniq-road')
    self.assertNotIn('road.v1', out.handle(req).headers['Hioniq-Capabilities'])

  def test_stock_camera_projection(self):
    from openpilot.cereal import messaging
    tracker = Tracker()
    t = 2_000_000_000

    def sample(kind, **fields):
      msg = messaging.new_message(kind, valid=True, logMonoTime=t)
      obj = getattr(msg, kind)
      for key, value in fields.items():
        setattr(obj, key, value)
      tracker.add(messaging.log_from_bytes(msg.to_bytes()))

    sample('deviceState', deviceType='mici')
    sample('narrowRoadCameraState', sensor='os04c10')
    sample('extrinsicsCalibration', calStatus='calibrated', rpyCalib=[0., 0., 0.])
    sample('carState', gearShifter='drive', canValid=True, vEgo=10.)
    sample('deviceMotion', angularVelocityDevice={'z': 0., 'valid': True})
    sample('radarState', leadOne={'present': True, 'dRel': 20., 'yRel': 0.})
    sample('modelV2', frameId=3, roadEdges=[{'x': [5., 10., 20.], 'y': [y]*3} for y in (-3., 3.)])
    self.assertNotIn('obs', tracker.frame(3, t, True))
    obs = tracker.frame(4, t+50_000_000, False)['obs']
    self.assertEqual(obs['edges'][0][0], (4.5, 3.))
    self.assertEqual(obs['leads'], [[20., 0.]])
    self.assertEqual(len(obs['groundToImage']), 12)
    self.assertAlmostEqual(obs['groundToImage'][0], 263.)


class TestRoadWire(unittest.IsolatedAsyncioTestCase):
  async def test_keyframe_wire_and_cleanup(self):
    import asyncio
    import json
    import time
    from openpilot.cereal import messaging
    from openpilot.selfdrive.hioniq.road import ENCODE, SAMPLES

    hub = RoadHub()
    reader = RoadReader()
    reader.hub = hub
    msg = messaging.new_message(ENCODE, valid=True)
    frame = msg.qNarrowRoadEncodeData
    frame.width, frame.height = 526, 330
    frame.idx.type = 'qcameraH264'
    frame.idx.flags = 8
    frame.idx.frameId = 2
    frame.idx.timestampEof = time.monotonic_ns()
    frame.header, frame.data = b'header', b'video'
    packets = [None, msg.to_bytes()]
    sock = Obj(receive=lambda non_blocking: packets.pop())
    api = Obj(sub_sock=lambda name, conflate: sock, log_from_bytes=messaging.log_from_bytes)
    sent = asyncio.Queue()

    async def session(ws):
      reader.receive(Obj(_messaging=api, services=SAMPLES), [])
      data = await asyncio.wait_for(sent.get(), 1.)
      self.assertEqual(data[0], 0x82)
      payload = data[4:] if data[1] == 126 else data[2:]
      self.assertEqual(payload[:4], b'HRS1')
      end = 8 + int.from_bytes(payload[4:8], 'big')
      header = json.loads(payload[8:end])
      self.assertIsNone(header['pose'])
      self.assertNotIn('obs', header)
      self.assertEqual(payload[end:], b'headervideo')

    await hub.serve(Obj(_write=sent.put), session)
    self.assertFalse(hub.enabled.is_set())
