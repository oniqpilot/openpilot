"""Where the car is (CAN 0x374), and how it came through each crossing. A log only: nothing steers by it.

Publishes oniqPlace, one message per position sample (1 Hz) and one per finished crossing. It is the one reader of the
car's position: whoever wants a place memory (the speed bumps too) subscribes to oniqPlace, or uses position.py and
memory.py. Ioniq 9 only, unless Params OniqPlaceLog is 0.

It has no process of its own: lanecenterd calls Recorder.tick() for each modelV2 and hands over the 0x374 frames it
read, so the only new subscription is radarState. Each msgq subscriber is signalled on every message, which on the
Comma is the scarce thing. Recorder.tick() never raises: the first fault is logged and ends the place log for this
drive, lanecenterd goes on.

The position is private. oniqPlace goes to the rlog only (services.py gives it no qlog share, so the hotspot sender
never has it), and the app bridge does not subscribe to it. The rlog already held the raw frame.
"""
import math
import threading
from collections.abc import Iterable

from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.place.crossing import LEFT, NONE, RIGHT, Crossing, CrossingWatch, Frame
from openpilot.oniq.place.memory import Memory, Place
from openpilot.oniq.place.position import ADDRESS, BUS, Point, VehiclePosition

SERVICE = "oniqPlace"
EXTRA_INPUT = "radarState"   # what lanecenterd does not read for itself
PARAM_ON = "OniqPlaceLog"
CAR = "HYUNDAI_IONIQ_9"
VERSION = 1
NEAR_NS = 250_000_000   # an input this far from the model frame counts, before or after: it is read after the model's stamp
CRAWL = 0.35            # m/s, controlsd.py's 0.3 with room for the sample it used being another one
RADAR_TO_CAMERA = 1.52  # m, radard.py RADAR_TO_CAMERA


class PlaceLog:
  """Position, crossings and memory together, without messages or disk, so a log can be played through it."""

  def __init__(self, memory: Memory | None) -> None:
    self.memory = memory       # None: unreadable, nothing is remembered and nothing is overwritten
    self.position = VehiclePosition()
    self.crossings = CrossingWatch()
    self.odometer = 0.0
    self.last_ns: int | None = None
    self.speed = math.nan
    self.start: tuple[Point, float] | None = None
    self.known: Place | None = None
    self.changed = False       # the memory has something that is not on disk yet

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
      self.changed = True
    return out, self.start, self.known


def fresh(sm, name: str, now_ns: int) -> bool:
  return bool(sm.recv_frame[name] > 0 and sm.valid[name] and abs(now_ns - sm.logMonoTime[name]) <= NEAR_NS)


def forward_speed(sm, now_ns: int) -> float:
  if not fresh(sm, "carState", now_ns):
    return math.nan
  cs = sm["carState"]
  return -cs.vEgo if cs.gearShifter == car.CarState.GearShifter.reverse else cs.vEgo


def to_frame(sm, now_ns: int) -> Frame:
  """The newest messages as one Frame. now_ns is the modelV2 stamp. Without a good model, carState or carControl it is
  not finite, which drops a crossing rather than judging it."""
  t, nan = now_ns * 1e-9, math.nan
  nothing = Frame(t, nan, nan, False, NONE, False, nan, nan, nan, nan)
  model = sm["modelV2"]
  if not (sm.valid["modelV2"] and fresh(sm, "carState", now_ns) and fresh(sm, "carControl", now_ns)):
    return nothing
  if len(model.laneLines) < 3 or len(model.laneLineProbs) < 3 or not len(model.laneLines[1].y) or not len(model.laneLines[2].y):
    return nothing
  cs, cc = sm["carState"], sm["carControl"]
  yaw_rate = cc.angularVelocity[2] if len(cc.angularVelocity) == 3 else nan
  # controlsd drops latActive while the car stands, from CRAWL down and before carState says standstill
  active = cc.latActive or (cc.enabled and (cs.standstill or abs(cs.vEgo) <= CRAWL))
  # the lamp, not the lane-change state: that one is off below 32 km/h whatever the driver signals. Hazards are no side
  blinker = NONE if cs.leftBlinker == cs.rightBlinker else LEFT if cs.leftBlinker else RIGHT
  lead = None
  if fresh(sm, EXTRA_INPUT, now_ns):
    one = sm[EXTRA_INPUT].leadOne
    if one.present:
      lead = (one.dRel + RADAR_TO_CAMERA, -one.yRel)
  return Frame(t, forward_speed(sm, now_ns), yaw_rate, active, blinker, cs.steeringPressed, model.laneLines[1].y[0], model.laneLines[2].y[0],
               model.laneLineProbs[1], model.laneLineProbs[2], lead)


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


def read_memory(memory: Memory) -> Memory | None:
  try:
    memory.load()
    return memory
  except Exception:
    cloudlog.exception("place log: memory unreadable, left as it is; not remembering this drive")
    return None


def is_our_car(params) -> bool:
  raw = params.get("CarParams")   # there before the first modelV2: modeld waits for it
  return raw is not None and messaging.log_from_bytes(raw, car.CarParams).carFingerprint == CAR


class Recorder:
  """What lanecenterd holds. Setup happens at the first tick, when the car is known."""

  def __init__(self, pm, params, memory: Memory | None = None) -> None:
    self.pm, self.params, self.memory = pm, params, memory
    self.log: PlaceLog | None = None
    self.off = False
    self.save_failed = False
    self.writer: threading.Thread | None = None

  def tick(self, sm, batches: Iterable) -> None:
    """One modelV2 frame and the `can` messages read with it. Never raises an Exception."""
    if self.off:
      return
    try:
      self._tick(sm, batches)
    except Exception:
      self.off = True
      cloudlog.exception("place log: failed, off for this drive")

  def _tick(self, sm, batches: Iterable) -> None:
    if self.log is None:
      if not self.params.get_bool(PARAM_ON) or not is_our_car(self.params):
        self.off = True
        return
      self.log = PlaceLog(read_memory(self.memory if self.memory is not None else Memory()))
    now_ns = sm.logMonoTime["modelV2"]
    self.log.drive(now_ns, forward_speed(sm, now_ns))
    if self.log.can(batches):
      self.pm.send(SERVICE, build(self.log, now_ns))
    done = self.log.frame(to_frame(sm, now_ns))
    if done is not None:
      self.pm.send(SERVICE, build(self.log, now_ns, done))
    self._save()

  def _save(self) -> None:
    """On a thread: lanecenterd's 20 Hz loop does not wait for the disk. A busy one is tried again at the next frame."""
    assert self.log is not None
    if self.log.memory is None or not self.log.changed or self.save_failed or (self.writer is not None and self.writer.is_alive()):
      return
    self.log.changed = False
    self.writer = threading.Thread(target=self._write, args=(self.log.memory, self.log.memory.text()), name="place-memory", daemon=True)
    self.writer.start()

  def _write(self, memory: Memory, text: str) -> None:
    try:
      memory.write(text)
    except Exception:
      self.save_failed = True   # crossings are still logged, and remembered until the car is switched off
      cloudlog.exception("place log: memory not saved, no more tries this drive")
