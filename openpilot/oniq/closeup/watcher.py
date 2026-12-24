"""gapviewd: looks at the space between us and a car ahead while we stand or crawl behind it, and publishes oniqGapView.

Only with OniqCloseUp. It uses the person observer's model file and runtime (/data/oniq/person, /data/oniq/signal6) at idle priority.
Without a fresh result the planner does not close up, so a slow, missing or stopped watcher only leaves the car where it stands.

It does not subscribe to carState, which is close to msgq's reader limit (see person/observer.py)."""
import os
import signal
import time

import numpy as np

from openpilot.oniq.person.observer import BUNDLE, FRAME_AGE, FRAMES, Watchdog

from .control import MAX_START, SERVICE, TARGET
from .view import blocking, boxes, crop

SERVICES = ['radarState', 'carControl', 'longitudinalPlan', 'extrinsicsCalibration', 'deviceState', 'modelV2']
SPEED = 1.5  # m/s, by the plan; from a little before the stop
FRESH = .25


def watched_gap(sm, now):
  """Radar distance to the car ahead if this is a moment to look, else None."""
  lead, plan, cal = sm['radarState'].leadOne, sm['longitudinalPlan'], sm['extrinsicsCalibration']
  if not sm.all_alive(SERVICES) or not sm.all_valid(SERVICES) or now - sm.logMonoTime['radarState']/1e9 > FRESH:
    return None
  if str(cal.calStatus) != 'calibrated' or len(cal.rpyCalib) != 3 or len(cal.height) != 1:
    return None
  if not sm['carControl'].longActive or not len(plan.speeds) or plan.speeds[0] > SPEED:
    return None
  return float(lead.dRel) if lead.present and lead.radar and TARGET < lead.dRel <= MAX_START + 1. else None


def result(output, gap, cal):
  """The fields of oniqGapView that one picture decides."""
  hit = blocking(boxes(output), gap, list(cal.rpyCalib), float(cal.height[0]))
  kind, score, distance = hit if hit is not None else ('', 0., 0.)
  return {'empty': hit is None, 'gap': gap, 'kind': kind, 'score': float(score), 'distance': float(distance)}


def run(log):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.oniq.person.sidecar import load_session

  os.nice(19)
  os.sched_setaffinity(0, {0, 2})
  os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
  signal.alarm(30)
  session = load_session(BUNDLE)
  outputs = [o.name for o in session.outputs_meta]
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  sm, pm = messaging.SubMaster(SERVICES), messaging.PubMaster([SERVICE])
  deadline = time.monotonic() + 20
  while not client.connect(False):
    if time.monotonic() > deadline:
      raise TimeoutError('no camera at start')
    time.sleep(.2)
  log.event('oniq_gap_view', state='ready')

  watchdog, count, next_frame, previous, last_camera = Watchdog(), 0, 0, None, None
  while True:
    signal.alarm(5)
    sm.update(0)
    now = time.monotonic()
    if sm.all_alive(['modelV2', 'deviceState']) and sm.all_valid(['modelV2', 'deviceState']):
      watchdog.device(str(sm['deviceState'].thermalStatus), float(sm['modelV2'].frameDropPerc))
    gap = watched_gap(sm, now)
    if gap is None:
      previous, last_camera = None, None
      watchdog.paused(now)
      time.sleep(.05)
      continue
    last_camera = now if last_camera is None else last_camera
    if now - last_camera > 2.:
      raise TimeoutError('no fresh camera frame')
    buf = client.recv()
    if buf is None or client.frame_id < next_frame:
      continue
    frame, capture = int(client.frame_id), int(client.timestamp_sof)
    if not 0 <= time.monotonic() - capture/1e9 <= FRAME_AGE:
      continue
    image = crop(buf)
    if int(buf.frame_id) != frame:  # overwritten while it was copied
      continue
    last_camera = started = time.monotonic()
    output = session.run(outputs, {'images': image.transpose(2, 0, 1)[None].astype(np.float32)}, None)[0][0]
    ended = time.monotonic()
    count += 1
    msg = messaging.new_message(SERVICE, valid=True)
    msg.oniqGapView = {'captureNs': capture, 'count': count, 'inferenceMs': (ended - started)*1000} | result(output, gap, sm['extrinsicsCalibration'])
    pm.send(SERVICE, msg)
    extra = 0 if previous is None else frame - previous - FRAMES
    previous, next_frame = frame, frame + FRAMES
    watchdog.check(ended - started, ended - capture/1e9, extra, ended)


def main():
  from openpilot.common.swaglog import cloudlog
  try:
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    run(cloudlog)
  except Exception as exc:
    cloudlog.event('oniq_gap_view', state='off', reason=f'{type(exc).__name__}: {exc!s}'[:300])
  finally:
    signal.alarm(0)


if __name__ == '__main__':
  main()
