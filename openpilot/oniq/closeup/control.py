"""Close up behind a standing car (param OniqCloseUp, experimental; its default is in params_keys.h).

openpilot stops 4 to 6 m behind. This rolls the remaining distance at CRAWL_SPEED and stops about TARGET metres behind. If it can, it takes
over while openpilot still rolls to its stop, so that the car stops only once (takes_over); else it starts after the car has rested.
While it rolls, its request replaces the plan's. The planner's own state never sees it, so letting go gives back exactly the plan
openpilot had.

It starts only when radar and the driving model agree on a standing lead, the way there is nearly straight and the camera has seen the
space in between empty (view.py, watcher.py). It ends at once on a pedal, on anything nearer in radar, model or camera, when openpilot
itself would brake hard, and when an input stops coming. Whenever the newest picture is older than VIEW_AGE or a result never arrived, it
slows to a stop, and it goes on only with the same proof from the camera as at the start; without that for MISSING_TIME it ends.
When the brake lets go the car jumps: it gains 0.7-1.0 m/s^2 whatever little is asked, and the wheels report nothing before about 0.3 m/s,
0.4 s later (31 recorded starts). So the acceleration sensor supplies the speed until the wheels do (rolling), and the request is taken
back as soon as the car moves. If the wheels stay silent it gives up; it never asks for more to get the car going.
Setting off, pausing and arriving change the brake at JERK, so that they feel like the driver's own stops. A hazard gets its brake at once.
After it ends it does not start again until openpilot has driven the car to another stop. Only when it had arrived, or ended because the car
ahead left, is it enough that the car ahead rolls on and stands again. A car that left must be the same one, in sight all the way.
The model often reads a car 8 to 14 m ahead 1 to 1.6 m too near while we stand. Where it and radar measured this same car alike from near,
radar is on the car's back and not on an axle. From then on a start may do with a model that reads it short, as long as that shows
KNOWN_FROM free in front of us. Should it stray past its limit little by little on that way, the car stops there as at an arrival.

The camera can miss people and two-wheelers, and below the bonnet line it sees nothing. The low speed is what leaves the driver time:
at 0.33 m/s, someone 1 m in front of the bumper leaves about 2.5 s to brake."""
from dataclasses import dataclass
from enum import StrEnum
import math
from statistics import median
import time

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState

PARAM = "OniqCloseUp"
SERVICE = "oniqGapView"
MOTION = "deviceMotion"

TARGET = 3.1  # m, radar distance at rest; the screen shows 3
MIN_START, MAX_START = 3.9, 14.0  # m; nearer is not worth moving, farther is too long a crawl
CRAWL_SPEED = 0.33  # m/s, held against what the car adds. 1.0.27 asked for 0.3 and rolled at 0.35-0.45
APPROACH_DECEL = 0.15  # m/s^2 of the speed profile toward the target
ACCEL_MAX, ACCEL_MIN = 0.25, -0.5  # m/s^2 while following that profile
JERK = 0.4  # m/s^3, of setting off, pausing, going on and arriving; the driver's own gentle stops peak at 0.37
GAIN = 1.5  # 1/s
SET_OFF = 0.2  # m/s^2 asked for until the car moves; at JERK that is what it was asked in the three starts of 2026-12-24
MOVES = 0.2  # m/s^2 of the sensor that mean the car moves; at rest it wobbles by up to 0.07
WHEELS = 0.05  # m/s; below this the wheels report nothing
WHEEL_TIME = 0.3  # s in which the speed goes over from the sensor to the wheels
QUIET_TIME = 1.0  # s of silent wheels under the brake: it stands. After a set-off they are silent for 0.5 s at most
SILENT_TIME = 2.0  # s of rolling, or trying to, without the wheels: give up
RESPONSE = 0.3  # s the car answers later than asked
CREEP_MAX, CREEP_TIME = 0.9, 0.3  # m/s^2 the car adds to a request by itself (Ioniq 9 0.12-0.22, more downhill), s to measure it
NEAREST, ROLL_TIME = 2.8, 1.5  # m of radar distance a gentle stop may end at; m it rolls per m/s, measured 1.1-1.5 with that creep
LONG_STOP, FIRMER = 2.5, 0.1  # s of a pause after which the brake grows, m/s^3, should the car still roll
STOP_SPEED = 0.3  # m/s; the planner's own limit for asking for a stop
COAST = 0.25  # m the car still rolls after the stop request at STOP_SPEED

