#!/usr/bin/env python3
"""placed: where the car is (CAN 0x374), and how it came through each crossing. A log only: nothing steers by it.

Publishes oniqPlace, one message per position sample (1 Hz) and one per finished crossing. It is the one reader of the
car's position: whoever wants a place memory (the speed bumps too) subscribes to oniqPlace, or uses position.py and
memory.py. Runs on the Ioniq 9 unless Params OniqPlaceLog is 0.

The position is private. oniqPlace goes to the rlog only (services.py gives it no qlog share, so the hotspot sender
never has it), and the app bridge does not subscribe to it. The rlog already held the raw frame.

msgq gives a message 25 readers and evicts all of them for one too many. carState, carControl and modelV2 are the
crowded ones, so this reads drivingModelData (the same lines), deviceMotion, radarState and selfdriveState.
"""
import math
import time

from openpilot.cereal import messaging
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.can_table import CanTable
from openpilot.oniq.place.crossing import Crossing, CrossingWatch, Frame
from openpilot.oniq.place.memory import Memory, Place
from openpilot.oniq.place.position import ADDRESS, BUS, Point, VehiclePosition

SERVICE = "oniqPlace"
VERSION = 1
SERVICES = ["drivingModelData", "deviceMotion", "radarState", "selfdriveState"]
FRESH_NS = 250_000_000
RADAR_TO_CAMERA = 1.52  # m, radard.py RADAR_TO_CAMERA
LANE_CHANGE_OFF = "off"


class PlaceLog:
  """The daemon without its sockets, so a log can be played through it."""

  def __init__(self, memory: Memory | None) -> None:
    self.memory = memory       # None: unreadable, nothing is remembered and nothing is overwritten
    self.position = VehiclePosition()
    self.crossings = CrossingWatch()
    self.odometer = 0.0
    self.last_ns: int | None = None
    self.speed = math.nan
    self.start: tuple[Point, float] | None = None
    self.known: Place | None = None

  def can(self, batches) -> bool:
    """`can` messages, oldest first. True when a new position came in."""
    new = False
    for batch in batches:
      for frame in batch.can:
        if frame.address == ADDRESS and frame.src == BUS:
          new |= self.position.feed(bytes(frame.dat), batch.logMonoTime, self.speed)
    return new

  def drive(self, now_ns: int, speed: float) -> None:
    dt = (now_ns - self.last_ns) * 1e-9 if self.last_ns is not None else 0.0
    if math.isfinite(speed) and 0 <= dt <= 1.0:
      self.odometer += abs(speed) * dt
    self.last_ns, self.speed = now_ns, speed
    self.position.drive(now_ns, speed)

  def frame(self, f: Frame) -> "tuple[Crossing, tuple[Point, float] | None, Place | None] | None":
    """One model frame. At the end of a crossing: the crossing, where it began, and what the memory held before it."""
    out = self.crossings.step(f)
    if out == "start":
      self.start = self.position.ahead(int(f.t * 1e9), f.v)
      self.known = self.memory.find(*self.start) if self.memory is not None and self.start is not None else None
      if self.known is not None:
        self.known = Place(**vars(self.known))   # as it was: note() changes the entry
      return None
    if not isinstance(out, Crossing):
      return None
    if self.memory is not None and self.start is not None and self.memory.note(*self.start, out.outcome, out.side):
      self.memory.save()
    return out, self.start, self.known


def to_frame(sm, now_ns: int) -> Frame:
  """The newest messages as one Frame. A stale one reads as nan (no crossing) or as "openpilot is off"."""
  def fresh(name: str) -> bool:
    return bool(sm.seen[name] and sm.valid[name] and 0 <= now_ns - sm.logMonoTime[name] <= FRESH_NS)
  model, motion, state = sm["drivingModelData"], sm["deviceMotion"], sm["selfdriveState"]
  lines, moving = model.laneLineMeta, fresh("deviceMotion")
  blinker = 0
  if str(model.meta.laneChangeState) != LANE_CHANGE_OFF:
    blinker = {"left": -1, "right": 1}.get(str(model.meta.laneChangeDirection), 0)
  lead = None
  if fresh("radarState"):
    one = sm["radarState"].leadOne
    if one.present:
      lead = (one.dRel + RADAR_TO_CAMERA, -one.yRel)
  on = fresh("selfdriveState")
  return Frame(now_ns * 1e-9, motion.velocityDevice.x if moving else math.nan, motion.angularVelocityDevice.z if moving else math.nan,
               on and state.active, blinker, on and str(state.state) == "overriding",
               lines.leftY, lines.rightY, lines.leftProb, lines.rightProb, lead)


def build(log: PlaceLog, now_ns: int, done=None):
  event = messaging.new_message(SERVICE, valid=True)
  msg = getattr(event, SERVICE)
  fix = log.position.fix(now_ns)
  msg.version, msg.ts, msg.odometer = VERSION, now_ns, log.odometer
  msg.available, msg.valid, msg.sampleNs, msg.sinceSample = fix.available, fix.valid, fix.sample_ns, fix.since_m
  if fix.point is not None:
    msg.latitude, msg.longitude = fix.point
  if fix.heading is not None:
    msg.headingKnown, msg.heading = True, fix.heading
  if done is None:
    return event
  crossing, start, known = done
  c = msg.init("crossing")
  c.startNs, c.length, c.duration = int(crossing.start * 1e9), crossing.length, crossing.duration
  c.outcome, c.side, c.blinker, c.override = crossing.outcome, crossing.side, crossing.blinker, crossing.override
  c.offset, c.width = crossing.offset, crossing.width
  c.leadKnown = crossing.lead_offset is not None
  c.leadOffset = crossing.lead_offset if crossing.lead_offset is not None else 0.0
  if start is not None:
    c.placed = True
    (c.latitude, c.longitude), c.heading = start
  if known is not None:
    c.wouldAsk, c.badBefore, c.goodBefore = known.side, known.bad, known.good
  return event


def read_memory() -> Memory | None:
  memory = Memory()
  try:
    memory.load()
    return memory
  except Exception:
    cloudlog.exception("placed: place memory unreadable, left as it is; not remembering this drive")
    return None


def main() -> None:
  try:
    sm = messaging.SubMaster(SERVICES, poll="drivingModelData")
    can = messaging.sub_sock("can", timeout=0)
    pm = messaging.PubMaster([SERVICE])
    log, table = PlaceLog(read_memory()), CanTable([ADDRESS])
  except Exception:
    cloudlog.exception("placed: setup failed, idling")
    while True:   # rather than exit into the manager's restarts, each of which takes msgq reader slots
      time.sleep(60)

  errors = 0
  while True:
    try:
      sm.update(100)
      if sm.updated["deviceMotion"]:
        motion = sm["deviceMotion"]
        log.drive(sm.logMonoTime["deviceMotion"], motion.velocityDevice.x if sm.valid["deviceMotion"] else math.nan)
      new = log.can(table.read(raw) for raw in messaging.drain_sock_raw(can))
      if new:
        pm.send(SERVICE, build(log, time.monotonic_ns()))
      if sm.updated["drivingModelData"]:
        done = log.frame(to_frame(sm, sm.logMonoTime["drivingModelData"]))
        if done is not None:
          pm.send(SERVICE, build(log, time.monotonic_ns(), done))
    except Exception:
      errors += 1
      if errors <= 10 or errors % 1000 == 0:
        cloudlog.exception("placed: tick failed")
      time.sleep(0.05)


if __name__ == "__main__":
  main()
