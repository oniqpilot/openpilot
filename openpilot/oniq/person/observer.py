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
FRAME_AGE = .2  # a frame older than this is not worth an inference
FRESH = {'modelV2': .25, 'longitudinalPlan': .25, 'carControl': .25, 'radarTracks': .25}  # seconds since the message was made
SUMMARY = 10.


class SlowError(RuntimeError):
  pass


class Watchdog:
  """Turns the observer off for the drive when the device cannot carry it. Reason goes to the log."""
  WINDOW, LATE_MAX = 25, 5  # results (10 s at 2.5 Hz)
  EXTRA_MAX = 24  # camera frames past the period, over the window: nine frames instead of eight every time is too slow
  SETTLE = 1.  # seconds after an inference in which a drop is still charged to it

  def __init__(self):
    self.late, self.extra = [], []
    self.drops, self.worked = None, -1e9

  def check(self, infer, age, extra, now=0.):
    """After every inference. extra = camera frames since the last result beyond the period."""
    self.worked = now
    self.late = (self.late + [infer > FRAMES*.05 or age > MAX_AGE or extra > 1])[-self.WINDOW:]
    self.extra = (self.extra + [extra])[-self.WINDOW:]
    if sum(self.late) > self.LATE_MAX or sum(self.extra) > self.EXTRA_MAX:
      raise SlowError(f'cannot hold the period: {sum(self.late)} of the last {len(self.late)} results late, {sum(self.extra)} frames behind, ' +
                      f'last inference {infer*1000:.0f} ms, age {age*1000:.0f} ms')

  def device(self, thermal, drops):
    """On every new state, before anything decides to pause. drops is modeld's 10 s average.
    It only rises when an input was dropped, and never quite returns to zero."""
    if thermal != 'ok':
      raise SlowError(f'thermal status {thermal}')
    if self.drops is not None and drops > self.drops:
      raise SlowError(f'driving model dropped inputs while observing ({self.drops:.3f} to {drops:.3f} %)')
    self.drops = drops

  def paused(self, now):
    if now-self.worked > self.SETTLE:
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
      self.write(kind='total', t=round(now, 3), state=state, **self.totals())

  def totals(self):
    return {'results': self.results, 'seconds': {k: round(v, 1) for k, v in self.spent.items()}}


def usable(sm, now):
  """Every input is there, valid and of this moment."""
  return (sm.all_alive(SERVICES) and sm.all_valid(SERVICES) and all(0 <= now-sm.logMonoTime[s]/1e9 <= limit for s, limit in FRESH.items()) and
          len(sm['modelV2'].position.x) > 0 and len(sm['modelV2'].velocity.x) > 0 and len(sm['longitudinalPlan'].speeds) > 0)


class Slot:
  """The signal observer's claim on the inference slot. Followed on its own, whatever the state of this observer's other inputs."""
  def __init__(self, enabled):
    self.enabled, self.until = enabled, 0.

  def update(self, model, now, stop_planned):
    if self.enabled and len(model.position.x) > 0 and len(model.velocity.x) > 0 and stop_planned(model):
      self.until = now + SLOT

  def taken(self, now):
    return now < self.until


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


def run(log, parked=False, seconds=float('inf')):
  """parked keeps the detector working at standstill, to measure the device. Everything else is the same loop."""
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
  slot = Slot(Params().get_bool('OniqSignalShadow'))
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  sm = messaging.SubMaster(SERVICES)
  deadline = time.monotonic() + 20
  while not client.connect(False):
    if time.monotonic() > deadline:
      raise TimeoutError('no camera at start')
    time.sleep(.2)
  signal.alarm(0)
  log.write(kind='start', t=round(time.monotonic(), 3), model=manifest()['model']['sha256'][:12], signal_observer=slot.enabled)

  rule, watchdog = Rule(), Watchdog()
  next_frame, last_camera, previous = 0, None, None

  def blocked(now):
    slot.update(sm['modelV2'], now, stop_planned)
    plan, cal = sm['longitudinalPlan'], sm['extrinsicsCalibration']
    alive = usable(sm, now)
    calibrated = str(cal.calStatus) == 'calibrated' and len(cal.rpyCalib) == 3 and len(cal.height) == 1
    v = max(float(plan.speeds[0]), OBSERVE_MIN if parked else 0.) if alive else 0.
    return gate(alive, calibrated, v, float(sm['carControl'].currentCurvature), slot.taken(now))

  def healthy():
    if sm.all_alive(['modelV2', 'deviceState']) and sm.all_valid(['modelV2', 'deviceState']):
      watchdog.device(str(sm['deviceState'].thermalStatus), float(sm['modelV2'].frameDropPerc))

  finish = time.monotonic() + seconds
  while time.monotonic() < finish:
    signal.alarm(5)
    sm.update(0)
    now = time.monotonic()
    healthy()
    gap = blocked(now)
    if gap:
      log.enter(gap, now)
      rule, last_camera, previous = Rule(), None, None
      watchdog.paused(now)
      time.sleep(.05)
      continue
    log.enter('observing', now)
    if last_camera is None:
      last_camera = now
    if now-last_camera > 2.:
      raise TimeoutError('no fresh camera frame')
    buf = client.recv()
    if buf is None or client.frame_id < next_frame:
      continue
    frame, capture = int(client.frame_id), client.timestamp_sof/1e9
    if not 0 <= time.monotonic()-capture <= FRAME_AGE:
      continue
    image = crop(buf)
    if int(buf.frame_id) != frame:
      continue
    last_camera = time.monotonic()
    sm.update(0)  # the plan and the path that go with this frame, checked again: this is what the record will hold
    healthy()
    now = time.monotonic()
    gap = blocked(now)
    if gap:
      log.enter(gap, now)
      rule, last_camera, previous = Rule(), None, None
      continue
    record = {'capture': round(capture, 3), 'frame': frame}
    started = time.monotonic()
    found = boxes(session.run(outputs, {'images': image.transpose(2, 0, 1)[None].astype(np.float32)}, None)[0][0])
    ended = time.monotonic()
    extra = 0 if previous is None else frame-previous-FRAMES
    previous, next_frame = frame, frame+FRAMES
    if ended-capture <= MAX_AGE:
      record |= observe(rule, found, capture, sm)
    else:
      record['kind'] = 'late'  # too old to be compared with anything: no evidence, only a delay
      rule = Rule()
    # t is when the decision was ready, after the rule
    record |= {'t': round(time.monotonic(), 3), 'infer_ms': round((ended-started)*1000), 'age_ms': round((ended-capture)*1000), 'behind': extra,
               'temp': round(max(sm['deviceState'].cpuTempC, default=0.), 1)}
    sm.update(0)
    healthy()  # work that cost the car something leaves a reason, not a result
    log.write(**record)
    log.results += 1
    watchdog.check(ended-started, ended-capture, extra, ended)


def main(sink=None, **options):
  from openpilot.common.swaglog import cloudlog
  log = Log(sink or cloudlog)
  try:
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    run(log, **options)
    log.write(kind='done', t=round(time.monotonic(), 3), **log.totals())
  except Exception as exc:
    now = time.monotonic()
    log.write(kind='off', t=round(now, 3), reason=f'{type(exc).__name__}: {exc!s}'[:300], **log.totals())
  finally:
    signal.alarm(0)


if __name__ == '__main__':  # parked measurement: python -m openpilot.oniq.person.observer SECONDS > file, with the setting off
  import logging
  import sys
  logging.basicConfig(stream=sys.stdout, format='%(message)s', level=logging.INFO)
  main(logging.getLogger('persond'), parked=True, seconds=float(sys.argv[1]))
