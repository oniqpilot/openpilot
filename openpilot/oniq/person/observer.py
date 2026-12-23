"""Record-only pedestrian observer. It writes log records and nothing else: no message, alert, display or control output.

It does not subscribe to carState: that message is close to msgq's 25-reader limit, and one reader too many evicts all of them,
the driving processes included. Speed comes from longitudinalPlan. The review adds pedals and exact speed from the same log."""
import json
import os
from pathlib import Path
import signal
import time

import numpy as np

from .detect import boxes, crop
from .rule import PATH_X, STEER_MAX, V_MAX, Rule

BUNDLE = Path('/data/oniq/person')
SERVICES = ['modelV2', 'longitudinalPlan', 'carControl', 'radarTracks', 'extrinsicsCalibration', 'deviceState']
TAG = 'oniq_person '
OBSERVE_MIN = .8  # m/s. Slower than the rule acts, so that scenes it misses at walking pace are still on record
FRAMES = 8  # one result per 8 camera frames, 2.5 Hz
CURVATURE_MAX = .0176*np.radians(STEER_MAX)  # curvature per steering radian on this car, fitted on the logs
SLOT = .4  # seconds the signal observer keeps the slot after its last stop plan
MAX_AGE = .6  # a result older than this cannot be compared with the plan of its moment
SUMMARY = 10.


class SlowError(RuntimeError):
  pass


class Watchdog:
  """Turns the observer off for the drive when the device cannot carry it. Reason goes to the log."""
  WINDOW, LATE_MAX = 25, 5  # results (10 s at 2.5 Hz)

  def __init__(self):
    self.late = []
    self.drops = None

  def check(self, infer, age, missed):
    self.late = (self.late + [infer > FRAMES*.05 or age > MAX_AGE or missed > 0])[-self.WINDOW:]
    if sum(self.late) > self.LATE_MAX:
      raise SlowError(f'cannot hold the period: {sum(self.late)} of the last {len(self.late)} results late, ' +
                      f'last inference {infer*1000:.0f} ms, age {age*1000:.0f} ms')

  def device(self, thermal, drops):
    """drops is modeld's 10 s average. It only rises when an input was dropped, and never quite returns to zero."""
    if thermal != 'ok':
      raise SlowError(f'thermal status {thermal}')
    if self.drops is not None and drops > self.drops:
      raise SlowError(f'driving model dropped inputs while observing ({self.drops:.3f} to {drops:.3f} %)')
    self.drops = drops

  def paused(self):
    self.drops = None


class Log:
  """One JSON object per line through cloudlog, so it ends up in rlog as logMessage. Time in each state is kept for the review."""
  def __init__(self, log):
    self.log = log
    self.state, self.since = None, None
    self.spent, self.results, self.last = {}, 0, None

  def write(self, **record):
    self.log.info(TAG + json.dumps(record, separators=(',', ':'), allow_nan=False))

  def enter(self, state, now):
    """Observing or the reason for a gap. A line per change, and totals every 10 s in case a line is lost."""
    if self.since is not None:
      self.spent[self.state] = self.spent.get(self.state, 0.) + now-self.since
    self.since = now
    if state != self.state:
      self.state = state
      self.write(kind='state', t=round(now, 3), state=state)
    if self.last is None:
      self.last = now
    if now-self.last >= SUMMARY:
      self.last = now
      self.write(kind='total', t=round(now, 3), **self.totals())

  def totals(self):
    return {'results': self.results, 'seconds': {k: round(v, 1) for k, v in self.spent.items()}}


def gate(alive, calibrated, v, curvature, slot_taken):
  """Why nothing can be observed right now, or None."""
  if not alive:
    return 'inputs'
  if not calibrated:
    return 'calibration'
  if not OBSERVE_MIN <= v <= V_MAX:
    return 'speed'
  if abs(curvature) > CURVATURE_MAX:
    return 'turn'
  return 'signal_slot' if slot_taken else None


