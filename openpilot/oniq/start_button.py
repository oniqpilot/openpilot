"""One press of RES pulls away from a standstill with nobody ahead (param OniqStartButton, default off).

The driving model holds the car at a red light and often keeps holding it at a green arrow. The driver sees the light, so the driver says
go, as with the accelerator. The start has two steps. First the car only crawls, and the model is asked: with the motion it sees now, does
it want to drive on? If not, the car stops again gently, about 2 m from where it stood. Letting go of the brake alone brings the car to
0.6-0.7 m/s, whatever is asked, so it cannot be much less. If it does, the car pulls away and the model has to say so again at a higher
speed: one yes at a crawl was gone at 1 m/s. After the second yes it gets the car without a step in the request; without it the car stops
again, about 3 m from where it stood.

Nothing here reads a traffic light. Radar and corner radars stop it for what they see in the way. They do not see everything, people
least of all, so watching the way stays with the driver.

Two halves: StartPress in card counts the presses, because plannerd sees only every fifth carState and would miss some. StartButton in the
planner replaces what is published while it acts. The planner's own state never sees it, so letting go gives back the plan as it is."""
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
import math

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

PARAM = "OniqStartButton"
ButtonType = car.CarState.ButtonEvent.Type
RES = (ButtonType.accelCruise, ButtonType.resumeCruise)
SHORT_PRESS = 50  # carState frames; from here on cruise.py counts a held button and changes the set speed by itself

REST = 0.05  # m/s
START_ACCEL, JERK = 0.4, 0.8  # m/s^2, m/s^3; openpilot's own starts ask for 0.4-0.7 a second after the brake lets go
ASK_SPEED = 0.8  # m/s; slower than this the model's answer means little: at a red light its path opened at the first motion once
AGREE_ACCEL, AGREE_FRAMES = 0.15, 3  # m/s^2, model frames in a row
GIVE_UP_SPEED, GIVE_UP_WAY = 1.2, 1.2  # m/s, m since the crawl; without the second yes by then it stops
STOP_SPEED = 0.3  # m/s, the planner's own limit for asking for a stop
MODEL_BRAKE = -0.8  # m/s^2; its request for the stop it holds is weaker (-0.05 to -0.4)
STILL_TIME = 3.0  # s in which the car has to get going after the crawl

CRAWL_SPEED, CRAWL_GAIN = 0.4, 1.5  # m/s, 1/s
SET_OFF = 0.2  # m/s^2 at most until the wheels report: they are silent below about 0.3 m/s, 0.4 s after the car moves (oniq/closeup/control.py)
CRAWL_MIN = -0.6  # m/s^2 against the jump when the brake lets go
CRAWL_JERK = 1.2  # m/s^3, for taking the request back
RESPONSE = 0.3  # s the car answers later than asked
CRAWL_ASK_SPEED = 0.2  # m/s; the wheels report nothing much slower
CRAWL_WAY, CRAWL_TIME = 0.6, 4.0  # m, s since the press (the brake takes 1 s to let go); without the first yes by then it stops
CRAWL_FAST = 0.9  # m/s; recorded crawls jumped to 0.73 at most. Faster is no crawl, downhill for one
SLOWING, SLOWING_TIME, HARDER = -0.15, 0.6, 0.5  # m/s^2 the car itself shows, s after which it has to, m/s^3 the gentle brake grows without it.
# Downhill of 2 % the gentle brake alone would let the car roll on and on

LEAD_RANGE, LEAD_PROB = 40.0, 0.5  # m; a car ahead is openpilot's to follow
RADAR_TO_CAMERA = 1.52  # m, as in radard
WAY_AHEAD, WAY_SIDE = 12.0, 1.6  # m from the bumper and to each side of the middle
CROSS_AHEAD, CROSS_TIME = 15.0, 3.0  # m, s until something that moves sideways is in the way
CROSS_SPEED, CROSS_SEEN = 0.8, 0.4  # m/s sideways, s it has been followed
LEAD_DEPTH = 1.0  # m; what lies no nearer than this in front of the lead is the lead: it has several radar points, and the corner radars see it too
CAMERA_MATCH = 3.0  # m; radard makes any radar point near the middle the lead at this speed, a person too. A car is one the driving model sees
# there as well: true of 98.8 % of 2156 recorded moments behind a car
SAME_PLACE, FOLLOWED_TIME = 1.5, 1.5  # m, s; an object that has been the lead there for so long is openpilot's to follow. A crossing car is not
INPUTS = ('carState', 'radarState', 'controlsState')
FRESH = 0.25  # s they may be older than the model; a stopped sender leaves its last message looking valid
GLANCE = 1.0  # s the driver may look away before the press, at the buttons for one
SIDE_AHEAD = 0.5  # m; corner radar objects at 0 are beside or behind us


