"""garaged: once a second, is the car in a car park (scene.py, place.py)? Publishes oniqGarage. Nothing here moves the car.

An OptionalProcess: when it dies, hangs or is late, the planner's limit goes away and openpilot drives as it does without it.
It does not subscribe to carState, which is close to msgq's reader limit (see oniq/person/observer.py)."""
import math
import os
import time

SERVICES = ['longitudinalPlan', 'carControl', 'narrowRoadCameraState']
STEP = .1  # s
PERIOD = 1.  # s between pictures
FRAME_AGE = .2  # s
MAX_STEP = .5  # s; a longer hole counts as this much driving


class Watcher:
  """Feeds place.py: motion every step, a picture once a second."""
  def __init__(self, scene, place):
    self.scene, self.place = scene, place
    self.moved = None

  def move(self, now, v, ned):
    dt = 0. if self.moved is None else min(MAX_STEP, now - self.moved)
    self.moved = now
    self.place.move(v, math.degrees(ned[1]) if len(ned) == 3 else 0., dt)

  def see(self, capture, v, image, exposure):
    scores = self.scene.score(capture, image)
    self.place.see(capture, v, scores, exposure)
    return scores


def run():
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.oniq.garage.place import Place
  from openpilot.oniq.garage.scene import Scene, picture

  os.nice(19)
  watcher = Watcher(Scene(), Place())
  sm, pm = messaging.SubMaster(SERVICES), messaging.PubMaster(['oniqGarage'])
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  taken = -PERIOD
  while True:
    time.sleep(STEP)
    sm.update(0)
    now = time.monotonic()
    plan = sm['longitudinalPlan']
    if not sm.all_alive(SERVICES) or not len(plan.speeds):
      watcher.moved = None
      continue
    v = float(plan.speeds[0])
    watcher.move(now, v, sm['carControl'].orientationNED)
    if now - taken < PERIOD - STEP/2 or not (client.is_connected() or client.connect(False)):
      continue
    buf = client.recv(20)
    if buf is None:
      continue
    frame, capture = int(client.frame_id), int(client.timestamp_sof)
    if not 0 <= time.monotonic() - capture*1e-9 <= FRAME_AGE:
      continue
    image = picture(buf)
    if int(buf.frame_id) != frame:  # overwritten while it was copied
      continue
    taken = now
    scores = watcher.see(capture*1e-9, v, image, float(sm['narrowRoadCameraState'].exposureValPercent))
    msg = messaging.new_message('oniqGarage', valid=True)
    msg.oniqGarage = {'inside': watcher.place.inside, 'captureNs': capture, 'scores': [float(s) for s in scores], 'entitled': watcher.place.entitled}
    pm.send('oniqGarage', msg)


def main():
  run()


if __name__ == '__main__':
  main()
