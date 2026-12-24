"""Where the car is (CAN 0x374), and how it came through each crossing: also the lane it entered in and signs of the lane
it came out in (lane.py), to count wrong ones. A log only: nothing steers by it.

Publishes oniqPlace, one message per position sample (1 Hz) and one per finished crossing. It is the one reader of the
car's position: whoever wants a place memory (the speed bumps too) subscribes to oniqPlace, or uses position.py. Ioniq 9
only, while lanecenterd runs (Params LaneCenterShadow), unless Params OniqPlaceLog is 0.

It has no process of its own: lanecenterd calls Recorder.tick() for each modelV2 and hands over the 0x374 and
0x362 frames it read, so the only new subscription is radarState. Each msgq subscriber is signalled on every message, which on the
Comma is the scarce thing. Recorder.tick() never raises: the first fault is logged and ends the place log for this
drive, lanecenterd goes on.

The position is private. oniqPlace goes to the rlog only (services.py gives it no qlog share, so the hotspot sender
never has it), and the app bridge does not subscribe to it. The rlog already held the raw frame.
"""
import math
from collections.abc import Iterable

from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.place.crossing import LEFT, MAX_STEP_S, NONE, RIGHT, Crossing, CrossingWatch, Frame
from openpilot.oniq.place.lane import PAINT_ADDRESS, PAINT_BUS, LaneLog, Lanes, View
from openpilot.oniq.place.position import ADDRESS, BUS, Point, VehiclePosition

SERVICE = "oniqPlace"
EXTRA_INPUT = "radarState"   # what lanecenterd does not read for itself
PARAM_ON = "OniqPlaceLog"
CAR = "HYUNDAI_IONIQ_9"
VERSION = 2
ADDRESSES = (ADDRESS, PAINT_ADDRESS)   # what lanecenterd picks out of `can` for this log
NEAR_NS = 250_000_000   # an input this far from the model frame counts, before or after: it is read after the model's stamp
CRAWL = 0.35            # m/s, controlsd.py's 0.3 with room for the sample it used being another one
RADAR_TO_CAMERA = 1.52  # m, radard.py RADAR_TO_CAMERA


class PlaceLog:
  """Position and crossings together, without messages, so a log can be played through it."""

  def __init__(self) -> None:
    self.position = VehiclePosition()
    self.crossings = CrossingWatch()
    self.lanes = LaneLog()
    self.last_t: float | None = None   # of the last whole frame
    self.odometer = 0.0
    self.last_ns: int | None = None
    self.speed = math.nan
    self.start: tuple[Point, float] | None = None

  def can(self, batches) -> bool:
    """`can` messages, oldest first. True when a new position came in."""
    new = False
    for batch in batches:
      for frame in batch.can:
        if frame.address == ADDRESS and frame.src == BUS:
          new |= self.position.feed(bytes(frame.dat), batch.logMonoTime, self.speed)
        elif frame.address == PAINT_ADDRESS and frame.src == PAINT_BUS:
          self.lanes.paint(batch.logMonoTime * 1e-9, bytes(frame.dat))
    return new

  def drive(self, now_ns: int, speed: float) -> None:
    dt = (now_ns - self.last_ns) * 1e-9 if self.last_ns is not None else 0.0
    if math.isfinite(speed) and 0 <= dt <= 1.0:
      self.odometer += abs(speed) * dt
    self.last_ns, self.speed = now_ns, speed
    self.position.drive(now_ns, speed)

  def frame(self, f: Frame) -> "tuple[Crossing, tuple[Point, float] | None, Lanes] | None":
    """One model frame. At the end of a crossing: the crossing, where it began and its lanes."""
    out = self.crossings.step(f)
    dt = f.t - self.last_t if self.last_t is not None else 0.0
    if not f.finite or not 0 <= dt <= MAX_STEP_S:
      self.lanes.reset()
    if f.finite:
      self.lanes.drive(f.t, dt if 0 <= dt <= MAX_STEP_S else 0.0, f.v, f.yaw_rate, f.left, f.right, max(f.left_prob, f.right_prob), f.view)
    self.last_t = f.t if f.finite else None
    if out == "start":
      self.start = self.position.ahead(int(f.t * 1e9), f.v)
      self.lanes.begin(f.t)
    return (out, self.start, self.lanes.finish(out.end)) if isinstance(out, Crossing) else None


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
               model.laneLineProbs[1], model.laneLineProbs[2], lead, to_view(model))


def to_view(model) -> View | None:
  if len(model.roadEdges) < 1 or len(model.roadEdgeStds) < 1:
    return None
  path, edge = model.position, model.roadEdges[0]
  return View(list(path.x), list(path.y), list(edge.x), list(edge.y), model.roadEdgeStds[0])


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
  crossing, start, lanes = done
  c = msg.init("crossing")
  c.startNs, c.length, c.duration = int(crossing.start * 1e9), crossing.length, crossing.duration
  c.outcome, c.nearestSide, c.blinker, c.override = crossing.outcome, crossing.nearest_side, crossing.blinker, crossing.override
  c.offset, c.width = crossing.offset, crossing.width
  c.leadKnown = crossing.lead_offset is not None
  c.leadOffset = crossing.lead_offset if crossing.lead_offset is not None else 0.0
  c.entryLane, c.entryLaneAtLeast, c.leftYellow = lanes.lane, lanes.at_least, lanes.left_yellow
  c.leftSureCount, c.leftYellowCount = lanes.left_sure, lanes.left_yellow_n
  c.exitFromLeftEdge, c.exitEdgeStd = [d for d, _ in lanes.exit], [std for _, std in lanes.exit]
  if start is not None:
    c.placed = True
    (c.latitude, c.longitude), c.heading = start
  return event


def is_our_car(params) -> bool:
  raw = params.get("CarParams")   # there before the first modelV2: modeld waits for it
  return raw is not None and messaging.log_from_bytes(raw, car.CarParams).carFingerprint == CAR


class Recorder:
  """What lanecenterd holds. Setup happens at the first tick, when the car is known."""

  def __init__(self, pm, params) -> None:
    self.pm, self.params = pm, params
    self.log: PlaceLog | None = None
    self.off = False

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
      self.log = PlaceLog()
    now_ns = sm.logMonoTime["modelV2"]
    self.log.drive(now_ns, forward_speed(sm, now_ns))
    if self.log.can(batches):
      self.pm.send(SERVICE, build(self.log, now_ns))
    done = self.log.frame(to_frame(sm, now_ns))
    if done is not None:
      self.pm.send(SERVICE, build(self.log, now_ns, done))