NO_INPUT, OBJECT, LOOKS_AWAY, ALERT, DISABLING = "input missing", "something in the way", "driver looks away", "alert", "soft disable"
UNSEEN = (NO_INPUT, OBJECT, LOOKS_AWAY, ALERT, DISABLING)  # openpilot's own plan does not know of these and would drive on


class StartPress:
  """card: counts short presses of RES, pressed and released while openpilot is on and the car stands. Those leave the set speed alone."""
  def __init__(self):
    self.count = 0
    self.held: int | None = None  # carState frames since such a press began
    self.set_speed = (0.0, 0.0)

  @classmethod
  def create(cls, CP) -> 'StartPress | None':
    return cls() if applies(CP) else None

  def update(self, helper, CS, enabled: bool) -> None:
    """Once per carState, after the helper's own update."""
    before, self.set_speed = self.set_speed, (helper.v_cruise_kph, helper.v_cruise_cluster_kph)
    if not enabled or not CS.standstill or CS.brakePressed or CS.gasPressed:
      self.held = None
      return
    if self.held is not None:
      self.held += 1
    for b in CS.buttonEvents:
      if b.type not in RES:
        self.held = None  # two buttons
      elif b.pressed:
        self.held = 0
      elif self.held is not None:
        if self.held < SHORT_PRESS:
          self.count += 1
          helper.v_cruise_kph, helper.v_cruise_cluster_kph = self.set_speed = before
        self.held = None


class Phase(StrEnum):
  wait = "wait"
  crawl = "crawl"
  go = "go"  # the model said yes once
  hand = "hand"  # it said yes again: the request moves over to the plan's
  halt = "halt"  # stopping again
  hold = "hold"  # it stopped for something openpilot itself does not see: it stands until the driver says otherwise


@dataclass(frozen=True)
class Stop:
  accel: float  # m/s^2
  jerk: float  # m/s^3, into it
  speed: float  # m/s, from here down the stop request holds the car


HOLD = -0.3  # m/s^2, with the stop request
GENTLE = Stop(-0.3, 0.7, 0.12)  # out of the crawl
SOFT = Stop(-1.0, 2.5, STOP_SPEED)  # without the second yes; every metre counts there. openpilot's own starts drop by up to 2.8 m/s^3
FIRM = Stop(-1.5, math.inf, STOP_SPEED)  # for something in the way


def toward(value: float, target: float, step: float) -> float:
  return max(value - step, min(value + step, target))


@dataclass(frozen=True)
class Plan:
  accel: float
  should_stop: bool


@dataclass(frozen=True)
class Around:
  """What the planner itself does not hear."""
  presses: int | None = None  # StartPress.count, None before the first message
  attentive: bool = False
  points: tuple[tuple[int, float, float], ...] | None = None  # radar (track, m ahead, m to the left); None when missing or old
  corners: tuple[tuple[float, float], ...] | None = None  # corner radars (m ahead, m to the left); None the same


class Crossing:
  """Sideways speed of the radar tracks, to tell a car that will be in our way from one that stands beside it."""
  def __init__(self):
    self.seen: dict[int, tuple[float, float, float]] = {}  # track: first time, first and last y

  def update(self, points, now: float, lead: float) -> float | None:
    """Distance of the nearest track in our way, or in it within CROSS_TIME, that is not the lead or behind it."""
    self.seen = {i: (*self.seen[i][:2], y) if i in self.seen else (now, y, y) for i, _, y in points}
    hits = []
    for i, x, y in points:
      if x >= lead - LEAD_DEPTH:
        continue
      since, first, _ = self.seen[i]
      speed = (y - first)/(now - since) if now - since >= CROSS_SEEN else 0.0
      if 0.0 < x < WAY_AHEAD and abs(y) < WAY_SIDE:
        hits.append(x)
      elif 0.0 < x < CROSS_AHEAD and abs(speed) >= CROSS_SPEED and speed*y < 0 and abs(y) - WAY_SIDE < abs(speed)*CROSS_TIME:
        hits.append(x)
    return min(hits, default=None)


