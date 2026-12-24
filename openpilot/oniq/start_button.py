"""One press of RES pulls away from a standstill with nobody ahead (param OniqStartButton, default off).

The driving model holds the car at a red light and often keeps holding it at a green arrow. The driver sees the light, so the driver says
go, as with the accelerator. The start has two steps. First the car only crawls, and the model is asked: with the motion it sees now, does
it want to drive on? If not, the car stops again gently, about 2 m from where it stood. Letting go of the brake alone brings the car to
0.6-0.7 m/s, whatever is asked, so it cannot be much less. If it does, the car pulls away and the model has to say so again at a higher
speed: one yes at a crawl was gone at 1 m/s. After the second yes it gets the car without a step in the request; without it the car stops
again, about 3 m from where it stood.

After a press only that second yes gives the car to openpilot. However else the start ends, the car holds until the driver presses RES
again, which is a new start, or uses a pedal. Nothing in here tells a car from a person, so neither one's leaving lets the car go.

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

AHEAD, SIDE = 40.0, 1.6  # m from the bumper and to each side of the middle; whatever is there refuses or stops a start
NEAR = 12.0  # m; the stop is firm for what is nearer
CAR_PROB = 0.5  # of the driving model's cars
RADAR_TO_CAMERA = 1.52  # m, as in radard
CROSS_AHEAD, CROSS_TIME = 15.0, 3.0  # m, s until something that moves sideways is in the way
CROSS_SPEED, CROSS_SEEN = 0.8, 0.4  # m/s sideways, s it has been followed
INPUTS = ('carState', 'radarState', 'controlsState')
FRESH = 0.25  # s they may be older than the model; a stopped sender leaves its last message looking valid
RES_SHOWN = 1.0  # s a press would have been taken before the screen names RES, so that the line does not flicker
GLANCE = 1.0  # s the driver may look away before the press, at the buttons for one
CORNER_AHEAD = 0.5  # m; corner radar objects at 0 are beside or behind us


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
  hold = "hold"  # it stands until the driver says otherwise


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

  def update(self, points, now: float) -> list[float]:
    """Distance of the tracks that will be in our way within CROSS_TIME."""
    self.seen = {i: (*self.seen[i][:2], y) if i in self.seen else (now, y, y) for i, _, y in points}
    hits = []
    for i, x, y in points:
      since, first, _ = self.seen[i]
      speed = (y - first)/(now - since) if now - since >= CROSS_SEEN else 0.0
      if 0.0 < x < CROSS_AHEAD and abs(speed) >= CROSS_SPEED and speed*y < 0 and abs(y) - SIDE < abs(speed)*CROSS_TIME:
        hits.append(x)
    return hits


class StartButton:
  def __init__(self, read: Callable[[], Around], tell: Callable[[bool, bool], None]):
    self.read, self.tell = read, tell
    self.phase = Phase.wait
    self.presses: int | None = None
    self.ahead: float | None = None  # m to the nearest thing ahead, inf for none, None while the inputs do not say
    self.crossing = Crossing()
    self.away = math.inf  # s since the driver last looked ahead
    self.ready = 0.0  # s a press in the hold would have been taken

  @classmethod
  def create(cls, CP) -> 'StartButton | None':
    return cls(around_reader(), hold_sender()) if applies(CP) else None

  @property
  def active(self) -> bool:
    return self.phase != Phase.wait

  def update(self, sm, dt: float, reset: bool, fcw: bool, plan: Plan, closing_up: bool) -> Plan | None:
    """plan: what the planner would publish now."""
    published = self.decide(sm, dt, reset, fcw, plan, closing_up)
    self.tell(self.phase == Phase.hold, self.phase == Phase.hold and self.ready >= RES_SHOWN)
    return published

  def decide(self, sm, dt: float, reset: bool, fcw: bool, plan: Plan, closing_up: bool) -> Plan | None:
    around, cs = self.read(), sm['carState']
    pressed = self.presses is not None and around.presses is not None and around.presses > self.presses
    self.presses = around.presses  # a press while the messages are missing is lost
    self.away = 0.0 if around.attentive else self.away + dt
    self.ahead = self.look(sm, around)
    # openpilot is about to switch off with forceDecel, but may yet go on
    trouble = ("input missing" if self.ahead is None else "something ahead" if self.ahead < AHEAD else "alert" if fcw else
               "soft disable" if sm['controlsState'].forceDecel else None)
    if reset or cs.gasPressed or cs.brakePressed:
      self.end("pedal" if cs.gasPressed or cs.brakePressed else "off")
      return None
    if self.phase in (Phase.wait, Phase.hold):
      why = "closing up" if closing_up else "moving" if cs.vEgo > REST else trouble or ("driver looks away" if self.away > GLANCE else None)
      self.ready = 0.0 if why else self.ready + dt
      if pressed:
        cloudlog.event("oniq_start_button", state="refused" if why else "start", why=why, model=round(sm['modelV2'].action.desiredAcceleration, 2))
      if not pressed or why:
        return Plan(HOLD, True) if self.phase == Phase.hold else None
      self.phase, self.accel, self.stop = Phase.crawl, 0.0, GENTLE
      self.time = self.way = self.top = 0.0
      self.agreed = 0

    v = cs.vEgo
    self.time += dt
    self.way += v*dt
    self.top = max(self.top, v)
    action = sm['modelV2'].action
    brakes = v > REST and action.desiredAcceleration < MODEL_BRAKE
    trouble = trouble or ("model brakes" if brakes else None)
    firm = brakes or fcw or (self.ahead is not None and self.ahead < NEAR)
    if trouble and (self.phase != Phase.halt or (firm and self.stop is not FIRM)):
      self.halt(trouble, FIRM if firm else GENTLE if self.phase == Phase.crawl else SOFT)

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
        self.halt("driver looks away", GENTLE)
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
        self.halt("car does not move", SOFT)
      else:
        self.accel = min(START_ACCEL, self.accel + JERK*dt)

    if self.phase == Phase.hand:
      if action.desiredAcceleration < 0.0 or plan.should_stop or plan.accel <= SOFT.accel:  # it changed its mind
        self.halt("model wants to stay", FIRM if plan.accel <= SOFT.accel else SOFT)
      elif abs(plan.accel - self.accel) <= JERK*dt:
        self.end("model drives")
        return None
      else:
        self.accel = toward(self.accel, plan.accel, JERK*dt)

    if self.phase == Phase.halt:
      if v <= REST:  # also where it never got going
        self.phase, self.ready = Phase.hold, 0.0
        cloudlog.event("oniq_start_button", state="holds", way=round(self.way, 2))
        return Plan(HOLD, True)
      self.halting += dt
      if self.stop is GENTLE and self.halting > SLOWING_TIME and cs.aEgo > SLOWING:
        self.brake = max(SOFT.accel, self.brake - HARDER*dt)
      self.accel = toward(self.accel, self.brake, self.stop.jerk*dt)
      # openpilot's own hard brake counts where it is harder
      return Plan(min(self.accel, plan.accel) if plan.accel <= SOFT.accel else self.accel, v < self.stop.speed)
    return Plan(self.accel, False)

  def look(self, sm, around: Around) -> float | None:
    now = sm.logMonoTime['modelV2']
    fresh = sm.valid['modelV2'] and all(sm.valid[s] and now - sm.logMonoTime[s] <= FRESH*1e9 for s in INPUTS)
    if not fresh or around.points is None or around.corners is None:
      self.crossing.seen = {}
      return None
    return min([*(lead.dRel for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo) if lead.present),
                *(lead.x[0] - RADAR_TO_CAMERA for lead in sm['modelV2'].leadsV3 if lead.prob >= CAR_PROB),
                *(x for _, x, y in around.points if x > 0.0 and abs(y) < SIDE),
                *(x for x, y in around.corners if x > CORNER_AHEAD and abs(y) < SIDE),
                *self.crossing.update(around.points, now*1e-9)], default=math.inf)

  def halt(self, why: str, stop: Stop):
    self.phase, self.stop, self.brake, self.halting = Phase.halt, stop, stop.accel, 0.0
    cloudlog.event("oniq_start_button", state="stops", why=why, speed=round(self.top, 2), way=round(self.way, 2))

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


def hold_sender() -> Callable[[bool, bool], None]:
  """For the line on the screen (selfdrived)."""
  from openpilot.cereal import messaging
  pm = messaging.PubMaster(['oniqStart'])

  def tell(holding: bool, res: bool) -> None:
    msg = messaging.new_message('oniqStart', valid=True)
    msg.oniqStart.holding, msg.oniqStart.resTaken = holding, res
    pm.send('oniqStart', msg)
  return tell