APPROACH = 1.5  # m/s; from here on it watches the stop, as the watcher does
TAKE_OVER_GAP = 7.5  # m. A stop farther away may be one at a line; openpilot finishes that one
ROLLS_ON = 0.15  # m/s
REST_TIME = 1.0  # s both cars stand before it may start from rest; when it takes over, the car ahead
OWN_STOP = 0.5  # m openpilot must have driven to this stop, so that engaging at rest does not start it
LEAD_ROLLED = 1.0  # m; or the car ahead must have rolled on this far since the last closing step
SAME_SIDE = 0.8  # m a car that left may stand to the side of where it was; more: it turned off, or radar shows another one
LEAD_STILL, CAMERA_STILL = 0.2, 0.5  # m/s
LEAD_LEAVES = 0.4  # m/s; back to openpilot, which follows it
CAMERA_PROB = 0.8
CAMERA_SHORT = 1.0  # m the driving model may see the lead nearer than radar (radar can sit on a truck's axle); more: do not start
KNOWN_NEAR, KNOWN_FAR = 3.0, 8.0  # m of radar distance in which the two must agree for KNOWN_TIME, so that the car is known
KNOWN_TIME = 1.0  # s, at any speed; if radar follows the car longer in that distance, in half of all that time
KNOWN_FROM = 5.0  # m; a car the model reads nearer than this must be as near in radar, known or not
KNOWN_SHORT = 1.0  # m more than another car that the model may read a known one short, at the start and on the way
DROP, DROP_TIME = 0.5, 1.0  # m below its own median of that many s: the model sees something new
SOFT_CREEP, SOFT_ROLL = 0.35, 0.1  # m/s^2 the car may add of itself (0.27 seen, 0.05 more on a 5 % downhill), m it may roll beyond ROLL_TIME; else firm
PAUSE_ROLL = 0.3  # m the same in a pause: with a sensor 0.1 m/s^2 off it rolls up to 0.2 m beyond, and still stops by itself
SOFT_FROM = 2.0  # m by the model; nearer than this its limit always brakes firmly. A soft stop takes 0.5 m
VIEWS = 3  # empty pictures in a row, to start and to go on after a pause
VIEW_AGE = 0.9  # s since the newest picture was taken
PROOF_AGE = 2*VIEW_AGE  # s since the oldest of those VIEWS pictures
MISSING_TIME = 5.0  # s of one pause

INPUTS = ('carControl', 'carState', 'controlsState', 'modelV2', 'radarState')
FRESH = 0.25  # s since each of them was made; a stopped sender leaves its last message looking valid
BEND = 0.4  # m our way may lead sideways up to the car ahead. The camera looks at a straight strip with 0.8 m to spare on each side
REAR_AXLE = 4.0  # m from the bumper; the way bends from there

NEARER = 0.4  # m radar may be short of the expected distance
CAMERA_NEARER = 1.6  # m the same for the driving model, whose distance wanders
MODEL_BRAKE = -1.2  # m/s^2; its ordinary request for the stop it already made is weaker
OWN_BRAKE = -1.0  # m/s^2 of openpilot's own request; while closing up it never went below -0.50 (14,699 recorded plans)
OVERSPEED = 0.75  # m/s
JUMPED = 0.55  # m/s; it set off harder than the request could catch, so it stops there
SPEED_UP = 0.1  # m/s it may gain where it took over at more than that
MAX_TIME = 60.0  # s; from the farthest start with pauses 31-38, on a 1 % climb up to 51
FIRM, SOFT = -1.5, -0.5  # m/s^2; ends
ARRIVE = -0.1  # m/s^2; where the car stands with nothing wrong. With the stop request the car layer keeps it light (oniq/long/smooth_stop.py)


class Phase(StrEnum):
  wait = "wait"  # for openpilot to stop behind a standing car
  crawl = "crawl"
  halt = "halt"  # stopping after an end, until the car rests


@dataclass(frozen=True)
class Plan:
  accel: float
  should_stop: bool


@dataclass(frozen=True)
class View:
  """The newest camera result that arrived."""
  taken: float  # s, monotonic clock, when the picture was taken
  count: int  # results so far, to tell a new one from an old one and to notice one that never arrived
  empty: bool


@dataclass(frozen=True)
class Motion:
  """What the acceleration sensor says, without gravity."""
  accel: float
  made: float  # s, monotonic clock