def observe(rule, found, capture, sm):
  """Apply the rule to one detector result. Returns the log record."""
  model, plan, control, cal = sm['modelV2'], sm['longitudinalPlan'], sm['carControl'], sm['extrinsicsCalibration']
  v = float(plan.speeds[0])
  path = [0.] + [float(y) for y in np.interp(PATH_X[1:], list(model.position.x), list(model.position.y))]
  steer = float(np.degrees(control.currentCurvature/.0176))
  tracks = [(p.trackId, p.dRel, p.yRel, p.vRel) for p in sm['radarTracks'].points]
  seen, hit, request = rule.update(capture, v, steer, path, found, tracks, list(cal.rpyCalib), float(cal.height[0]))
  return {'kind': 'result', 'v': round(v, 2), 'curvature': round(float(control.currentCurvature), 4), 'people': seen,
          'two_wheelers': [[c, round(s, 2), [round(q) for q in b]] for c, s, b in found if c != 'p'],
          'rule': hit['rule'] if hit else None, 'distance': hit['z'] if hit else None, 'radar': bool(hit and hit['radar']),
          'request': request, 'plan': round(float(plan.aTarget), 2), 'would_slow': bool(request < min(0., plan.aTarget)),
          'long_active': bool(control.longActive), 'enabled': bool(control.enabled)}


def run(log):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.common.params import Params
  from openpilot.oniq.signal6.observer import stop_planned
  from .sidecar import load_session, manifest

  os.nice(19)
  os.sched_setaffinity(0, {0, 2})
  os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
  signal.alarm(30)
  session = load_session(BUNDLE)
  outputs = [o.name for o in session.outputs_meta]
  signal_observer = Params().get_bool('OniqSignalShadow')
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  sm = messaging.SubMaster(SERVICES)
  while not client.connect(False):
    time.sleep(.2)
  signal.alarm(0)
  log.write(kind='start', t=round(time.monotonic(), 3), model=manifest()['model']['sha256'][:12], signal_observer=signal_observer)

  rule, watchdog = Rule(), Watchdog()
  slot_until, next_frame, last_camera, previous = 0., 0, None, None
  while True:
    signal.alarm(5)
    sm.update(0)
    now = time.monotonic()
    model, plan, cal = sm['modelV2'], sm['longitudinalPlan'], sm['extrinsicsCalibration']
    alive = sm.all_alive(SERVICES) and sm.all_valid(SERVICES) and len(model.position.x) > 0 and len(model.velocity.x) > 0 and len(plan.speeds) > 0
    if alive and signal_observer and stop_planned(model):
      slot_until = now + SLOT
    calibrated = str(cal.calStatus) == 'calibrated' and len(cal.rpyCalib) == 3 and len(cal.height) == 1
    gap = gate(alive, calibrated, float(plan.speeds[0]) if alive else 0., float(sm['carControl'].currentCurvature), now < slot_until)
    if gap:
      log.enter(gap, now)
      rule, last_camera, previous = Rule(), None, None
      watchdog.paused()
      time.sleep(.05)
      continue
    watchdog.device(str(sm['deviceState'].thermalStatus), float(model.frameDropPerc))
    log.enter('observing', now)
    if last_camera is None:
      last_camera = now
    if now-last_camera > 2.:
      raise TimeoutError('no fresh camera frame')
    buf = client.recv()
    if buf is None or client.frame_id < next_frame:
      continue
    frame, capture = int(client.frame_id), client.timestamp_sof/1e9
    last_camera = time.monotonic()
    image = crop(buf)
    if int(buf.frame_id) != frame:
      continue
    sm.update(0)  # the plan and the path that go with this frame
    record = {'capture': round(capture, 3), 'frame': frame}
    started = time.monotonic()
    found = boxes(session.run(outputs, {'images': image.transpose(2, 0, 1)[None].astype(np.float32)}, None)[0][0])
    ended = time.monotonic()
    missed = 0 if previous is None else max(0, (frame-previous)//FRAMES-1)
    previous, next_frame = frame, frame+FRAMES
    record |= observe(rule, found, capture, sm)
    record |= {'t': round(ended, 3), 'infer_ms': round((ended-started)*1000), 'age_ms': round((ended-capture)*1000), 'missed': missed,
               'temp': round(max(sm['deviceState'].cpuTempC, default=0.), 1)}
    log.write(**record)
    log.results += 1
    watchdog.check(ended-started, ended-capture, missed)


def main():
  from openpilot.common.swaglog import cloudlog
  log = Log(cloudlog)
  try:
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    run(log)
  except Exception as exc:
    now = time.monotonic()
    log.write(kind='off', t=round(now, 3), reason=f'{type(exc).__name__}: {exc!s}'[:300], **log.totals())
  finally:
    signal.alarm(0)
