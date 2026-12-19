"""Optional phone display. Causal motion on the bus reader, bounded sends on the asyncio loop."""
from __future__ import annotations

import asyncio
import json
import math
import struct
import time
from collections import defaultdict, deque
from threading import Event

from openpilot.selfdrive.hioniq.ws import OP_BINARY, encode_frame

RATE = 128 * 1024
ENCODE = 'qNarrowRoadEncodeData'
SAMPLES = ('carState', 'deviceMotion', 'extrinsicsCalibration', 'modelV2', 'radarState', 'deviceState', 'narrowRoadCameraState')


class RoadQueue:
  def __init__(self):
    self.queue = asyncio.Queue(maxsize=12)
    self.size = 0
    self.credit = RATE
    self.last = time.monotonic()
    self.need_key = True

  def offer(self, header, data):
    if self.need_key and not header['key']:
      return
    now = time.monotonic()
    self.credit = min(RATE, self.credit + (now - self.last) * RATE)
    self.last = now
    cost = len(header_bytes(header, 999999)) + len(data) + 18
    if self.queue.full() or cost > self.credit or self.size + cost > 2 * RATE:
      while not self.queue.empty():
        self.queue.get_nowait()
      self.size = 0
      self.need_key = True
      return
    self.need_key = False
    self.size += cost
    self.credit -= cost
    self.queue.put_nowait((header, data, cost))

  async def send(self, ws):
    while True:
      header, data, cost = await self.queue.get()
      self.size -= cost
      age = (time.monotonic_ns() - header['eofNs']) // 1_000_000
      if 0 <= age <= 400:
        meta = header_bytes(header, age)
        await ws._write(encode_frame(OP_BINARY, b'HRS1' + struct.pack('>I', len(meta)) + meta + data))


def header_bytes(header, age):
  return json.dumps(dict(header, ageMs=age), allow_nan=False, separators=(',', ':')).encode()


class RoadHub:
  def __init__(self):
    self.clients = set()
    self.enabled = Event()
    self.loop = None

  async def serve(self, ws, normal):
    client = RoadQueue()
    self.loop = asyncio.get_running_loop()
    self.clients.add(client)
    self.enabled.set()
    sender = asyncio.create_task(client.send(ws))
    try:
      await normal(ws)
    finally:
      self.clients.discard(client)
      if not self.clients:
        self.enabled.clear()
      sender.cancel()
      await asyncio.gather(sender, return_exceptions=True)

  def offer(self, header, data):
    for client in self.clients:
      client.offer(header, data)


