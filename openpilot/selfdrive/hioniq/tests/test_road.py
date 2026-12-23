import asyncio
import time
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace as Obj

from openpilot.selfdrive.hioniq.road import RATE, RoadHub, RoadQueue, RoadReader, Tracker
from openpilot.selfdrive.hioniq.ws import Reject, Request, Upgrade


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
    q = RoadQueue(RoadHub())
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
    out = DiagnosticBroadcaster('test', secret='s')
    out.road_hub = RoadHub()
    req = Request('/', {}, {'hioniq-protocol-min': ['1'], 'hioniq-protocol-max': ['2'], 'hioniq-road': ['1']}, 'local')
    self.assertIsInstance(out.handle(req), Reject)
    req.query['token'] = 'test'
    reply = out.handle(req)
    assert isinstance(reply, Upgrade)
    self.assertNotIn('road.v1', reply.headers['Hioniq-Capabilities'])  # never over the plain link
    req.secure = True
    self.assertIsInstance(out.handle(req), Reject)  # the plain link's token opens nothing here
    req.headers['authorization'] = ['Bearer s']
    reply = out.handle(req)
    assert isinstance(reply, Upgrade)
    self.assertIn('road.v1', reply.headers['Hioniq-Capabilities'])
    req.headers.pop('hioniq-road')
    reply = out.handle(req)
    assert isinstance(reply, Upgrade)
    self.assertNotIn('road.v1', reply.headers['Hioniq-Capabilities'])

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

  def test_projection_uses_scaled_live_camera_height(self):
    from openpilot.cereal import messaging
    from openpilot.common.transformations.camera import DEVICE_CAMERAS, get_view_frame_from_road_frame
    k = DEVICE_CAMERAS[('mici', 'os04c10')].narrow_road.intrinsics
    k[0] *= 526 / 1344
    k[1] *= 330 / 760

    def projection(height):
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
      sample('extrinsicsCalibration', calStatus='calibrated', rpyCalib=[0., 0.02, 0.], height=height)
      sample('carState', gearShifter='drive', canValid=True, vEgo=10.)
      sample('deviceMotion', angularVelocityDevice={'z': 0., 'valid': True})
      sample('radarState', leadOne={'present': True, 'dRel': 20., 'yRel': 0.})
      sample('modelV2', frameId=3, roadEdges=[{'x': [5., 10., 20.], 'y': [y]*3} for y in (-3., 3.)])
      tracker.frame(3, t, True)
      return tracker.frame(4, t+50_000_000, False)['obs']['groundToImage']

    def expected(h):
      return (k @ get_view_frame_from_road_frame(0., 0.02, 0., h / 0.895)).flatten().tolist()

    for height, used in (([1.32], 1.32), ([], 1.22), ([float('nan')], 1.22), ([1.3, 1.4], 1.22),
                         ([0.2], 1.0), ([3.0], 1.6)):
      with self.subTest(height=height):
        for got, want in zip(projection(height), expected(used), strict=True):
          self.assertAlmostEqual(got, want, places=4)
    self.assertGreater(abs(projection([1.32])[7] - projection([])[7]), 1.)


class TestRoadWire(unittest.IsolatedAsyncioTestCase):
  async def test_keyframe_wire_and_cleanup(self):
    import json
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

    async def write(data, *, still_valid):
      if still_valid():
        await sent.put(data)

    await hub.serve(Obj(_write=write), session)
    self.assertFalse(hub.enabled.is_set())


