"""Optional on-road observer. Writes a transient HUD timestamp and diagnostic logs only.

While the car stands first in line it can also look for the light that lets us go (notice.py, OniqLightNotice)."""
import importlib.util
import os
from pathlib import Path
import signal
import time

import numpy as np

from openpilot.common.params import Params
from openpilot.oniq.closeup.control import PARAM, SERVICE

from .detect import boxes, crop, direction, paired
from .green import Publisher
from .notice import NOTHING, PARAM as NOTICE_PARAM, RED_PARAM, Notice, latest, publish as publish_notice
from .status import publish

BUNDLE = Path('/data/oniq/signal6')
# The display may use old results: the most it does is to say "red" a moment too long. Nothing that brakes may use these limits.
STANDING_V = .3  # m/s
STANDING_AGE_NS, MOVING_AGE_NS = 1_000_000_000, 600_000_000
DISPLAY_GAP_NS = 850_000_000  # one picture may be skipped
# The logged braking study (shadow_cap), where age is distance.
SHADOW_AGE_NS, SHADOW_GAP_NS = 250_000_000, 460_000_000
SERVICES = ['modelV2', 'deviceState', 'extrinsicsCalibration', 'carState', 'longitudinalPlan']


def display_age(v):
  return STANDING_AGE_NS if abs(v) < STANDING_V else MOVING_AGE_NS


class Vote:
  """Three red results in a row."""
  def __init__(self, gap_max):
    self.gap_max = gap_max
    self.reset()

  def reset(self):
    self.last = 0
    self.count = 0
    self.cap = None

  def go_on(self, capture):
    """As if this vote had confirmed the red of this picture itself."""
    self.reset()
    self.last, self.count = capture, 3

  def update(self, capture, age, age_max, red, accel, override):
    if not 0 <= age <= age_max or not red:
      self.reset()
      return False
    if not 300_000_000 <= capture-self.last <= self.gap_max:
      self.reset()
    self.last = capture
    if not self.count and accel < 0:
      self.cap = accel
    if override:
      self.cap = None
    self.count += 1
    return self.count >= 3


def load_session():
  from .sidecar import verified_files
  library, model = verified_files(BUNDLE)
  spec = importlib.util.spec_from_file_location('onnxruntime_pybind11_state', str(library))
  if spec is None or spec.loader is None:
    raise ImportError('runtime unavailable')
  runtime = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(runtime)
  options = runtime.SessionOptions()
  options.intra_op_num_threads = 2
  options.inter_op_num_threads = 1
  session = runtime.InferenceSession(options, model.read_bytes(), False, False)
  session.initialize_session(['CPUExecutionProvider'], [{}], set())
  return session


def frequencies():
  try:
    return [int(p.read_text()) for p in sorted(Path('/sys/devices/system/cpu/cpufreq').glob('policy*/scaling_cur_freq'))]
  except (ValueError, OSError):
    return []


def healthy(device, model):
  return str(device.thermalStatus) == 'ok' and model.frameDropPerc == 0


def stop_planned(model):
  """The driving model plans a stop. While it does, this observer owns the shared inference slot (see person/observer.py)."""
  return model.action.desiredAcceleration < 0 and (model.action.shouldStop or
                                                   (0 < model.position.x[-1] < 50 and abs(model.velocity.x[-1]) < 1))


class GapWatch:
  """While gapviewd (oniq/closeup) looks at the space up to the car ahead, it needs the cores: together both take over twice as long.
  It then sends a message at the start and after every picture. During a break it does not look, and says so."""
  HOLD = 2.  # s after its last message; as long as gapviewd itself waits for a picture

  def __init__(self, enabled, messaging):
    self.sm = messaging.SubMaster([SERVICE]) if enabled else None

  def looking(self, now):
    if self.sm is None:
      return False
    self.sm.update(0)
    return self.sm.seen[SERVICE] and not self.sm[SERVICE].resting and now - self.sm.logMonoTime[SERVICE]/1e9 < self.HOLD


def light_notice(client, session, outputs):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  wide = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_WIDE_ROAD, True)
  for _ in range(10):
    if wide.connect(False):
      break
    time.sleep(.2)
  else:
    raise ConnectionError('no wide camera')
  return Notice(messaging, client, wide, lambda image: session.run(outputs, {'images': image}, None)[0][0], publish)


