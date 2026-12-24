"""Lower-only speed limit inside a car park: 20 km/h, and down to 12 km/h by the foot of a down ramp.

One more candidate for the planner's min(): it never raises the plan, never asks for a stop and never brakes harder than MAX_DECEL.
garaged says whether the car is in a car park (place.py); without a fresh answer, with a foot on a pedal or at rest there is no limit."""
import math
import time

PARAM = "OniqGarageSpeed"
SERVICE = "oniqGarage"

LIMIT = 20/3.6
FOOT = 12/3.6  # the driver's own speed at the foot of these ramps, 12-14 km/h, and 10-11 just after it
DOWN_IN = 15.  # m of ramp over which the limit goes from LIMIT to FOOT; the shortest ramps here are about 19 m
SLOPE = 4.  # deg, down
AFTER = 5.  # m past the foot before the limit goes back up: the whole car is over it then
MAX_DECEL = 1.0
JERK = .6
GAIN = .6
CRAWL = 5/3.6  # below this there is no limit, only the letting go of one: far below LIMIT it is no reason to brake or to start late
CRAWL_JERK = 1.5  # m/s3, letting go there; the planner's own cruise jerk is 1.54-1.6 at these speeds
MAX_AGE = 2.5  # s since the picture of the last answer; it comes once a second


class RampLimit:
  """The limit for this spot: LIMIT on the level, lower the further down a ramp."""
  def __init__(self):
    self.down, self.flat = 0., AFTER

  def update(self, v, pitch, dt):
    step = max(0., v)*dt
    if pitch < -SLOPE:
      self.down, self.flat = self.down + step, 0.
    else:
      self.flat += step
      if self.flat >= AFTER:
        self.down = 0.
    return LIMIT - (LIMIT - FOOT)*min(1., self.down/DOWN_IN)


def wanted(limit, v):
  """The accel toward the limit."""
  return (limit - v)*GAIN if v < limit else -min(MAX_DECEL, (v - limit)*GAIN)


class PlaceLimit:
  """The accel cap toward a limit that holds in one kind of place. Also used by oniq/alley."""
  def __init__(self, enabled=True):
    self.enabled = enabled  # may change while driving
    self.cap = None

  def toward(self, limit, sm, v, previous, dt, reset):
    """This frame's cap, or None. limit: None outside such a place."""
    cc, cs = sm["carControl"], sm["carState"]
    if reset or cs.standstill or cs.gasPressed or cs.brakePressed or not cc.longActive:
      self.cap = None
      return None
    # a late message only lets go, evenly; dropping the limit at once would be a step in the plan
    active = limit is not None and self.enabled and v >= CRAWL and sm.all_checks(["carControl", "carState"])
    return self.step(self.wanted(limit, v) if active else None, previous, dt, CRAWL_JERK if v < CRAWL else JERK)

  def wanted(self, limit, v):
    return wanted(limit, v)

  def step(self, goal, previous, dt, let_go):
    """Toward the goal at JERK. Without one: let go at let_go, but only if this limit was the plan's accel in the last frame."""
    if goal is None:
      self.cap = self.cap + let_go*dt if self.cap is not None and previous >= self.cap - 1e-5 and self.cap < 2. else None
    else:
      change = JERK*dt
      start = max(previous, goal)  # a new limit above the plan does not hold it back
      if self.cap is not None:
        # another candidate brakes harder: follow it, so that taking over from it is no step
        start = min(self.cap, start)
      self.cap = max(-MAX_DECEL, start - change, min(goal, start + change))
    return self.cap


class GarageSpeed(PlaceLimit):
  def __init__(self, sm, enabled=True):
    super().__init__(enabled)
    self.sm = sm
    self.ramp = RampLimit()

  @classmethod
  def create(cls, CP, settings):
    """None where it can never act. settings: the values plannerd follows while driving, None outside plannerd."""
    if settings is None or not CP.openpilotLongitudinalControl or getattr(CP, "carFingerprint", "") != "HYUNDAI_IONIQ_9":
      return None
    from openpilot.cereal import messaging
    return cls(messaging.SubMaster([SERVICE]), settings[PARAM])

  def inside(self, now):
    self.sm.update(0)
    if not self.sm.valid[SERVICE]:
      return False
    place = self.sm[SERVICE]
    return place.inside and 0 <= now - place.captureNs*1e-9 <= MAX_AGE

  def update(self, sm, v, previous, dt, reset):
    """This frame's accel limit, or None. previous: the plan's accel of the last frame."""
    if not self.enabled and self.cap is None:
      return None
    cc = sm["carControl"]
    pitch = math.degrees(cc.orientationNED[1]) if len(cc.orientationNED) == 3 else 0.
    limit = self.ramp.update(v, pitch, dt)
    return self.toward(limit if self.inside(time.monotonic()) else None, sm, v, previous, dt, reset)