class StartButton:
  def __init__(self, read: Callable[[], Around]):
    self.read = read
    self.phase = Phase.wait
    self.presses: int | None = None
    self.lead = math.inf  # m to the nearest car ahead
    self.object = math.inf  # m to the last object in the way
    self.followed = 0.0  # s a lead has been where the object was
    self.crossing = Crossing()
    self.away = math.inf  # s since the driver last looked ahead

  @classmethod
  def create(cls, CP) -> 'StartButton | None':
    return cls(around_reader()) if applies(CP) else None

  @property
  def active(self) -> bool:
    return self.phase != Phase.wait

  def update(self, sm, dt: float, reset: bool, fcw: bool, plan: Plan, closing_up: bool) -> Plan | None:
    """plan: what the planner would publish now."""
    around, cs = self.read(), sm['carState']
    pressed = self.presses is not None and around.presses is not None and around.presses > self.presses
    self.presses = around.presses  # a press while the messages are missing is lost
    self.away = 0.0 if around.attentive else self.away + dt
    way = self.in_the_way(sm, around, dt)
    disabling = sm['controlsState'].forceDecel  # openpilot is about to switch off, but may yet go on
    unseen = way if way in UNSEEN else ALERT if fcw else DISABLING if disabling else None
    if reset or cs.gasPressed or cs.brakePressed:
      self.end("pedal" if cs.gasPressed or cs.brakePressed else "off")
      return None
    reason = DISABLING if disabling else unseen  # to hold for. Only a hold for an object can end by following it, so nothing may turn into one
    if self.phase in (Phase.halt, Phase.hold) and reason and (self.why == OBJECT or self.why not in UNSEEN):
      self.why = reason
    if self.phase == Phase.hold:
      why = unseen or (LOOKS_AWAY if self.away > GLANCE else None)
      if pressed and why:
        cloudlog.event("oniq_start_button", state="refused", why=why)
      if why or not (pressed or (self.why == OBJECT and self.followed >= FOLLOWED_TIME)):
        return Plan(HOLD, True)
      self.end("openpilot follows it" if not pressed else "pressed")  # a new press: another start, or behind a car ahead what openpilot does by itself
    if self.phase == Phase.wait:
      if not pressed:
        return None
      why = ("closing up" if closing_up else "moving" if cs.vEgo > REST else unseen or way or
             (LOOKS_AWAY if self.away > GLANCE else None))
      cloudlog.event("oniq_start_button", state="refused" if why else "start", why=why, model=round(sm['modelV2'].action.desiredAcceleration, 2))
      if why:
        return None
      self.phase, self.accel, self.stop = Phase.crawl, 0.0, GENTLE
      self.time = self.way = self.top = 0.0
      self.agreed = 0

    v = cs.vEgo
    self.time += dt
    self.way += v*dt
    self.top = max(self.top, v)
    action = sm['modelV2'].action
    trouble = way or unseen or ("model brakes" if v > REST and action.desiredAcceleration < MODEL_BRAKE else None)
    if trouble and v <= REST:  # it stands, or has not moved yet: the brake just stays closed
      return self.stand(self.why if self.phase == Phase.halt and self.why in UNSEEN else reason or trouble)
    far = trouble == "car ahead" and self.lead > WAY_AHEAD
    if trouble in (NO_INPUT, DISABLING) or (far and self.phase == Phase.crawl):
      if self.phase != Phase.halt:
        self.halt(reason or trouble, GENTLE if self.phase == Phase.crawl else SOFT)
    elif far:  # openpilot follows it
      self.phase = Phase.hand if self.phase == Phase.go else self.phase
    elif trouble and self.stop is not FIRM:
      self.halt(reason or trouble, FIRM)

    if self.phase in (Phase.crawl, Phase.go):
      slowest = CRAWL_ASK_SPEED if self.phase == Phase.crawl else ASK_SPEED
      yes = v >= slowest and not action.shouldStop and action.desiredAcceleration >= AGREE_ACCEL
      self.agreed = self.agreed + 1 if yes else 0

    if self.phase == Phase.crawl:
      if v >= CRAWL_FAST:
        self.halt("too fast for a crawl", SOFT)
      elif self.agreed >= AGREE_FRAMES:
        self.phase = Phase.go
        self.time = self.way = 0.0
        self.agreed = 0
      elif self.away > GLANCE:
        self.halt(LOOKS_AWAY, GENTLE)
      elif self.way >= CRAWL_WAY or self.time >= CRAWL_TIME:
        self.halt("model wants to stay", GENTLE)
      else:
        wanted = max(CRAWL_MIN, min(SET_OFF if v <= REST else START_ACCEL, CRAWL_GAIN*(CRAWL_SPEED - v - RESPONSE*cs.aEgo)))
        self.accel = max(self.accel - CRAWL_JERK*dt, min(self.accel + JERK*dt, wanted))
    elif self.phase == Phase.go:
      if self.agreed >= AGREE_FRAMES:
        self.phase = Phase.hand
      elif v >= GIVE_UP_SPEED or self.way >= GIVE_UP_WAY:
        self.halt("model wants to stay", SOFT)
      elif self.time > STILL_TIME and v < STOP_SPEED:
        self.end("car does not move")
        return None
      else:
        self.accel = min(START_ACCEL, self.accel + JERK*dt)

    if self.phase == Phase.hand:
      if action.desiredAcceleration < 0.0 and plan.accel > SOFT.accel:  # it changed its mind
        self.halt("model wants to stay", SOFT)
      elif plan.accel <= SOFT.accel or abs(plan.accel - self.accel) <= JERK*dt:  # it brakes for something: at once
        self.end("model drives")
        return None
      else:
        self.accel = toward(self.accel, plan.accel, JERK*dt)

    if self.phase == Phase.halt:
      if v < REST:  # also where it never got going
        return self.stand(self.why)
      self.halting += dt
      if self.stop is GENTLE and self.halting > SLOWING_TIME and cs.aEgo > SLOWING:
        self.brake = max(SOFT.accel, self.brake - HARDER*dt)
      self.accel = toward(self.accel, self.brake, self.stop.jerk*dt)
      return Plan(self.accel, v < self.stop.speed)
    return Plan(self.accel, False)

  def in_the_way(self, sm, around: Around, dt: float) -> str | None:
    now = sm.logMonoTime['modelV2']
    fresh = sm.valid['modelV2'] and all(sm.valid[s] and now - sm.logMonoTime[s] <= FRESH*1e9 for s in INPUTS)
    if not fresh or around.points is None or around.corners is None:
      self.crossing.seen = {}
      self.followed = 0.0
      return NO_INPUT
    leads = [lead.dRel for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo) if lead.present]
    cars = [lead.x[0] - RADAR_TO_CAMERA for lead in sm['modelV2'].leadsV3 if lead.prob >= LEAD_PROB]
    known = min((x for x in leads if any(abs(x - car) <= CAMERA_MATCH for car in cars)), default=math.inf)
    corners = [x for x, y in around.corners if SIDE_AHEAD < x < min(WAY_AHEAD, known - LEAD_DEPTH) and abs(y) < WAY_SIDE]
    near = self.crossing.update(around.points, now*1e-9, known)
    self.lead = min([*leads, *cars], default=math.inf)
    if near is not None or corners:
      self.object = min([*corners, math.inf if near is None else near])
      self.followed = 0.0
    else:
      self.followed = self.followed + dt if abs(known - self.object) <= SAME_PLACE else 0.0
    return OBJECT if near is not None or corners else "car ahead" if self.lead < LEAD_RANGE else None

  def halt(self, why: str, stop: Stop):
    if self.phase != Phase.halt or self.why == OBJECT or self.why not in UNSEEN:  # a harder stop on the way keeps the reason to hold
      self.why = why
    self.phase, self.stop, self.brake, self.halting = Phase.halt, stop, stop.accel, 0.0
    cloudlog.event("oniq_start_button", state="stops", why=why, speed=round(self.top, 2), way=round(self.way, 2))

  def stand(self, why: str) -> Plan | None:
    if why in UNSEEN:
      self.phase, self.why = Phase.hold, why
      cloudlog.event("oniq_start_button", state="holds", why=why, way=round(self.way, 2))
      return Plan(HOLD, True)
    self.end(why)
    return None

  def end(self, why: str):
    if self.phase != Phase.wait:
      cloudlog.event("oniq_start_button", state="end", why=why, time=round(self.time, 1), way=round(self.way, 2), top_speed=round(self.top, 2))
    self.phase = Phase.wait