def run(log):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType

  os.nice(19)
  os.sched_setaffinity(0, {0, 2})
  os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
  signal.alarm(30)
  session = load_session()
  outputs = [o.name for o in session.outputs_meta]
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  sm = messaging.SubMaster(SERVICES)
  while not client.connect(False):
    time.sleep(.2)
  params = Params()
  gap_watch = GapWatch(params.get_bool(PARAM), messaging)
  notice_on = params.get_bool(NOTICE_PARAM)
  red_on = params.get_bool(RED_PARAM) or not notice_on
  notice = None
  display, shadow = Vote(DISPLAY_GAP_NS), Vote(SHADOW_GAP_NS)
  light = Publisher()

  def clear():
    if display.count:
      publish(0)
    display.reset()
    shadow.reset()

  armed_until = 0.
  next_frame = 0
  last_camera = None

  def notice_stop():
    if (red_at := notice.stop()):
      display.go_on(red_at)

  def notice_off(exc):
    log.warning(f'light notice off: {type(exc).__name__}: {exc!s}')
    if not red_on:
      raise exc

  if notice_on:
    try:
      notice = light_notice(client, session, outputs)
    except Exception as exc:
      notice_off(exc)
  while True:
    signal.alarm(3)
    sm.update(0)
    if sm.all_alive(['modelV2', 'deviceState']) and not healthy(sm['deviceState'], sm['modelV2']):
      raise RuntimeError('thermal warning or model frame drop')
    model = sm['modelV2']
    now = time.monotonic()
    if not sm.all_alive() or not sm.all_valid() or len(model.position.x) == 0 or len(model.velocity.x) == 0:
      if notice is not None:
        try:
          notice_stop()
        except Exception as exc:
          notice = None
          notice_off(exc)
      clear()
      last_camera = None
      time.sleep(.1)
      continue
    if notice is not None:
      try:
        if notice.standing(sm['carState'], now) and not gap_watch.looking(now):
          red_at = display.last if display.count >= 3 else 0
          display.reset()
          shadow.reset()
          last_camera = None
          notice.next_frame = next_frame
          try:
            notice.look(now, red_at, log)
          finally:
            next_frame = notice.next_frame
          continue
        notice_stop()
      except Exception as exc:
        notice = None
        notice_off(exc)
    if not red_on:
      clear()
      time.sleep(.05)
      continue
    if stop_planned(model):
      armed_until = now + .4
    if now > armed_until or gap_watch.looking(now):
      last_camera = None
      clear()
      time.sleep(.05)
      continue
    if last_camera is None:
      last_camera = now
    if now - last_camera > 2.:
      raise TimeoutError('no fresh camera frame')
    buf = client.recv()
    if buf is None or client.frame_id < next_frame:
      continue
    frame, stamp = int(client.frame_id), int(client.timestamp_sof)
    last_camera = now
    next_frame = frame + 8
    image = crop(buf)
    if int(buf.frame_id) != frame:
      clear()
      continue
    rpy = sm['extrinsicsCalibration'].rpyCalib
    path = model.position
    center = float('nan')
    if len(rpy) == 3 and str(sm['extrinsicsCalibration'].calStatus) == 'calibrated':
      center = direction(path.x, path.y, rpy[2])
    inputs = image.transpose(2, 0, 1)[None].astype(np.float32)
    output = session.run(outputs, {'images': inputs}, None)[0][0]
    scores = output[:, 4:5] * output[:, 5:]
    best = np.unravel_index(scores.argmax(), scores.shape)
    raw = list(boxes(output))
    red = paired(image, raw, center)
    light.update(stamp, raw, center)
    sm.update(0)
    car, device, model = sm['carState'], sm['deviceState'], sm['modelV2']
    safe = sm.all_alive() and sm.all_valid() and healthy(device, model)
    accel = sm['longitudinalPlan'].aTarget
    override = car.gasPressed or car.brakePressed or car.standstill or car.leftBlinker or car.rightBlinker
    age = time.monotonic_ns()-stamp
    confirmed = display.update(stamp, age, display_age(car.vEgo), red and safe, accel, override)
    shadow_confirmed = shadow.update(stamp, age, SHADOW_AGE_NS, red and safe, accel, override)
    publish(stamp if confirmed else 0)
    log.info('signal6 capture_ns=%d frame=%d age_ms=%.2f stale=%d class=%d score=%.4f pair=%d confirmed=%d ' +
             'shadow_confirmed=%d shadow_cap=%s v=%.2f center=%.1f target=%.3f actual=%.3f gas=%s brake=%s ' +
             'temp=%s khz=%s frame_drop_pct=%.5f thermal=%s raw=%s',
             stamp, frame, age/1e6, not 0 <= age <= SHADOW_AGE_NS, int(best[1]), float(scores[best]), red, confirmed,
             shadow_confirmed, shadow.cap, car.vEgo, center, accel, car.aEgo, car.gasPressed, car.brakePressed, list(device.cpuTempC), frequencies(),
             model.frameDropPerc, device.thermalStatus, [[round(float(x), 3) for x in box] for box in raw])
    if not healthy(device, model):
      raise RuntimeError('thermal warning or model frame drop')


def main():
  from openpilot.common.swaglog import cloudlog
  try:
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    run(cloudlog)
  except Exception as exc:
    cloudlog.warning(f'signal6 off: {exc!s}')
  finally:
    signal.alarm(0)
    try:
      publish(0)
      if latest() != NOTHING:
        publish_notice(NOTHING)
    except OSError:
      pass