@dataclass(frozen=True)
class Scene:
  """What one planner frame knows about the space in front."""
  v: float  # m/s, CloseUp.rolling
  wheels: float
  a: float
  asked: float  # m/s^2, openpilot's own request. What BrakeFeedback adds to it is not in here: LongControl goes on adding that to ours
  stopping: bool  # the stop request is out: the brake closes and lets go only with a jump
  gap: float | None  # radar distance to the lead, None without a radar lead
  lead_v: float
  lead_y: float  # m to the side
  camera_gap: float | None  # the driving model's distance to the same car
  camera_v: float
  model_accel: float
  bend: float  # m our way goes sideways up to the lead, with the wheel as it is now
  fresh: bool  # every input is valid and of this moment
  view: View | None
  view_age: float  # s since the newest picture, inf without one


@dataclass
class Left:
  """The car whose leaving ended a closing step, in metres from where our crawl began."""
  place: float  # where it was then
  side: float


class CloseUp:
  def __init__(self, read_view=lambda: None, read_motion=lambda: None, clock=time.monotonic):
    self.read_view, self.read_motion, self.clock = read_view, read_motion, clock
    self.v, self.quiet = 0.0, 0.0  # m/s, rolling(), and s of silent wheels under the brake
    self.phase = Phase.wait
    self.driven = 0.0  # m driven by openpilot since the last end
    self.empty: list[float] = []  # when the last VIEWS empty pictures in a row were taken
    self.arrived_gap: float | None = None  # where the last closing step arrived, None after any other end
    self.left: Left | None = None  # None after any end but a leaving car, and once radar lost that car
    self.track: float | None = None  # m, the car radar follows, from where our crawl began; None once it may be another one
    self.side = 0.0  # m, that car
    self.near, self.alike = 0, 0  # frames near that car, and those in which the model and radar agreed
    self.count = -1
    self.travel = 0.0  # m since the last start, also while waiting
    self.new_stop()

  @classmethod
  def create(cls, CP) -> 'CloseUp | None':
    from opendbc.car.hyundai.values import CAR as HYUNDAI
    if not CP.openpilotLongitudinalControl or not Params().get_bool(PARAM) or CP.carFingerprint != HYUNDAI.HYUNDAI_IONIQ_9:
      return None
    return cls(view_reader(), motion_reader())

  def rolling(self, wheels: float, motion: Motion | None, dt: float) -> float:
    """m/s. The sensor carries the speed on while the wheels are silent, and the wheels correct it when they are not. Whether the car
    stands is for the wheels to say: under the brake they are believed after QUIET_TIME, whatever the sensor reads."""
    braking = self.phase == Phase.halt or (self.phase == Phase.crawl and self.pause > 0.0)
    self.quiet = self.quiet + dt if braking and wheels < WHEELS else 0.0
    if self.phase == Phase.wait or self.quiet > QUIET_TIME:
      self.v = wheels
      return self.v
    accel = motion.accel if motion is not None and self.clock() - motion.made <= FRESH else 0.0
    if self.v > 0.0 or wheels >= WHEELS or accel > MOVES:
      self.v = max(0.0, self.v + accel*dt)
    if wheels >= WHEELS or braking:  # silent wheels under the brake: it comes to rest
      self.v += (wheels - self.v)*min(1.0, dt/WHEEL_TIME)
    return self.v

  def look(self, s: Scene, dt: float):
    """Keeps when the empty pictures in a row were taken, and since when the car ahead has been where it is now, by our own odometer.
    Another car or another place makes the pictures from before worthless, at rest and on the way."""
    place = None if s.gap is None else s.gap + self.travel
    if place is None or self.place is None or abs(place - self.place) > NEARER:
      self.place, self.since = place, self.clock()
    self.follow(s, place, dt)
    if s.view is not None and s.view.count != self.count:
      row = self.empty if s.view.count == self.count + 1 else []  # a result that never arrived may have seen someone
      self.count = s.view.count
      self.empty = [*row, s.view.taken][-VIEWS:] if s.view.empty else []

  def follow(self, s: Scene, place: float | None, dt: float):
    """Whether radar still shows the car of the frame before, and what we know about that car."""
    same = place is not None and self.track is not None and abs(place - self.track - s.lead_v*dt) <= NEARER
    if not (same and s.fresh and abs(s.lead_y - self.side) <= SAME_SIDE):
      self.near = self.alike = 0
    if self.left is not None and not (same and abs(s.lead_y - self.left.side) <= SAME_SIDE):
      self.left = None
    self.track, self.side = place, s.lead_y
    # On the way nothing is added: it would judge by the very readings that this knowledge allows
    if self.phase == Phase.wait and s.gap is not None and KNOWN_NEAR <= s.gap <= KNOWN_FAR and s.camera_gap is not None:
      self.near += 1
      self.alike += s.camera_gap >= s.gap - CAMERA_SHORT
    self.known = self.near*dt > KNOWN_TIME and 2*self.alike >= self.near

  def reads_short(self, s: Scene, gap: float, short: float) -> bool:
    """Too near a reading of the driving model that is still about the car at gap, which is known."""
    return self.known and s.camera_gap is not None and s.camera_gap >= max(KNOWN_FROM, gap - short - KNOWN_SHORT)

  def strays(self, s: Scene, expected: float) -> bool:
    """A reading beyond the limit that got there little by little, about the known car: no reason for a firm brake."""
    least = max(SOFT_FROM, expected - CAMERA_NEARER - KNOWN_SHORT)
    # Once this soft stop has begun, rest_by watches it: as the car comes to rest the creep reads too high. A stop for another reason is no soft one
    slows = self.strayed or (self.phase == Phase.crawl and self.creep <= SOFT_CREEP)
    return (self.short and self.known and not self.dropped and slows
            and s.camera_gap is not None and s.camera_gap >= least)

  def watch_for_drop(self, s: Scene, expected: float, dt: float):
    """One sudden drop and the model's limit brakes firmly for the rest of the way."""
    if self.short and s.camera_gap is not None:
      self.readings = [*self.readings, s.camera_gap - expected][-round(DROP_TIME/dt):]
      self.dropped |= self.readings[-1] < median(self.readings) - DROP

  def proven(self, s: Scene) -> bool:
    """The last VIEWS pictures are all empty, all recent, and all of the present place of the car ahead."""
    return len(self.empty) == VIEWS and s.view_age <= VIEW_AGE and self.clock() - self.empty[0] <= PROOF_AGE and self.empty[0] >= self.since

  def new_stop(self):
    self.place: float | None = None  # m, the car ahead, from where our crawl began
    self.since = math.inf  # clock, it at that place and we near our stop
    self.rested = 0.0  # s at rest

  def update(self, sm, dt: float, reset: bool, fcw: bool, own: float, busy: bool = False) -> Plan | None:
    """own: m/s^2, what openpilot itself would ask for on this frame.
    busy: a start by button has the car; keep watching, but do not start, or this stop's one close-up would be spent on nothing."""
    cs = sm['carState']
    if reset or cs.gasPressed or cs.brakePressed or sm['controlsState'].forceDecel:
      self.finish("pedal" if cs.gasPressed or cs.brakePressed else "off")
      self.track = None  # nobody looks meanwhile
      self.phase = Phase.wait
      return None
    motion = self.read_motion()
    scene = read_scene(sm, self.read_view(), motion, self.clock(), self.rolling(cs.vEgo, motion, dt), own)
    self.look(scene, dt)
    self.travel += scene.v * dt
    if self.phase == Phase.wait:
      self.driven += scene.v * dt  # our own crawl and stop are not openpilot's driving
      if not self.ready(scene, dt) or busy:
        return None
      self.start(scene)
    self.time += dt
    if self.phase == Phase.crawl:  # in a pause it should stand soon, and with no room left, also while it is still too fast for "arrived"
      more = PAUSE_ROLL if self.pause > 0.0 else SOFT_ROLL
      self.rest_by = math.inf if self.pause == 0.0 and self.room(scene) > 0.0 else min(self.rest_by, self.rests(scene, more))
    self.watch_for_drop(scene, self.start_gap - self.travel, dt)
    reasons = self.reasons(scene, fcw)
    self.measure_creep(scene, dt)
    if self.phase == Phase.crawl:
      why, brake = min(reasons, key=lambda r: r[1], default=("", 0.0))
      waits = self.waits(scene, leaving=bool(reasons))
      if waits and brake == 0.0 and (not reasons or scene.v >= 0.02):  # openpilot gets a leaving car with the next picture, or at rest
        return self.hold(scene, dt)
      if not reasons:
        return self.crawl(scene, dt)
      self.brake = brake
      self.alone = brake <= OWN_BRAKE or (waits and brake < ARRIVE)
      self.strayed = why == "model nearer" and brake > FIRM
      self.rest_by = min(self.rest_by, self.rests(scene))
      self.finish(why, scene)
      if self.phase == Phase.wait:
        return None
    elif reasons:  # while already stopping
      self.brake = min(self.brake, *(brake for _, brake in reasons))
      self.alone |= self.brake <= OWN_BRAKE
    if scene.v < 0.02:
      self.phase = Phase.wait
      self.new_stop()  # the rest begins now, not while it still rolled
      return None
    if self.brake == ARRIVE:  # nothing is wrong: the same stop as for a pause
      return self.hold(scene, dt)
    # A stop request makes LongControl drop the acceleration and build up its own brake at 1 m/s^3, too slow for a hazard and less than
    # a pause already asked for. Those ends ask for the brake alone until the car stands; the planner's own stop request takes over there.
    return Plan(self.brake, not self.alone and scene.v < STOP_SPEED)

  def ready(self, s: Scene, dt: float) -> bool:
    standing = (s.fresh and s.v <= APPROACH and s.bend <= BEND
                and s.gap is not None and MIN_START <= s.gap <= MAX_START and abs(s.lead_v) <= LEAD_STILL
                and s.camera_gap is not None and abs(s.camera_v) <= CAMERA_STILL
                and (s.camera_gap >= s.gap - CAMERA_SHORT or self.reads_short(s, s.gap, CAMERA_SHORT)))
    if not standing:
      self.new_stop()
      return False
    self.rested = self.rested + dt if s.v < 0.02 else 0.0
    allowed = (self.driven >= OWN_STOP or (self.arrived_gap is not None and s.gap >= self.arrived_gap + LEAD_ROLLED)
               or (self.left is not None and self.track >= self.left.place + LEAD_ROLLED))
    return (allowed and self.clock() - self.since >= REST_TIME and self.proven(s)
            and (self.rested >= REST_TIME or self.takes_over(s)))

  def takes_over(self, s: Scene) -> bool:
    """openpilot brakes gently to its stop and the crawl would brake no harder: from here the request goes on without a step. Not if the car
    would all but stand by the time the brake has eased at JERK."""
    return (s.wheels > STOP_SPEED and not s.stopping and s.gap <= TAKE_OVER_GAP
            and ACCEL_MIN <= s.asked <= GAIN*(wanted_speed(s.gap - TARGET - COAST) - s.v) and s.v - s.asked**2/(2*JERK) >= ROLLS_ON)

  def start(self, s: Scene):
    self.phase = Phase.crawl
    self.start_gap, self.time, self.travel, self.top = s.gap, 0.0, 0.0, 0.0
    self.short = s.camera_gap < s.gap - CAMERA_SHORT  # only then may the model go on reading it short
    self.readings: list[float] = []  # m, the model's distance less the expected one in the last DROP_TIME
    self.dropped = False
    self.strayed = False  # it ended softly at the model's limit
    self.rest_by = math.inf  # m of travel by which a gentle brake must have stopped the car
    self.place = self.track = s.gap
    self.left = None
    if s.v < 0.02:
      self.set_off()
    else:
      self.set_off(s.v, s.asked)
    self.brake, self.alone = 0.0, False  # of the end: m/s^2, and whether it goes without a stop request
    self.pause, self.pauses, self.longest, self.paused = 0.0, 0, 0.0, 0.0  # s of the present pause, how many, s of the longest, s of all
    cloudlog.event("oniq_close_up", state="start", gap=round(s.gap, 2), camera_gap=round(s.camera_gap, 2), speed=round(s.v, 2),
                   stood=round(self.clock() - self.since, 1))

  def set_off(self, v: float = 0.0, accel: float = 0.0):
    """From rest, also after a pause, or from openpilot's stop with its speed and request."""
    self.v, self.accel = v, accel
    self.moved, self.silent = v > 0.0, 0.0  # whether the car has moved since, s of silent wheels since
    self.limit = max(JUMPED, v + SPEED_UP)  # m/s
    self.asked: list[float] = []  # requests of the last RESPONSE seconds
    self.creep = 0.0  # m/s^2

  def reasons(self, s: Scene, fcw: bool) -> list[tuple[str, float]]:
    """Every reason to end on this frame, with its brake. The firmest one counts, so the order here decides nothing but the name in the
    log among equals. 0.0 gives the car back to openpilot at once."""
    expected = self.start_gap - self.travel
    speed = max(s.v, s.wheels)  # whatever the sensor says
    self.limit = max(JUMPED, min(self.limit, speed + SPEED_UP))
    gently = ARRIVE if self.gentle(s) else SOFT
    checks = (
      ("fcw", FIRM, fcw),
      ("camera sees something", FIRM, s.view is not None and not s.view.empty),
      ("radar nearer", FIRM, s.gap is not None and s.gap < expected - NEARER),
      ("model nearer", gently if self.strays(s, expected) else FIRM, s.camera_gap is not None and s.camera_gap < expected - CAMERA_NEARER
                             and not (self.short and self.reads_short(s, expected, CAMERA_NEARER))),
      ("does not stop", FIRM, self.travel > self.rest_by),
      ("model brakes", FIRM, s.v > 0.2 and s.model_accel < MODEL_BRAKE),
      ("openpilot brakes", s.asked, s.asked <= OWN_BRAKE),  # sent from here until the car stands: with openpilot's stop request it would build up slowly
      ("too fast", FIRM, speed > OVERSPEED),
      ("jumped", SOFT, speed > self.limit),
      ("model lost the car", FIRM, s.camera_gap is None),
      ("old input", SOFT, not s.fresh),
      ("radar lost the car", SOFT, s.gap is None),
      ("way bends", SOFT, not s.bend <= BEND),
      ("no progress", SOFT, self.time > MAX_TIME or self.silent > SILENT_TIME),
      ("camera result missing", SOFT, self.pause > MISSING_TIME),
      ("arrived", gently, s.v < STOP_SPEED and self.room(s) == 0.0 and s.lead_v <= LEAD_LEAVES),
      ("car ahead leaves", 0.0, s.lead_v > LEAD_LEAVES),
    )
    return [(why, brake) for why, brake, true in checks if true]

  def room(self, s: Scene) -> float:
    """Metres still to roll. The odometer guards against radar reading too far, radar against the odometer."""
    odometer = self.start_gap - self.travel + NEARER
    return max(0.0, (odometer if s.gap is None else min(s.gap, odometer)) - TARGET - COAST)

  def waits(self, s: Scene, leaving: bool) -> bool:
    """The camera's proof is missing for now. After a pause it must be complete to roll on; to hand over a leaving car one new picture is enough."""
    return s.view_age > VIEW_AGE or len(self.empty) < VIEWS or (self.pause > 0.0 and not leaving and not self.proven(s))

  def gentle(self, s: Scene) -> bool:
    """The distance left covers the longer way of a gentle stop."""
    return min(math.inf if s.gap is None else s.gap, self.start_gap - self.travel + NEARER) - self.roll(s) >= NEAREST

  def rests(self, s: Scene, more: float = SOFT_ROLL) -> float:
    """m of travel by which a gentle brake must have stopped us, and never nearer than NEAREST."""
    gap = self.start_gap - self.travel if s.gap is None else s.gap
    return self.travel + min(self.roll(s) + more, max(0.0, gap - NEAREST))

  def roll(self, s: Scene) -> float:
    """m a gentle stop takes from here."""
    return ROLL_TIME*(s.v + max(0.0, self.accel + self.creep))  # it still speeds up for about a second

  def measure_creep(self, s: Scene, dt: float):
    self.asked.append(self.accel)
    if len(self.asked) > RESPONSE/dt:
      answered = self.asked.pop(0)
      if self.moved:
        share = 1.0 if self.silent > 0.0 else dt/CREEP_TIME  # the jump counts at once
        self.creep = min(CREEP_MAX, max(0.0, self.creep + (s.a - answered - self.creep)*share))

  def hold(self, s: Scene, dt: float) -> Plan:
    self.top = max(self.top, s.v)
    self.pauses += self.pause == 0.0
    self.pause += dt
    self.paused += dt
    self.longest = max(self.longest, self.pause)
    decel = ARRIVE - max(0.0, s.v + RESPONSE*self.accel)  # firm while it rolls, light when it comes to rest
    wanted = max(SOFT, decel - self.creep - FIRMER*max(0.0, self.pause - LONG_STOP))
    self.accel = min(self.accel + JERK*dt, max(self.accel - JERK*dt, wanted)) if self.gentle(s) else SOFT
    return Plan(self.accel, s.v < 0.02)

  def crawl(self, s: Scene, dt: float) -> Plan:
    self.top = max(self.top, s.v)
    if self.pause > 0.0 and s.v < 0.02:
      self.set_off()
    self.pause = 0.0
    self.silent = self.silent + dt if s.wheels < WHEELS else 0.0
    self.moved |= self.v > 0.0
    accel = min(SET_OFF if self.silent > 0.0 else ACCEL_MAX, max(ACCEL_MIN, GAIN*(wanted_speed(self.room(s)) - s.v) - self.creep))
    self.accel = min(accel, self.accel + JERK*dt)
    return Plan(self.accel, False)

  def finish(self, why: str, s: Scene | None = None):
    if self.phase == Phase.crawl:
      gap = None if s is None or s.gap is None else round(s.gap, 2)
      cloudlog.event("oniq_close_up", state="end", why=why, start_gap=round(self.start_gap, 2), gap=gap, travel=round(self.travel, 2),
                     time=round(self.time, 1), top_speed=round(self.top, 2), pauses=self.pauses, longest_pause=round(self.longest, 2))
      self.phase = Phase.wait if self.brake == 0.0 else Phase.halt
      self.arrived_gap = gap if why == "arrived" else None
      self.left = Left(s.gap + self.travel, s.lead_y) if why == "car ahead leaves" else None
    else:
      self.arrived_gap = self.left = None
    self.driven = 0.0
    self.new_stop()


