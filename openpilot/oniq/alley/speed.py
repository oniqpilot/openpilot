"""Lower-only speed limit in an alley: 20 km/h, and no quick speeding up.

The driver on 2026-12-24: slower in alleys. By hand they drive 16 km/h there (median, 19 in the upper quarter) and speed up at 1.1 m/s2 at most.
An alley is what the model sees as a narrow way without painted lanes beside ours. The stock navigation is no help: it has no road class
here and goes on showing the limit of the big road next to the alley. A steep narrow way down counts too: the ramp of a car park,
which oniq/garage often knows only at its foot.

One more candidate for the planner's min(), with the same steps as the car park limit."""
import math

from openpilot.oniq.garage.speed import LIMIT, PlaceLimit

PARAM = "OniqAlleySpeed"

MAX_ACCEL = 1.0
OVERRIDE = LIMIT + 1.  # m/s; with the accelerator above this the driver wants to go faster than the limit
AHEAD = 7  # index into the model's x, 9.2 m ahead
OVER = 10.  # m driven over which everything below is averaged, and that it takes after a start before anything counts
NARROW, WIDE = 6.5, 7.5  # m between the road edges: to begin, to end
ONE_SIDE = 5.  # m to one edge; further, there is a lane beside ours, whatever the other side says
BESIDE_IN, BESIDE_OUT = .1, .3  # probability of a line beyond our own two
LANE_IN, LANE_OUT = .5, .7  # probability of both our own lines: a painted lane between kerbs is a road
MIN_WAY = 15.  # m of it before it counts
SLOW, FAST = 30/3.6, 45/3.6  # m/s; nothing begins above SLOW, nothing holds above FAST
STEEP, SLOPE = 6., 4.  # deg down: to begin, to end
STEEP_WAY = 2.  # m
STEEP_WIDTH, STEEP_WIDE = 10., 11.  # m, to begin, to end; car park ramps stay under 9.8, the public roads this steep are wider
AFTER = 5.  # m past a slope


class Alley:
  def __init__(self):
    self.reset()

  def reset(self):
    self.width = self.beside = self.lane = 0.  # nothing known: only `seen` tells whether they mean anything
    self.seen = self.way = self.down = 0.
    self.level = AFTER
    self.narrow = self.ramp = False

  @property
  def inside(self):
    return self.narrow or self.ramp

  def update(self, v, pitch, model, dt):
    """Every model frame. pitch in degrees, up positive."""
    step = max(0., v)*dt
    if len(model.roadEdges) != 2 or len(model.laneLineProbs) != 4 or any(len(e.y) <= AHEAD for e in model.roadEdges):
      self.reset()
      return
    left, right = -model.roadEdges[0].y[AHEAD], model.roadEdges[1].y[AHEAD]
    width = min(15., max(0., left + right))
    if max(left, right) > ONE_SIDE:
      width = max(9., width)
    p = model.laneLineProbs
    self.seen += step
    if self.seen == 0.:
      return
    k = max(1 - math.exp(-step/OVER), step/self.seen)  # a plain mean at first, so that no made-up starting value is left in it
    self.width += (width - self.width)*k
    self.beside += (max(p[0], p[3]) - self.beside)*k
    self.lane += (min(p[1], p[2]) - self.lane)*k

    unpainted = self.beside < BESIDE_OUT and self.lane < LANE_OUT
    if self.narrow:
      self.narrow = self.width < WIDE and unpainted and v < FAST
    else:
      self.way = self.way + step if self.width < NARROW and self.beside < BESIDE_IN and self.lane < LANE_IN and v < SLOW else 0.
      self.narrow = self.way >= MIN_WAY
    if self.narrow:
      self.way = 0.

    self.down = self.down + step if pitch < -STEEP and self.width < STEEP_WIDTH and self.seen >= OVER else 0.
    self.level = 0. if pitch < -SLOPE else self.level + step
    self.ramp = (self.ramp or self.down >= STEEP_WAY) and self.width < STEEP_WIDE and unpainted and self.level < AFTER and v < FAST


class AlleySpeed(PlaceLimit):
  def __init__(self, enabled=True):
    super().__init__(enabled)
    self.alley = Alley()
    self.overridden = False  # until the end of this alley

  @classmethod
  def create(cls, CP, settings):
    """None where it can never act. settings: the values plannerd follows while driving, None outside plannerd."""
    if settings is None or not CP.openpilotLongitudinalControl or getattr(CP, "carFingerprint", "") != "HYUNDAI_IONIQ_9":
      return None
    return cls(settings[PARAM])

  def wanted(self, limit, v):
    return min(MAX_ACCEL, super().wanted(limit, v))

  def update(self, sm, v, previous, dt, reset):
    """This frame's accel limit, or None. previous: the plan's accel of the last frame."""
    if not self.enabled and self.cap is None:
      self.alley.reset()
      return None
    ned = sm["carControl"].orientationNED
    self.alley.update(v, math.degrees(ned[1]) if len(ned) == 3 else 0., sm["modelV2"], dt)
    if not self.alley.inside:
      self.overridden = False
    elif sm["carState"].gasPressed and v > OVERRIDE and sm["carControl"].enabled:  # longActive is off under the pedal
      self.overridden = True
    limit = LIMIT if self.alley.inside and not self.overridden else None
    return self.toward(limit, sm, v, previous, dt, reset)
