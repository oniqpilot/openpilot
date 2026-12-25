"""gapviewd: looks at the space between us and a car ahead while we stand or crawl behind it, and publishes oniqGapView.

Only with OniqCloseUp. It uses the person observer's model file and runtime (/data/oniq/person, /data/oniq/signal6) at idle priority.
Without a fresh result the planner does not close up, so a slow, missing or stopped watcher only leaves the car where it stands.
When the device is too slow or too hot, it takes a break and tries again. The driving screen says so (note.py).

It does not subscribe to carState, which is close to msgq's reader limit (see person/observer.py)."""
import os
import signal
import time

import numpy as np

from openpilot.oniq.person.observer import BUNDLE, FRAME_AGE, SlowError, Watchdog

from .control import MAX_START, SERVICE, TARGET, VIEW_AGE, VIEWS
from .view import blocking, boxes, crop

SERVICES = ['radarState', 'carControl', 'longitudinalPlan', 'extrinsicsCalibration', 'deviceState', 'modelV2']
SPEED = 1.5  # m/s, by the plan; from a little before the stop
FRESH = .25
FRAMES = 8  # camera frames per result. 0.4 s, and a result arrives about 0.42 s after its picture: together inside VIEW_AGE
BREAK, BREAK_MAX = 30., 300.  # s; every break of a drive is twice as long as the one before, so a device that cannot carry it is asked less
SAY = 1.  # s between the messages that say it takes a break


class Pace(Watchdog):
  """The device checks of the person observer, with a limit on time that follows from what the planner needs: a result is late when the
  one before it was older than VIEW_AGE by the time it arrived. The planner brakes by itself on each late one. The watcher only takes a
  break when a whole window never has the VIEWS results on time in a row that closing up needs."""
  def __init__(self):
    super().__init__()
    self.taken = None  # s, picture of the result before, None when it was not looking then

  def result(self, taken, now):
    self.worked = now
    self.late = (self.late + [now - (taken if self.taken is None else self.taken) > VIEW_AGE])[-self.WINDOW:]
    self.taken = taken
    row = best = 0
    for late in self.late:
      row = 0 if late else row + 1
      best = max(best, row)
    if len(self.late) == self.WINDOW and best < VIEWS:
      raise SlowError(f'too slow: {sum(self.late)} of the last {self.WINDOW} results came when the one before was over {VIEW_AGE} s old, ' +
                      f'the last one {now - taken:.2f} s after its picture')

  def paused(self, now):
    super().paused(now)
    self.taken = None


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

  tally, before, seconds = Tally(), 0, 0.
  while True:
    try:
      look(session, outputs, client, sm, pm, tally)
    except SlowError as exc:
      if tally.results > before:  # it has worked since the last break. Heat alone, far from any stop, makes no break longer
        seconds = min(2*seconds, BREAK_MAX)
      before, seconds = tally.results, max(seconds, BREAK)
      log.event('oniq_gap_view', state='resting', seconds=seconds, reason=str(exc)[:300])
      rest(pm, seconds)
      log.event('oniq_gap_view', state='ready')


class Tally:
  """Results of this drive. The number goes on over a break: the planner takes a jump for a lost result."""
  results = 0


def rest(pm, seconds):
  """Every message comes after a wait: the planner reads only the newest one, and the last result may have seen somebody."""
  from openpilot.cereal import messaging
  until = time.monotonic() + seconds
  while (left := until - time.monotonic()) > 0:
    signal.alarm(5)
    time.sleep(min(SAY, left))
    msg = messaging.new_message(SERVICE)  # not valid: nothing the planner could take for a picture
    msg.oniqGapView.resting = True
    pm.send(SERVICE, msg)


def look(session, outputs, client, sm, pm, tally):
  """Picture after picture, until the device cannot carry it."""
  from openpilot.cereal import messaging
  pace, next_frame, last_camera = Pace(), 0, None
  while True:
    signal.alarm(5)
    sm.update(0)
    now = time.monotonic()
    if sm.all_alive(['modelV2', 'deviceState']) and sm.all_valid(['modelV2', 'deviceState']):
      pace.device(str(sm['deviceState'].thermalStatus), float(sm['modelV2'].frameDropPerc))
    gap = watched_gap(sm, now)
    if gap is None:
      last_camera = None
      pace.paused(now)
      time.sleep(.05)
      continue
    if last_camera is None:
      last_camera = now
      if now - pace.worked > SAY:  # else the last result still says so, and must not be replaced before the planner has read it
        pm.send(SERVICE, messaging.new_message(SERVICE))  # not valid, no result: the signal observer leaves the cores to this one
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
    tally.results += 1
    msg = messaging.new_message(SERVICE, valid=True)
    msg.oniqGapView = {'captureNs': capture, 'count': tally.results, 'inferenceMs': (ended - started)*1000} | result(output, gap, sm['extrinsicsCalibration'])
    pm.send(SERVICE, msg)
    next_frame = frame + FRAMES
    pace.result(capture/1e9, ended)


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