def wanted_speed(room: float) -> float:
  """m/s with that many metres still to roll."""
  return min(CRAWL_SPEED, max(STOP_SPEED - 0.05, math.sqrt(2*APPROACH_DECEL*room))) if room > 0.0 else 0.0


def read_scene(sm, view: View | None, motion: Motion | None, now: float, v: float, own: float) -> Scene:
  lead, model = sm['radarState'].leadOne, sm['modelV2']
  radar = sm.valid['radarState'] and lead.present and lead.radar and all(map(math.isfinite, (lead.dRel, lead.vLead))) and lead.dRel > 0
  seen = model.leadsV3[0] if len(model.leadsV3) and model.leadsV3[0].prob >= CAMERA_PROB and math.isfinite(model.leadsV3[0].x[0]) else None
  bend = abs(sm['carControl'].currentCurvature) * (lead.dRel + REAR_AXLE)**2 / 2 if radar else 0.0
  fresh = (motion is not None and now - motion.made <= FRESH
           and all(sm.valid[s] and now - sm.logMonoTime[s]*1e-9 <= FRESH for s in INPUTS))
  return Scene(v=v, wheels=sm['carState'].vEgo, a=0.0 if motion is None else motion.accel, asked=own,
               stopping=sm['controlsState'].longControlState == LongCtrlState.stopping,
               gap=lead.dRel if radar else None, lead_v=lead.vLead if radar else 0.0, lead_y=lead.yRel if radar else 0.0,
               camera_gap=None if seen is None else seen.x[0] - RADAR_TO_CAMERA, camera_v=0.0 if seen is None else seen.v[0],
               model_accel=model.action.desiredAcceleration, bend=bend, fresh=fresh, view=view,
               view_age=math.inf if view is None else now - view.taken)


RADAR_TO_CAMERA = 1.52  # m, as in radard


def view_reader():
  """The newest camera result through a subscriber of its own, so that the planner's inputs stay as they are."""
  from openpilot.cereal import messaging
  sm = messaging.SubMaster([SERVICE])
  view: View | None = None

  def read() -> View | None:
    nonlocal view
    sm.update(0)
    if sm.updated[SERVICE] and sm.valid[SERVICE]:  # an invalid message only says that the watcher begins to look
      msg = sm[SERVICE]
      view = View(taken=msg.captureNs*1e-9, count=msg.count, empty=msg.empty)
    return view
  return read


def motion_reader():
  """The newest result of the acceleration sensor, also apart from the planner's inputs. A message that is not valid is as good as none."""
  from openpilot.cereal import messaging
  sm = messaging.SubMaster([MOTION])
  motion: Motion | None = None

  def read() -> Motion | None:
    nonlocal motion
    sm.update(0)
    if sm.updated[MOTION]:
      accel = sm[MOTION].accelerationDevice
      good = sm.valid[MOTION] and sm[MOTION].sensorsOK and accel.valid and math.isfinite(accel.x)
      motion = Motion(accel.x, sm.logMonoTime[MOTION]*1e-9) if good else None
    return motion
  return read