class Tracker:
  def __init__(self):
    self.history = defaultdict(lambda: deque(maxlen=32))
    self.poses = {}
    self.last = None
    self.epoch = 0

  def add(self, event):
    if event.which() in SAMPLES:
      self.history[event.which()].append(event)

  def sample(self, service, eof, ttl=100):
    for event in reversed(self.history[service]):
      if event.logMonoTime <= eof:
        if event.valid and eof - event.logMonoTime <= ttl * 1_000_000:
          return getattr(event, service), (eof - event.logMonoTime) // 1_000_000
        break
    return None, None

  def frame(self, fid, eof, key):
    car, ca = self.sample('carState', eof)
    motion, ya = self.sample('deviceMotion', eof)
    rate = motion.angularVelocityDevice if motion is not None else None
    v = car.vEgo if car is not None and car.canValid and str(car.gearShifter) == 'drive' else None
    omega = -rate.z if rate is not None and rate.valid else None
    if v is None or omega is None or not math.isfinite(v + omega) or v <= -0.05:
      self.last = None
      v = omega = pose = None
    else:
      v = max(0., v)
      if self.last is None or self.last[0] + 1 != fid or not 30_000_000 <= eof - self.last[1] <= 70_000_000:
        self.epoch += 1
        self.poses.clear()
        pose = (0., 0., 0.)
      else:
        dt = (eof - self.last[1]) / 1e9
        x, y, yaw = self.last[2]
        mid = yaw + omega * dt / 2
        pose = (x + v * dt * math.cos(mid), y + v * dt * math.sin(mid), yaw + omega * dt)
      self.last = fid, eof, pose
      self.poses[fid] = pose
      self.poses.pop(fid - 8, None)
    header = {'v': 1, 'codec': 'h264', 'w': 526, 'h': 330, 'frameId': fid, 'eofNs': eof, 'key': key, 'epoch': self.epoch,
                  'pose': pose, 'carAgeMs': ca, 'yawAgeMs': ya, 'vEgo': v, 'yawRate': omega}
    if pose is not None and fid % 4 == 0:
      obs = self.observation(eof, pose)
      if obs:
        header['obs'] = obs
    return header

  def observation(self, eof, pose):
    model, _ = self.sample('modelV2', eof, 200)
    radar, _ = self.sample('radarState', eof, 200)
    cal, _ = self.sample('extrinsicsCalibration', eof, 2000)
    dev, _ = self.sample('deviceState', eof, 2000)
    cam, _ = self.sample('narrowRoadCameraState', eof, 300)
    if any(s is None for s in (model, radar, cal, dev, cam)):
      return None
    if str(cal.calStatus) != 'calibrated' or model.frameId not in self.poses or len(model.roadEdges) != 2:
      return None
    from openpilot.common.transformations.camera import DEVICE_CAMERAS, get_view_frame_from_road_frame
    config = DEVICE_CAMERAS.get((str(dev.deviceType), str(cam.sensor)))
    if config is None:
      return None
    camera = config.narrow_road
    k = camera.intrinsics
    k[0] *= 526 / camera.width
    k[1] *= 330 / camera.height
    matrix = k @ get_view_frame_from_road_frame(*cal.rpyCalib, 1.22)
    x, y, yaw = pose
    a, b, angle = self.poses[model.frameId]
    dx = (a-x)*math.cos(yaw) + (b-y)*math.sin(yaw)
    dy = (b-y)*math.cos(yaw) - (a-x)*math.sin(yaw)
    c, s = math.cos(angle-yaw), math.sin(angle-yaw)
    edges = []
    for edge in model.roadEdges:
      points = [(dx + c*u + s*v, dy + s*u - c*v) for u, v in zip(edge.x, edge.y, strict=True)]
      edges.append([(round(u, 3), round(v, 3)) for u, v in points if 0 <= u <= 50])
    if any(len(edge) < 2 for edge in edges):
      return None
    return {'groundToImage': matrix.flatten().tolist(), 'maxImageV': 0.80, 'edges': edges, 'edgesFrame': model.frameId,
                'leads': [[p.dRel, p.yRel] for p in (radar.leadOne, radar.leadTwo) if p.present]}


class RoadReader:
  """Owned by SharedBus. Allocate at most one extra subscription per missing topic, even across rebinds."""
  def __init__(self):
    self.hub = None
    self.sockets = {}
    self.tracker = None

  def receive(self, bus, events):
    hub = self.hub
    if hub is None or not hub.enabled.is_set():
      self.tracker = None
      return
    api = bus._messaging
    if self.tracker is None:
      self.tracker = Tracker()
      for service in (*SAMPLES, ENCODE):
        if service not in bus.services and service not in self.sockets:
          self.sockets[service] = api.sub_sock(service, conflate=service != ENCODE)
    for event in events:
      self.tracker.add(event)
    for service, sock in self.sockets.items():
      if service != ENCODE and (raw := sock.receive(non_blocking=True)) is not None:
        self.tracker.add(api.log_from_bytes(raw))
    for _ in range(4):
      raw = self.sockets[ENCODE].receive(non_blocking=True)
      if raw is None:
        break
      event = api.log_from_bytes(raw)
      frame = event.qNarrowRoadEncodeData
      if (frame.width, frame.height) != (526, 330) or str(frame.idx.type) != 'qcameraH264':
        continue
      idx = frame.idx
      if not event.valid or not 0 <= time.monotonic_ns() - idx.timestampEof <= 350_000_000:
        continue
      key = bool(idx.flags & 8)
      header = self.tracker.frame(idx.frameId, idx.timestampEof, key)
      data = (bytes(frame.header) if key else b'') + bytes(frame.data)
      if len(data) <= RATE:
        header_bytes(header, 0)  # reject non-finite metadata before crossing threads
        hub.loop.call_soon_threadsafe(hub.offer, header, data)
