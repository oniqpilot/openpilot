"""One press of RES pulls away from a standstill with nobody ahead (param OniqStartButton, default off).

The driving model holds the car at a red light and often keeps holding it at a green arrow. The driver sees the light, so the driver says
go, as with the accelerator. The start is gentle, and once the car rolls the model is asked: with the motion it sees now, does it want to
drive on? If it does, it gets the car without a step in the request. If it does not, the car stops again within about 3 metres.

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
GIVE_UP_SPEED, GIVE_UP_WAY = 1.2, 1.2  # m/s, m; without an answer by then it stops
SOFT, FIRM = -1.0, -1.5  # m/s^2; the stop without the model's yes, and for something in the way
HALT_JERK = 2.5  # m/s^3, into the soft stop; every metre counts there. openpilot's own starts drop by up to 2.8
STOP_SPEED = 0.3  # m/s, the planner's own limit for asking for a stop
MODEL_BRAKE = -0.8  # m/s^2; its request for the stop it holds is weaker (-0.05 to -0.4)
STILL_TIME = 3.0  # s in which the car has to move

LEAD_RANGE, LEAD_PROB = 40.0, 0.5  # m; a car ahead is openpilot's to follow
RADAR_TO_CAMERA = 1.52  # m, as in radard
WAY_AHEAD, WAY_SIDE = 12.0, 1.6  # m from the bumper and to each side of the middle
CROSS_AHEAD, CROSS_TIME = 15.0, 3.0  # m, s until something that moves sideways is in the way
CROSS_SPEED, CROSS_SEEN = 0.8, 0.4  # m/s sideways, s it has been followed
GLANCE = 1.0  # s the driver may look away before the press, at the buttons for one
SIDE_AHEAD = 0.5  # m; corner radar objects at 0 are beside or behind us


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
  go = "go"
  hand = "hand"  # the model agreed: the request moves over to the plan's
  halt = "halt"  # stopping again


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
  corners: tuple[tuple[float, float], ...] = ()  # corner radars (m ahead, m to the left)


class Crossing:
  """Sideways speed of the radar tracks, to tell a car that will be in our way from one that stands beside it."""
  def __init__(self):
    self.seen: dict[int, tuple[float, float, float]] = {}  # track: first time, first and last y

  def update(self, points, now: float) -> float | None:
    """Distance of the nearest track in our way, or in it within CROSS_TIME."""
    self.seen = {i: (*self.seen[i][:2], y) if i in self.seen else (now, y, y) for i, _, y in points}
    hits = []
    for i, x, y in points:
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
    self.crossing = Crossing()
    self.away = math.inf  # s since the driver last looked ahead

  @classmethod
  def create(cls, CP) -> 'StartButton | None':
    return cls(around_reader()) if applies(CP) else None

  def update(self, sm, dt: float, reset: bool, fcw: bool, plan: Plan, closing_up: bool) -> Plan | None:
    """plan: what the planner would publish now."""
    around, cs = self.read(), sm['carState']
    pressed = self.presses is not None and around.presses is not None and around.presses > self.presses
    self.presses = around.presses if around.presses is not None else self.presses
    self.away = 0.0 if around.attentive else self.away + dt
    if around.points is not None:
      near = self.crossing.update(around.points, sm.logMonoTime['modelV2']*1e-9)
    else:
      near = None
      self.crossing.seen = {}
    if reset or cs.gasPressed or cs.brakePressed or sm['controlsState'].forceDecel:
      self.end("pedal" if cs.gasPressed or cs.brakePressed else "off")
      return None
    way = self.in_the_way(sm, around, near)
    if self.phase == Phase.wait:
      if not pressed:
        return None
      why = ("closing up" if closing_up else "moving" if cs.vEgo > REST else "alert" if fcw else way or
             ("driver looks away" if self.away > GLANCE else None))
      cloudlog.event("oniq_start_button", state="refused" if why else "start", why=why, model=round(sm['modelV2'].action.desiredAcceleration, 2))
      if why:
        return None
      self.phase, self.accel, self.brake = Phase.go, 0.0, SOFT
      self.time = self.way = self.top = 0.0
      self.agreed = 0

    v = cs.vEgo
    self.time += dt
    self.way += v*dt
    self.top = max(self.top, v)
    action = sm['modelV2'].action
    trouble = way or ("alert" if fcw else "model brakes" if v > REST and action.desiredAcceleration < MODEL_BRAKE else None)
    if trouble and v <= REST:  # it stands, or has not moved yet: the brake just stays closed
      self.end(trouble)
      return None
    if trouble == "car ahead" and self.lead > WAY_AHEAD:  # openpilot follows it
      self.phase = Phase.hand if self.phase == Phase.go else self.phase
    elif trouble and self.brake != FIRM:
      self.halt(trouble, SOFT if trouble == "radar missing" else FIRM)

    if self.phase == Phase.go:
      yes = v >= ASK_SPEED and not action.shouldStop and action.desiredAcceleration >= AGREE_ACCEL
      self.agreed = self.agreed + 1 if yes else 0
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
      if action.desiredAcceleration < 0.0 and plan.accel > SOFT:  # it changed its mind
        self.halt("model wants to stay", SOFT)
      elif plan.accel <= SOFT or abs(plan.accel - self.accel) <= JERK*dt:  # it brakes for something: at once
        self.end("model drives")
        return None
      else:
        self.accel += math.copysign(JERK*dt, plan.accel - self.accel)

    if self.phase == Phase.halt:
      if v < REST:
        self.end("stands")
        return None
      self.accel = min(self.accel, FIRM) if self.brake == FIRM else max(SOFT, self.accel - HALT_JERK*dt)
      return Plan(self.accel, v < STOP_SPEED)
    return Plan(self.accel, False)

  def in_the_way(self, sm, around: Around, near: float | None) -> str | None:
    if around.points is None or not all(sm.valid[s] for s in ('radarState', 'modelV2', 'carState')):
      return "radar missing"
    if near is not None or any(SIDE_AHEAD < x < WAY_AHEAD and abs(y) < WAY_SIDE for x, y in around.corners):
      return "something in the way"
    seen = sm['modelV2'].leadsV3
    camera = seen[0].x[0] - RADAR_TO_CAMERA if len(seen) and seen[0].prob >= LEAD_PROB else math.inf
    self.lead = min([camera] + [lead.dRel for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo) if lead.present])
    return "car ahead" if self.lead < LEAD_RANGE else None

  def halt(self, why: str, brake: float):
    self.phase, self.brake = Phase.halt, brake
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
      corners=tuple((o.x, o.y) for o in sm['oniqSide'].objects) if good('oniqSide') else ())
  return read