def applies(CP) -> bool:
  from opendbc.car.hyundai.values import CAR as HYUNDAI
  return Params().get_bool(PARAM) and CP.openpilotLongitudinalControl and CP.carFingerprint == HYUNDAI.HYUNDAI_IONIQ_9


def is_attentive(state) -> bool:
  """No alert, and where the camera watches the driver, a face that looks ahead."""
  vision = state.visionPolicyState
  return str(state.alertLevel) == 'none' and (str(state.activePolicy) != 'vision' or (vision.faceDetected and not vision.isDistracted))


def around_reader() -> Callable[[], Around]:
  """Apart from the planner's inputs, so that those stay as they are."""
  from openpilot.cereal import messaging
  sm = messaging.SubMaster(['oniqSteering', 'driverMonitoringState', 'radarTracks', 'oniqSide'])

  def good(service: str) -> bool:
    return sm.seen[service] and sm.alive[service] and sm.valid[service]

  def read() -> Around:
    sm.update(0)
    return Around(
      presses=sm['oniqSteering'].startPress if good('oniqSteering') else None,
      attentive=good('driverMonitoringState') and is_attentive(sm['driverMonitoringState']),
      points=tuple((p.trackId, p.dRel, p.yRel) for p in sm['radarTracks'].points) if good('radarTracks') else None,
      corners=tuple((o.x, o.y) for o in sm['oniqSide'].objects) if good('oniqSide') else None)
  return read
