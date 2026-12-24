"""yellowlined: looks for the yellow line on our left and logs where it is (oniqYellowLine). A log only: nothing steers by it.

At 15 to 60 km/h with openpilot steering, at most five times a second, at idle priority. It ends by itself for the drive when the
device gets warm or the driving model drops a picture while it works (person/observer.py Watchdog), and slows down until it uses
no more than SHARE of one core. Off with Params OniqYellowLineLog 0.

It reads nothing from the CAN bus and does not subscribe to carState, which is close to msgq's reader limit (person/observer.py):
the speed is the model's own.
"""
import os
import signal
import time

import numpy as np

from openpilot.oniq.person.observer import SlowError, Watchdog

from .law import Push, room
from .reader import Reader, nearest_left, nearest_right, stripes
from .view import AT, SHORTEST, layout, strip

SERVICE = 'oniqYellowLine'
SERVICES = ['modelV2', 'carControl', 'extrinsicsCalibration', 'deviceState']
VERSION = 1
V_MIN, V_MAX = 15 / 3.6, 60 / 3.6
FRESH = .25          # s, age of the model and of openpilot's state
FRAME = .05          # s
PAIR_WAIT = .15      # s to wait for the model's result on the same picture
AGE_MAX = .4         # s; the picture's buffer is used again after a second


class Budget:
  """Keeps the whole process, waiting included, under SHARE of a core by looking less often."""
  SHARE, WINDOW = .03, 10.   # s
  FRAMES = (4, 6, 8, 12)     # camera frames between pictures: 5, 3.3, 2.5 and 1.7 Hz. Slower than that the reader loses its line

  def __init__(self, now, cpu):
    self.step, self.since, self.cpu, self.used = 0, now, cpu, 0.

  @property
  def frames(self):
    return self.FRAMES[self.step]

  def update(self, now, cpu):
    if now - self.since < self.WINDOW:
      return
    self.used = (cpu - self.cpu) / (now - self.since)
    self.since, self.cpu = now, cpu
    if self.used <= self.SHARE:
      return
    if self.step == len(self.FRAMES) - 1:
      raise SlowError(f'{100*self.used:.1f} % of a core at the slowest rate')
    self.step += 1


def watching(sm, now):
  """Whether this is a moment to look."""
  if not sm.all_alive(SERVICES) or not sm.all_valid(SERVICES) or any(now - sm.logMonoTime[s]/1e9 > FRESH for s in ('modelV2', 'carControl')):
    return False
  model, cal = sm['modelV2'], sm['extrinsicsCalibration']
  if str(cal.calStatus) != 'calibrated' or len(cal.rpyCalib) != 3 or len(cal.height) != 1:
    return False
  return bool(sm['carControl'].latActive and len(model.velocity.x) and V_MIN <= model.velocity.x[0] <= V_MAX and
              len(model.position.x) and model.position.x[-1] > SHORTEST and len(model.laneLines) >= 4)


class Look:
  """One picture in, the fields of oniqYellowLine out."""
  def __init__(self) -> None:
    self.reader, self.push = Reader(), Push()

  def drop(self) -> None:
    self.reader.drop()
    self.push.drop()

  def step(self, capture, picture, model) -> dict:
    t, v = capture/1e9, float(model.velocity.x[0])
    found = stripes(picture)
    offset = self.reader.step(t, found)
    left, right = nearest_left(found), nearest_right(found)
    path = float(np.interp(AT, model.position.x, model.position.y))
    lines = [float(np.interp(AT, model.laneLines[i].x, model.laneLines[i].y)) - path for i in (1, 2)]
    sides = [lines[1]] if right is None else [lines[1], right.offset]
    curvature = self.push.step(t, v, float(model.action.desiredCurvature), room(None if offset is None else -offset), room(min(sides)))
    return {'found': offset is not None, 'offset': offset or 0., 'speed': v, 'bend': float(model.action.desiredCurvature),
            'modelLeft': lines[0], 'modelRight': lines[1], 'pushCurvature': curvature, 'pushAccel': curvature * v**2,
            **side('left', left), **side('right', right)}


def side(name, stripe) -> dict:
  if stripe is None:
    return {}
  return {name: {'seen': True, 'offset': stripe.offset, 'contrast': stripe.contrast, 'tint': min(max(stripe.tint, -9.), 9.), 'rows': stripe.rows}}


def run(log):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType

  os.nice(19)
  os.sched_setaffinity(0, {0, 2})
  os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
  signal.alarm(30)
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  sm, pm = messaging.SubMaster(SERVICES, poll='modelV2'), messaging.PubMaster([SERVICE])
  deadline = time.monotonic() + 20
  while not client.connect(False):
    if time.monotonic() > deadline:
      raise TimeoutError('no camera at start')
    time.sleep(.2)
  log.event('oniq_yellow_line', state='ready')

  look, watchdog, budget = Look(), Watchdog(), Budget(time.monotonic(), time.process_time())
  count, next_frame, last_camera = 0, 0, None
  while True:
    signal.alarm(5)
    sm.update(0)
    now = time.monotonic()
    if sm.all_alive(['modelV2', 'deviceState']) and sm.all_valid(['modelV2', 'deviceState']):
      watchdog.device(str(sm['deviceState'].thermalStatus), float(sm['modelV2'].frameDropPerc))
    budget.update(now, time.process_time())
    if not watching(sm, now):
      look.drop()
      watchdog.paused(now)
      last_camera = None
      time.sleep(.2)
      continue
    if last_camera is None:
      last_camera = now
    if now - last_camera > 2.:
      raise TimeoutError('no usable picture for 2 s')
    buf = client.recv()
    if buf is None or client.frame_id < next_frame:
      continue
    frame, capture = int(client.frame_id), int(client.timestamp_sof)
    # the path must be the one planned from this very picture: a frame older, and a bend puts the line 10 cm off
    until = time.monotonic() + PAIR_WAIT
    while sm['modelV2'].frameId < frame and time.monotonic() < until:
      sm.update(50)
    next_frame = frame + budget.frames
    model, cal = sm['modelV2'], sm['extrinsicsCalibration']
    if model.frameId == frame and watching(sm, time.monotonic()):
      cpu = time.process_time()
      picture = strip(buf, layout(model.position.x, model.position.y, np.array(cal.rpyCalib), float(cal.height[0])))
      if int(buf.frame_id) == frame and 0 <= time.monotonic() - capture/1e9 <= AGE_MAX:  # not overwritten while it was read
        last_camera = watchdog.worked = time.monotonic()
        fields = look.step(capture, picture, model)
        count += 1
        msg = messaging.new_message(SERVICE, valid=True)
        msg.oniqYellowLine = {'version': VERSION, 'captureNs': capture, 'count': count, 'cpuMs': (time.process_time() - cpu)*1000,
                              'ageMs': (time.monotonic() - capture/1e9)*1000, 'coreShare': budget.used, 'frames': budget.frames} | fields
        pm.send(SERVICE, msg)
    time.sleep(max((budget.frames - 1)*FRAME - (time.monotonic() - now), 0.))


def main():
  from openpilot.common.swaglog import cloudlog
  try:
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    run(cloudlog)
  except Exception as exc:
    cloudlog.event('oniq_yellow_line', state='off', reason=f'{type(exc).__name__}: {exc!s}'[:300])
  finally:
    signal.alarm(0)


if __name__ == '__main__':
  main()