class TestRoadRecovery(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    from openpilot.selfdrive.hioniq.road import SAMPLES
    from openpilot.selfdrive.hioniq.stock import StockBus

    self.hub = RoadHub()
    self.hub.loop = asyncio.get_running_loop()
    self.hub.enabled.set()
    self.client = RoadQueue(self.hub)
    self.hub.clients.add(self.client)
    self.bus = StockBus.__new__(StockBus)
    self.bus.road = RoadReader()
    self.bus.road.hub = self.hub
    self.bus.services = list(SAMPLES)
    self.bus._latest = [Mock(receive=lambda non_blocking: b'scene')]
    self.bus._can = Mock()
    self.bus.adapter = Mock(adapt=lambda events: events)
    self.scene = event('carState', 1)
    self.sock = Obj(receive=lambda non_blocking: None)
    self.api = Mock(sub_sock=lambda name, conflate: self.sock,
                    log_from_bytes=lambda raw: self.scene, drain_sock_raw=lambda sock: [])
    self.bus._messaging = self.api

  async def test_fault_drops_queue_callbacks_and_locked_write_until_fresh_key(self):
    from openpilot.selfdrive.hioniq.ws import WebSocket

    self.bus.receive()
    assert self.bus.road.tracker is not None
    self.bus.road.tracker.epoch = 12
    stale = {'key': True, 'eofNs': time.monotonic_ns()}
    self.hub.offer(stale, b'old')
    writer = Mock(drain=lambda: asyncio.sleep(0))
    ws = WebSocket(asyncio.StreamReader(), writer, 'local')
    async with ws._write_lock:
      sender = asyncio.create_task(self.client.send(ws))
      self.addAsyncCleanup(self.cancel_sender, sender)
      await asyncio.sleep(0)
      self.assertTrue(self.client.queue.empty())
      self.hub.offer(stale, b'queued')
      asyncio.get_running_loop().call_soon(self.hub.offer, stale, b'pending')
      self.sock.receive = Mock(side_effect=ValueError('secret frame bytes'))
      with self.assertLogs('hioniq_bridge', 'WARNING') as logs:
        for _ in range(10):
          self.assertEqual(self.bus.receive(), [self.scene])
      self.assertEqual(len(logs.output), 1)
      self.assertNotIn('secret', str(logs.output))
      self.assertIsNone(self.bus.road.tracker)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    writer.write.assert_not_called()
    self.assertTrue(self.client.queue.empty())
    self.assertTrue(self.client.need_key)
    self.sock.receive = lambda non_blocking: None
    self.bus.receive()
    assert self.bus.road.tracker is not None
    self.assertGreaterEqual(self.bus.road.tracker.epoch, 12)
    self.hub.offer(stale, b'late')
    self.hub.offer({'key': False, 'eofNs': time.monotonic_ns()}, b'delta')
    self.assertTrue(self.client.queue.empty())
    self.hub.offer({'key': True, 'eofNs': time.monotonic_ns()}, b'fresh')
    await asyncio.sleep(0)
    writer.write.assert_called_once()
    self.assertTrue(writer.write.call_args.args[0].endswith(b'fresh'))

  async def cancel_sender(self, sender):
    sender.cancel()
    await asyncio.gather(sender, return_exceptions=True)

  async def test_ipc_and_capnp_faults_are_bounded_and_scene_errors_propagate(self):
    from openpilot.cereal import messaging
    self.sock.receive = Mock(side_effect=messaging.IpcError(b'private details'))
    with patch('openpilot.selfdrive.hioniq.road.time.monotonic_ns', side_effect=[1, 2, 61_000_000_001]), \
         self.assertLogs('hioniq_bridge', 'WARNING') as logs:
      self.assertEqual(self.bus.receive(), [self.scene])
      self.sock.receive = lambda non_blocking: b'badframe'
      self.api.log_from_bytes = lambda raw: self.scene if raw == b'scene' else messaging.log_from_bytes(raw)
      for _ in range(2):
        self.assertEqual(self.bus.receive(), [self.scene])
    self.assertEqual(len(logs.output), 2)
    self.assertIn('suppressed=1', logs.output[-1])
    self.assertNotIn('private', str(logs.output))
    self.assertNotIn('badframe', str(logs.output))
    self.bus._latest[0].receive = Mock(side_effect=ValueError('scene'))
    with self.assertRaisesRegex(ValueError, 'scene'):
      self.bus.receive()
