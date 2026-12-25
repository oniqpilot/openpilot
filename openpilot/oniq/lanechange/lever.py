"""Lever-only lane change: the driver flicks the turn-signal lever and the car changes lanes, no wheel nudge.

User decision 2026-12-17: bring back the 12.16 behaviour (`LaneChangeNeedTorque = 0`, 17 lane changes without torque
on the 2026-12-07 Ioniq 9 drive). Stock v1.0 `DesireHelper` waits in preLaneChange for driver torque toward the side.

Ported from 12.16 `b5f3039cd` / Carrot `a8506841a` (same code), only the parts that read stock inputs:
  - start without torque only when the side is free: more than 2.5 m to the road edge beyond the current lane line toward that
    side, 2.2 m to a sure outer line (12.16 `desire_lib/lane_math.py`, `side_state.py:88-120`, `:283-289`: 2.5 m to both), and
    nothing is beside us (side.py). Review r1 tightened 12.16's room:
    signed toward the side (an edge or line on the other side is no room), line and edge compared at the same time
    (1 s and 2 s), a confident outer line bounds it as well as the road edge, and it fails closed: every one of the
    last 0.4 s of frames, this one included, must show room (12.16 kept a 1 s mean width that could stay "free" after
    the lane closed). A malformed model frame is no room, never an exception;
  - keep an armed request in preLaneChange while something blocks the target lane, with a bounded wait. It goes by itself
    once the neighbour was seen leaving; one that only stopped being seen needs deliberate target-side driver torque above
    the stock 20 mph floor, after side.py's hold;
  - in lever mode, abort on a target blind spot or opposite lamp. Ioniq 9 also checks the physical lever before
    inference, independently of lamp masking. Clearing desire cannot undo a pulse already consumed by the model;
  - driver torque against the change cancels it, and the lamp is ignored until it goes off (`desire_helper.py:869-893`). It has to
    be held (COUNTER_PUSH_NS): after a push or a flick of the lever the wheel springs back and reads the other way for a moment;
  - holding the lever through a finished change needs torque for the next one (`next_lane_change`, `:853-859`).
Not ported (stock has no input for them): the yellow-line check (a fork-only carState lane-line colour field), the
fork-only radarState side-lead publisher, the turn classifier, the BSD receding-track release, ATC / overtake / app requests.
Every start, lever or torque, asks side.py whether the lane beside us is clear (2026-12-24).

Stock behaviour is kept as is: the torque start (blind spot blocks it), 20 mph minimum, 10 s timeout in
laneChangeStarting, lever off in preLaneChange cancels, lateral off resets.

Settings (PM decision 2026-12-17; user decision 2026-12-19 makes the lever start the default):
  Only the Ioniq 9 (`lever_allowed`): it has the corner radars and the blind-spot sensor the rules here need. Every other car keeps
    the stock DesireHelper, whatever is stored (user decision 2026-12-25).
  `OniqLeverLaneChange` (BOOL, default 0, settings 「깜박이만으로 차선 변경」): the lever starts the change without torque.
    User 2026-12-19: 「깜박이 넣으면 조건에 맞았을때 바로 차선변경되도록해주세요. 핸들 토크없이」; off for others 2026-12-25. A new key:
    every comma with an older version has stored LaneChangeLeverOnly = 1, chosen or not, so that one is no longer read.
  `LaneChangeNeedTorque` (12.16 name and values): with OniqLeverLaneChange off, 1 stock (torque needed), 0 lever only;
    < 0 no lane change at all (12.16: the driver blinker does nothing), whatever OniqLeverLaneChange says.
  `LaneChangeLeverMinKph` (default and floor 20 km/h): this speed gates lever starts and blind-spot waits.
    Torque confirmation keeps the stock 20 mph floor.
  `OniqLaneChangeWait` (default off, experimental, user 2026-12-24): a blocked request used to end with the one-touch, 4.1 s after
    the tap. With this on it lives as long as the lamp: card keeps that lit (oniq/blinker/piggyback.py) and hides it from carState, and says so
    in oniqLever.heldLamp. oniq/long/blinker_yield.py slows a little for a neighbour that keeps pace. It goes by itself after the lane
    has stayed clear for GAP_CLEAR_NS, within GAP_SPEED, if side.py saw the neighbour leave. If only the blind-spot bit went out, it
    goes after VANISHED_CLEAR_NS without any sighting (user 2026-12-24: 「8초로해주세요」); else the driver taps again. The other side of
    the lever, the brake, torque the other way, the lamp going out or LaneChangeBsmWaitSec end it.
"""
from pathlib import Path

import numpy as np

from openpilot.cereal import log
from openpilot.common.params import Params, UnknownKeyName
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.blinker.drive import LEVER_FRESH_NS
from openpilot.oniq.blinker.triggers import LEFT, NONE, RIGHT
from openpilot.oniq.lanechange.side import DATA_FRESH_NS, SideGate
from openpilot.selfdrive.controls.lib.desire_helper import (
  LANE_CHANGE_SPEED_MIN, LANE_CHANGE_START_TIME, LANE_CHANGE_TIME_MAX, DesireHelper, LaneChangeDirection, LaneChangeState,
)
from openpilot.selfdrive.modeld.constants import ModelConstants

PARAM = "LaneChangeNeedTorque"
PARAM_LEVER_ONLY = "OniqLeverLaneChange"
PARAM_MIN_KPH = "LaneChangeLeverMinKph"
PARAM_BSM_TIMEOUT = "LaneChangeBsmWaitSec"
PARAM_WAIT = "OniqLaneChangeWait"
DEFAULT_NEED_TORQUE = 1
DEFAULT_MIN_KPH = 20
DEFAULT_BSM_WAIT_SEC = 10
MAX_BSM_WAIT_SEC = 30
PARAM_READ_FRAMES = int(5.0 / DT_MDL)  # re-read the setting every 5 s; it does not change mid-manoeuvre in practice

MIN_ROOM = 2.5        # m to the road edge, 12.16 side_state.py:111 (min_lane_width)
# m between the two lines of the lane. The model reads a lane narrower than it is: the next lanes of 2026-12-19..25 read 2.26 m
# (1 %), 2.43 (5 %), 2.77 (median). With 2.5 for the lines too, an empty lane with both lines in sight was refused for up to 3.5 s.
MIN_LINE_ROOM = 2.2
ROOM_T = (1.0, 2.0)   # s; 12.16 read the lane at 1 s and the edge at 1 s and 2 s (lane_math.py)
LINE_PROB_MIN = 0.5   # 12.16 lane_math.py lane_valid: an outer line below this is not a line
SUSTAIN_FRAMES = int(0.4 / DT_MDL)  # 12.16 ExistCounter(0.2 s) then counter > 0.2 s: free after ~0.4 s of room
NO_LANE_FRAMES = int(1.5 / DT_MDL)  # a lane that is just opening showed too little room for up to 1.4 s after the request (2026-12-19..23)
HOLD_LANE_NS = 2_000_000_000  # how long the driver is told to hold the lane after we withdraw a started change
KERB_EDGE = 4.0       # m to the right road edge: no lane fits between us and the kerb
KERB_EDGE_STD = 1.0   # an edge less sure than this was not seen
# OniqLaneChangeWait: when a waiting request may go by itself
GAP_SPEED = (30 / 3.6, 70 / 3.6)  # m/s; below it the blind-spot sensor misses cars from behind, above it we have no data on them
GAP_CLEAR_NS = 3_000_000_000  # how long the lane has to stay clear first
# The same since the last sighting of anything there, when the blind-spot bit went out and nothing showed where that car went. The
# longest we know a car beside us to stay out of every sensor's view: 5.5 s (2026-12-24 11:16:53).
VANISHED_CLEAR_NS = 8_000_000_000
# Torque the other way counts as a cancel when three carState samples in a row show it. At 100 Hz, 2026-12-19..24: 22 rebounds of
# the wheel stayed beyond COUNTER_PUSH_TORQUE for 9 to 68 ms, 21 held counter-pushes for 131 ms or more.
COUNTER_PUSH_TORQUE = 100
COUNTER_PUSH_FRAMES = 3
COUNTER_PUSH_NS = 90_000_000  # three samples 50 ms apart, less some jitter
LET_GO_NS = 500_000_000  # steeringPressed drops out for 10 to 30 ms while the wheel swings through zero; that is not letting go
MODEL_CHANGE_PROB = 0.02  # below it the model is done with the change (stock desire_helper.py)
N_T = len(ModelConstants.T_IDXS)


def navigation_turn_intent(cs, navi, now_ns: int, direction=None) -> bool:
  """A fresh guided same-side turn within 150 m reserves the blinker for the turn."""
  if navi is None:
    return False
  turn = navi.nextTurn
  return bool(navi.enabled and not navi.error and navi.guidance.valid and navi.guidance.state == 1
              and 0 < navi.ts <= now_ns <= navi.ts + 1_000_000_000
              and turn.valid and np.isfinite(turn.distance) and -10 <= turn.distance <= 150
              and (((direction == LaneChangeDirection.left or (direction is None and cs.leftBlinker and not cs.rightBlinker))
                   and str(turn.direction) == "left")
                  or ((direction == LaneChangeDirection.right or (direction is None and cs.rightBlinker and not cs.leftBlinker))
                      and str(turn.direction) == "right")))


def trajectories(model) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
  """laneLines (4 x N_T), laneLineProbs (4), roadEdges (2 x N_T) y values, or None when anything is missing, short or
  not finite. Checked before any use, whatever the setting, so a malformed frame never raises."""
  try:
    if len(model.laneLines) != 4 or len(model.roadEdges) != 2 or len(model.laneLineProbs) != 4:
      return None
    if any(len(x.y) != N_T for x in (*model.laneLines, *model.roadEdges)):
      return None
    lines = np.array([list(x.y) for x in model.laneLines], dtype=float)
    edges = np.array([list(x.y) for x in model.roadEdges], dtype=float)
    probs = np.array(list(model.laneLineProbs), dtype=float)
  except (AttributeError, TypeError, ValueError):
    return None
  if not (np.isfinite(lines).all() and np.isfinite(edges).all() and np.isfinite(probs).all()):
    return None
  return lines, probs, edges


def kerb_lane(model) -> bool:
  """We drive in the lane beside the right kerb. A blue line on our left is then the edge of the bus lane we are in, and
  crossing it takes us out. Not told apart: a road with one lane beside a median bus lane, if that line is dashed."""
  stds = getattr(model, "roadEdgeStds", ())
  geometry = trajectories(model)
  return geometry is not None and len(stds) == 2 and stds[1] < KERB_EDGE_STD and 0 < geometry[2][1][0] < KERB_EDGE


def has_room(sign: float, outer, outer_prob: float, current, edge) -> bool:
  """Is there room for a lane beyond the current lane line toward one side (sign -1 left, +1 right; modelV2 y is positive to
  the right)? Asked at every ROOM_T, each time comparing the line and the edge at the same time. The road edge always bounds
  the room; a confident outer line (a lane's far line) bounds it too. Anything on the wrong side is no room."""
  t = ModelConstants.T_IDXS
  for tt in ROOM_T:
    cur = np.interp(tt, t, current)
    if not sign * (np.interp(tt, t, edge) - cur) > MIN_ROOM:
      return False
    if outer_prob > LINE_PROB_MIN and not sign * (np.interp(tt, t, outer) - cur) > MIN_LINE_ROOM:
      return False
  return True


class Side:
  """Lane room on one side (the part of 12.16 SideState that reads the model). Fails
  closed: free only when this frame shows room and the last SUSTAIN_FRAMES frames all did."""

  def __init__(self, sign: float):
    self.sign = sign
    self.room_frames = 0
    self.narrow_frames = 0  # model frames in a row that showed too little room; a missing frame shows nothing
    self.available_geom = False

  def update(self, outer, outer_prob, current, edge) -> None:
    room = has_room(self.sign, outer, outer_prob, current, edge)
    self.room_frames = self.room_frames + 1 if room else 0
    self.narrow_frames = 0 if room else self.narrow_frames + 1
    self.available_geom = self.room_frames >= SUSTAIN_FRAMES

  def clear_geometry(self) -> None:
    self.room_frames = self.narrow_frames = 0
    self.available_geom = False


class HeldLamp:
  """carState with the lamp on that card keeps flashing for a waiting request and hides from carState (blinker/drive.py)"""

  def __init__(self, cs, side: int):
    self._cs = cs
    self.leftBlinker = cs.leftBlinker or side == LEFT
    self.rightBlinker = cs.rightBlinker or side == RIGHT

  def __getattr__(self, name):
    return getattr(self._cs, name)


class LeverDesireHelper(DesireHelper):
  """Stock DesireHelper plus the 12.16 lever-only start. `need_torque` / `lever_min_kph` fix the settings (tests,
  replay); None reads the params every 5 s."""

  def __init__(self, need_torque: int | None = None, params: Params | None = None, lever_min_kph: float | None = None,
               side_data_required: bool = False, has_blindspot: bool = True, wait: bool | None = None, lever_allowed: bool = True):
    super().__init__()
    self.lever_allowed = lever_allowed  # False: openpilot's own DesireHelper and nothing else
    self._fixed = need_torque
    self._fixed_min_kph = lever_min_kph
    self._params = params
    self.need_torque = DEFAULT_NEED_TORQUE
    self.lever_min_kph = DEFAULT_MIN_KPH if lever_min_kph is None else lever_min_kph
    self._frame = 0
    self.left = Side(-1.0)
    self.right = Side(1.0)
    self.lever_armed = False  # this preLaneChange came from a lamp edge while engaged and may start without torque
    self._prev_lateral_active = False
    self._blocked_until_ns = 0
    self._last_check_ns = 0
    self._previous_update_ns: int | None = None
    self.bsm_wait_sec = DEFAULT_BSM_WAIT_SEC
    self._bsm_wait_since_ns: int | None = None
    self._asked_ns = 0  # the lamp edge of the request
    self._pressed_ns = 0  # since when the driver holds torque
    self._bsm_start_pending = False
    self._torque_started = False
    self._blue_left = self._blue_right = False
    self._blue_latched = False  # a blue line refused the start of this request
    self._bsm_torque_ready = False
    self._start_consumed = False
    self._start_veto_latched = False
    self.gate = SideGate(side_data_required, has_blindspot)
    self._last_model = None
    self._withdrawn_ns: int | None = None
    self._crossing: tuple[bool, int] | None = None  # the change the model last took: to the left, since when
    self._push = 0  # side the driver's torque points to, 1 left, -1 right; the next three are about this push
    self._push_ns, self._push_seen_ns = 0, -1
    self._push_frames = self._push_pressed_ns = 0
    self._press_ns = 0  # last sample without a press
    self._pressed_left_ns = self._pressed_right_ns = -LET_GO_NS  # last torque to that side while held
    self._fixed_wait = wait if wait is not None or need_torque is None else False
    self.ask_again = False  # a kept request sees a clear lane, but only the driver may start it
    self.push_ignored = False  # nothing blocks the request, but a push would not start it now
    self._held_lamp = NONE
    self._driver_lamp = False
    self._target_blocked_ns = 0
    self._unsure_ns = 0  # last time without a usable model frame, or too slow for the blind-spot sensor to see cars from behind

    # Read once a drive, as the planner's slowing down for it (long/blinker_yield.py) is
    self.keep_waiting = side_data_required and self._read_wait()  # OniqLaneChangeWait
    if lever_allowed:
      self._refresh_settings()

  def _refresh_settings(self) -> None:
    """Only a complete, valid settings snapshot may authorize a torque-free start.
    The manager persists defaults. Asking Params for defaults here would hide missing or malformed values."""
    if self._fixed is not None and (self._fixed < 0 or self._fixed_min_kph is not None):
      self.need_torque = self._fixed
      return

    key = PARAM
    try:
      if self._params is None:
        self._params = Params()
      params = self._params
      mode = self._fixed
      if mode is None:
        mode = params.get(key)
        if type(mode) is not int or mode > 1:
          raise ValueError("expected negative (disabled), 0 or 1")
        if mode < 0:
          if self._bsm_wait_since_ns is not None:
            self._cancel()
          self.need_torque = mode
          return
        key = PARAM_LEVER_ONLY
        lever_only = params.get(key)
        if type(lever_only) is not bool:
          raise ValueError("expected a boolean")
        # Params decodes every byte string except b"1" as False. A malformed
        # toggle must not expose a legacy LaneChangeNeedTorque=0.
        if not lever_only and Path(params.get_param_path(key)).read_bytes() != b"0":
          raise ValueError("invalid stored boolean")
        if lever_only:
          mode = 0
      if self._fixed_min_kph is None:
        key = PARAM_MIN_KPH
        minimum = params.get(key)
        if type(minimum) is not int or minimum <= 0:
          raise ValueError("expected positive integer km/h")
        self.lever_min_kph = minimum
      key = PARAM_BSM_TIMEOUT
      timeout = params.get(key)
      if type(timeout) is not int or not 1 <= timeout <= MAX_BSM_WAIT_SEC:
        raise ValueError(f"expected integer seconds from 1 to {MAX_BSM_WAIT_SEC}")
      self.bsm_wait_sec = timeout
      if mode != 0 and self._bsm_wait_since_ns is not None:
        self._cancel()
      self.need_torque = mode
    except (OSError, UnknownKeyName, KeyError, ValueError, TypeError, OverflowError, RuntimeError) as exc:
      # Keep a known disable. A failed refresh must not leave a lever start
      # armed or switch an active lever change into stock mode without vetoes.
      if self._bsm_wait_since_ns is not None or (
        self.need_torque == 0 and self.lane_change_state == LaneChangeState.laneChangeStarting
      ):
        self._cancel()
      self.lever_armed = False
      if self.need_torque >= 0:
        self.need_torque = DEFAULT_NEED_TORQUE
      cloudlog.warning(f"Lane change setting {key} unavailable or invalid ({exc!r}), need_torque={self.need_torque}")

  def _read_wait(self) -> bool:
    if self._fixed_wait is not None:
      return self._fixed_wait
    try:
      self._params = self._params or Params()
      return self._params.get_bool(PARAM_WAIT)
    except (OSError, UnknownKeyName, RuntimeError):
      return False

  @property
  def wait_side(self) -> int:
    """LEFT or RIGHT while a blocked request is kept until there is a gap. No gap helps where there is no lane, at a blue
    line, or before a guided turn: such a request ends with the driver's own lamp, and nothing slows down for it."""
    if not self.keep_waiting or self._bsm_wait_since_ns is None or self._start_veto_latched:
      return NONE
    left = self.lane_change_direction == LaneChangeDirection.left
    # Only when there was no room from the tap on: later a car beside us can hide the lines of its lane.
    narrow = (self.left if left else self.right).narrow_frames
    asked = round((self._previous_update_ns - self._asked_ns) * 1e-9 / DT_MDL)
    if narrow >= NO_LANE_FRAMES and narrow > asked:
      return NONE
    return LEFT if left else RIGHT

  @property
  def make_room(self) -> bool:
    return self.wait_side != NONE and self.gate[self.wait_side == LEFT].keeping_pace

  def _request(self, cs, now_ns: int):
    """carState as a kept request reads it. It lasts as long as the lamp does, the driver's or the one card keeps on."""
    side = self.wait_side
    if side == NONE:
      self._driver_lamp = True
      return cs
    lamp = cs.leftBlinker if side == LEFT else cs.rightBlinker
    if lamp and not self._driver_lamp:  # a new tap while card held the lamp
      self._asked_ns = self._bsm_wait_since_ns = now_ns
    self._driver_lamp = lamp
    return HeldLamp(cs, side) if self._held_lamp == side else cs

  def _torque_confirmed(self, cs) -> bool:
    return bool(cs.steeringPressed and (self.steering_pressed or not self.prev_steering_pressed)
                and np.isfinite(cs.vEgo) and np.isfinite(cs.steeringTorque)
                and cs.vEgo >= LANE_CHANGE_SPEED_MIN and not self._sprung_back(cs.leftBlinker)
                and ((cs.leftBlinker and cs.steeringTorque > 0)
                     or (cs.rightBlinker and cs.steeringTorque < 0)))

  def _turn_veto(self, cs, navi, now_ns) -> bool:
    direction = self.lane_change_direction if self.lane_change_state == LaneChangeState.laneChangeStarting else None
    return (navigation_turn_intent(cs, navi, now_ns, direction) and not self._torque_confirmed(cs)
            and not (self._torque_started and self.lane_change_state == LaneChangeState.laneChangeStarting))

  def _set_desire(self) -> None:
    self.desire = log.Desire.none
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      if self.lane_change_direction == LaneChangeDirection.left:
        self.desire = log.Desire.laneChangeLeft
      elif self.lane_change_direction == LaneChangeDirection.right:
        self.desire = log.Desire.laneChangeRight

  @property
  def model_lane_change_state(self):
    # blinkerd can hand the lamp to card as soon as modelV2 advertises Starting.
    # Let the model consume the first desire before allowing card to mask the driver lamp.
    return LaneChangeState.preLaneChange if self._bsm_start_pending else self.lane_change_state

  def _off(self) -> None:
    self._start_consumed = False
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self._bsm_wait_since_ns = None
    self._bsm_start_pending = False

  def _cancel(self) -> None:
    self._off()
    self.lever_armed = False
    self.prev_one_blinker = True  # require both lamps off before a fresh edge
    self._set_desire()

  def _opposed(self, cs) -> bool:
    left = self.lane_change_direction == LaneChangeDirection.left
    opposite_lamp = cs.rightBlinker if left else cs.leftBlinker
    return opposite_lamp or self._target_blindspot(cs)

  def _track_push(self, cs, now_ns: int) -> None:
    if now_ns == self._push_seen_ns:  # update() reads the carState before_inference() has read
      return
    self._push_seen_ns = now_ns
    push = int(cs.steeringTorque > COUNTER_PUSH_TORQUE) - int(cs.steeringTorque < -COUNTER_PUSH_TORQUE)
    if push != self._push:
      self._push, self._push_ns, self._push_frames, self._push_pressed_ns = push, now_ns, 0, 0
    self._push_frames += 1
    if cs.steeringPressed:
      self._push_pressed_ns = now_ns
      if cs.steeringTorque > 0:
        self._pressed_left_ns = now_ns
      elif cs.steeringTorque < 0:
        self._pressed_right_ns = now_ns
    else:
      self._press_ns = now_ns

  def _sprung_back(self, left: bool) -> bool:
    """Torque to this side is no consent: the same press has pushed the other way, or one that ended just now, so it may be the wheel
    springing back. Consent needs a new push after the driver let go."""
    against_ns = self._pressed_right_ns if left else self._pressed_left_ns
    return against_ns > self._press_ns or self._push_seen_ns - against_ns < LET_GO_NS

  @property
  def _pushed_against(self) -> bool:
    """The driver's torque points away from the change. It may still be the wheel springing back."""
    pressed = 0 < self._push_pressed_ns and self._push_seen_ns - self._push_pressed_ns <= 1.5 * COUNTER_PUSH_NS  # a short push eases off first
    return pressed and self._push == (-1 if self.lane_change_direction == LaneChangeDirection.left else 1)

  def _opposite_torque(self, now_ns: int) -> bool:
    return self._pushed_against and self._push_frames >= COUNTER_PUSH_FRAMES and now_ns - self._push_ns >= COUNTER_PUSH_NS

  def _target_blindspot(self, cs) -> bool:
    left = self.lane_change_direction == LaneChangeDirection.left
    return self.lane_change_state == LaneChangeState.laneChangeStarting and (cs.leftBlindspot if left else cs.rightBlindspot)

  @property
  def _lever_min_speed(self) -> float:
    speed = max(DEFAULT_MIN_KPH, self.lever_min_kph) / 3.6
    # CarState.vEgo is Float32, which rounds exactly 20 km/h down.
    return min(speed, float(np.float32(speed)))

  def _bsm_request_valid(self, cs, lateral_active: bool, carstate_valid: bool) -> bool:
    target_lamp = cs.leftBlinker if self.lane_change_direction == LaneChangeDirection.left else cs.rightBlinker
    return (carstate_valid and lateral_active and target_lamp and cs.vEgo >= self._lever_min_speed
            and not (self._bsm_wait_since_ns is not None and self._braked(cs)))

  def _braked(self, cs) -> bool:
    """The driver's brake ends a request we keep, and none is kept from a tap made while braking."""
    return self.keep_waiting and cs.brakePressed

  def _bsm_wait_expired(self, since_ns: int, now_ns: int) -> bool:
    return not 0 <= now_ns - since_ns < self.bsm_wait_sec * 1_000_000_000

  def _withdraw(self, now_ns: int) -> None:
    """The target lane is no longer clear. Once the model has taken the start this does not steer the car back, so the
    driver is told to hold the lane."""
    if self._start_consumed:
      self._withdrawn_ns = now_ns
      self._crossing = None
    self._cancel()

  def _watch_crossing(self, cs, lateral_active: bool, lane_change_prob: float, now_ns: int) -> None:
    """The model finishes a change it has taken, even when the request ends here, by the driver's cancel for one. Until it is done the
    side is checked as in laneChangeStarting, and the driver is told to hold the lane."""
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      done = self.lane_change_timer >= LANE_CHANGE_START_TIME and lane_change_prob < MODEL_CHANGE_PROB
      self._crossing = None if done else (self.lane_change_direction == LaneChangeDirection.left, now_ns - round(self.lane_change_timer * 1e9))
      return
    if self._crossing is None:
      return
    left, since_ns = self._crossing
    elapsed = (now_ns - since_ns) * 1e-9
    early = elapsed < LANE_CHANGE_START_TIME
    if not lateral_active or not 0 <= elapsed <= LANE_CHANGE_TIME_MAX or not (early or lane_change_prob >= MODEL_CHANGE_PROB):
      self._crossing = None
    elif (cs.leftBlindspot if left else cs.rightBlindspot) or (early and self.gate[left].blocked(now_ns) is not None):
      self._withdrawn_ns = now_ns
      self._crossing = None

  def hold_lane(self, now_ns: int) -> bool:
    return self._withdrawn_ns is not None and 0 <= now_ns - self._withdrawn_ns <= HOLD_LANE_NS

  @property
  def blue_line(self) -> bool:
    return self._blue_latched and self.lane_change_state == LaneChangeState.preLaneChange

  def no_lane(self, left: bool, now_ns: int) -> bool:
    """The lever asked for a lane change to this side, and since then the model has shown no room for a lane there."""
    asked = LaneChangeDirection.left if left else LaneChangeDirection.right
    return (self.lane_change_state == LaneChangeState.preLaneChange and self.lane_change_direction == asked and self.lever_armed
            and now_ns - self._asked_ns >= NO_LANE_FRAMES * DT_MDL * 1e9 and (self.left if left else self.right).narrow_frames >= NO_LANE_FRAMES)

  def _early_occupancy_veto(self, now_ns: int) -> bool:
    if self.lane_change_state != LaneChangeState.laneChangeStarting or self.lane_change_timer >= LANE_CHANGE_START_TIME:
      return False
    return self.gate[self.lane_change_direction == LaneChangeDirection.left].blocked(now_ns) is not None

  def before_inference(self, cs, lever, now_ns: int, *, lateral_active=True, carstate_valid=True, navi=None, radar=None, corner=None) -> None:
    """Veto before modeld samples the previous frame's desire, including its first rising edge.
    A short quiet interval covers a delayed opposite lamp edge when the original side is already masked."""
    if not self.lever_allowed:
      return
    self._held_lamp = getattr(lever, "heldLamp", NONE) if lever is not None else NONE
    cs = self._request(cs, now_ns)
    self._track_push(cs, now_ns)
    paint_ns = getattr(lever, "paintSampleNs", 0) if lever is not None else 0
    fresh_paint = 0 < paint_ns <= now_ns <= paint_ns + 500_000_000
    self._blue_right = fresh_paint and lever.rightPaintColor == 3
    last_check = self._last_check_ns
    self._last_check_ns = now_ns
    last_update = self._previous_update_ns
    model = self._last_model if last_update is not None and 0 <= now_ns - last_update <= DATA_FRESH_NS else None
    if model is None:
      self._unsure_ns = now_ns
    self._blue_left = fresh_paint and lever.leftPaintColor == 3 and not (lever.leftDashed and kerb_lane(model))
    self.gate.update(now_ns, cs, model=model, radar=radar, corner=corner, carstate_valid=carstate_valid)
    if self._early_occupancy_veto(now_ns):
      self._withdraw(now_ns)
      return
    if self.need_torque != 0:
      return
    if (self.lane_change_state == LaneChangeState.laneChangeStarting and not self._start_consumed
        and ((self.lane_change_direction == LaneChangeDirection.left and self._blue_left)
             or (self.lane_change_direction == LaneChangeDirection.right and self._blue_right)
             or self._turn_veto(cs, navi, now_ns))):
      self._cancel()
      return
    if self.lane_change_state != LaneChangeState.off:
      veto = self._opposed(cs)
      if self.lane_change_state == LaneChangeState.laneChangeStarting and not self._start_consumed:
        veto |= self._opposite_torque(now_ns)  # update() would see it only after the model took the first desire
        if self._pushed_against and not veto:  # not yet clear whether it is held: the model must not take the start before it is
          self.lane_change_state = LaneChangeState.preLaneChange
          self._bsm_start_pending = False
          self._set_desire()
      if self._bsm_start_pending:
        # The model has yet to consume this start. Cancel if consent expired between frames.
        since_ns = self._bsm_wait_since_ns
        veto |= (since_ns is None or self._bsm_wait_expired(since_ns, now_ns)
                 or not self._bsm_request_valid(cs, lateral_active, carstate_valid))
      if lever is not None:
        cancel_ns = lever.cancelLeftNs if self.lane_change_direction == LaneChangeDirection.left else lever.cancelRightNs
        veto |= not 0 < lever.sampleNs <= now_ns <= lever.sampleNs + LEVER_FRESH_NS
        # A delayed model frame can outlive the freshness window even though
        # card kept receiving samples. Retain any veto since our last check.
        veto |= cancel_ns > 0 and (0 < last_check < cancel_ns or now_ns - cancel_ns <= LEVER_FRESH_NS)
      if veto:
        self._blocked_until_ns = now_ns + LEVER_FRESH_NS
        if self._target_blindspot(cs):
          self._withdraw(now_ns)
        else:
          self._cancel()
    if now_ns < self._blocked_until_ns or (self._blocked_until_ns and (cs.leftBlinker or cs.rightBlinker)):
      self.prev_one_blinker = True
    else:
      self._blocked_until_ns = 0

  def update(self, carstate, lateral_active, lane_change_prob, model=None, *, now_ns: int | None = None,
             carstate_valid=True, allow_torque_start=True, navi=None, radar=None, corner=None):
    if not self.lever_allowed:
      super().update(carstate, lateral_active, lane_change_prob)
      return
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      self._start_consumed = True
    # modeld calls update only after inference produces output. A skipped frame must keep the first-pulse veto.
    if self._bsm_start_pending:
      self._bsm_start_pending = False
      self._bsm_wait_since_ns = None
    if now_ns is None:
      now_ns = self._frame * round(DT_MDL * 1e9)  # deterministic clock for offline callers
    carstate = self._request(carstate, now_ns)
    self.ask_again = self.push_ignored = False
    was_steering_pressed = self.prev_steering_pressed
    self._previous_update_ns = now_ns
    if self._frame % PARAM_READ_FRAMES == 0:
      self._refresh_settings()
    self._frame += 1

    if not (carstate.leftBlinker or carstate.rightBlinker):
      self._start_veto_latched = self._blue_latched = False
    blue_veto = self.need_torque == 0 and ((carstate.leftBlinker and self._blue_left)
                                          or (carstate.rightBlinker and self._blue_right))
    if self.lane_change_state != LaneChangeState.laneChangeStarting:
      self._blue_latched |= blue_veto
      self._start_veto_latched |= bool(blue_veto or navigation_turn_intent(carstate, navi, now_ns))
    start_veto = self.need_torque == 0 and (self._start_veto_latched or blue_veto or self._turn_veto(carstate, navi, now_ns))

    geometry = trajectories(model) if model is not None else None
    if geometry is not None:
      lines, probs, edges = geometry
      # left: outer laneLines[0], current laneLines[1], edge 0; right: outer 3, current 2, edge 1 (desire_helper.py:391-405)
      self.left.update(lines[0], probs[0], lines[1], edges[0])
      self.right.update(lines[3], probs[3], lines[2], edges[1])
    else:
      self.left.clear_geometry()
      self.right.clear_geometry()
      self._unsure_ns = now_ns

    if not carstate.vEgo >= GAP_SPEED[0]:
      self._unsure_ns = now_ns
    self._last_model = model
    self._track_push(carstate, now_ns)
    self.gate.update(now_ns, carstate, model=model, radar=radar, corner=corner, carstate_valid=carstate_valid)
    self._watch_crossing(carstate, lateral_active, lane_change_prob, now_ns)
    self._prev_lateral_active, prev_lateral_active = lateral_active, self._prev_lateral_active
    if self._early_occupancy_veto(now_ns):
      self._withdraw(now_ns)
      return

    if not carstate.steeringPressed:
      self._pressed_ns = now_ns
    target = self.gate[carstate.leftBlinker]
    blocked = target.blocked(now_ns) is not None
    if blocked:
      self._target_blocked_ns = now_ns
    prev_state = self.lane_change_state
    opposed = self.need_torque == 0 and prev_state != LaneChangeState.off and self._opposed(carstate)
    wait_since_ns = self._bsm_wait_since_ns
    waiting = wait_since_ns is not None
    if wait_since_ns is not None and (
      opposed or not self._bsm_request_valid(carstate, lateral_active, carstate_valid)
      or self._bsm_wait_expired(wait_since_ns, now_ns)
    ):
      # A dark sample satisfies the fresh-edge requirement for a subsequent request.
      self._cancel()
      self.prev_one_blinker = carstate.leftBlinker or carstate.rightBlinker
      return

    lever_request = self.need_torque == 0 and (
      (prev_state == LaneChangeState.off and prev_lateral_active)
      or (prev_state == LaneChangeState.preLaneChange and self.lever_armed)
    )
    pre_min_speed = min(LANE_CHANGE_SPEED_MIN, self._lever_min_speed) if lever_request else LANE_CHANGE_SPEED_MIN
    # Waiting requests and low-speed lever requests still need clear target-side room.
    super()._update(carstate, lateral_active, lane_change_prob, pre_min_speed,
                   allow_torque_start=(allow_torque_start and not blocked and not target.lost_since(self._pressed_ns)
                                       and not blue_veto and not waiting
                                       and not (self.need_torque == 0 and self._sprung_back(carstate.leftBlinker))
                                       and carstate.vEgo >= LANE_CHANGE_SPEED_MIN))
    if prev_state != LaneChangeState.laneChangeStarting and self.lane_change_state == LaneChangeState.laneChangeStarting:
      self._torque_started = True
      self._start_consumed = False
    if opposed:
      if self._target_blindspot(carstate):
        self._withdraw(now_ns)
      else:
        self._cancel()
      return

    if self.need_torque > 0:
      self.lever_armed = False
      return

    if self.need_torque < 0:
      self._off()
      self.lever_armed = False
      self._set_desire()
      return

    state = self.lane_change_state
    if state == LaneChangeState.off:
      self.lever_armed = False
    elif prev_state == LaneChangeState.off and state == LaneChangeState.preLaneChange:
      # A lamp edge while already engaged. Engaging with the lamp already on keeps the stock torque rule.
      self.lever_armed = prev_lateral_active
      self._asked_ns = now_ns
    elif prev_state == LaneChangeState.laneChangeStarting and state == LaneChangeState.preLaneChange:
      # The lever is still held after a change: the next lane needs torque (12.16 next_lane_change).
      self.lever_armed = False

    self.push_ignored = state == LaneChangeState.preLaneChange and carstate.vEgo < LANE_CHANGE_SPEED_MIN
    left = self.lane_change_direction == LaneChangeDirection.left
    # Raw steeringPressed, as 12.16: stock's filtered press (only presses begun after engaging) guards a torque start;
    # for a cancel a press held since before engaging counts too.
    if state in (LaneChangeState.preLaneChange, LaneChangeState.laneChangeStarting) and self._opposite_torque(now_ns):
      # 12.16: torque against the change cancels it; the lamp is ignored until it goes off (stock needs a new edge).
      self._off()
      self.lever_armed = False
    elif state == LaneChangeState.preLaneChange and self.lever_armed:
      side = self.left if left else self.right
      if blocked and not waiting and self._braked(carstate):
        self._cancel()
      elif blocked:
        if not waiting and self._bsm_request_valid(carstate, lateral_active, carstate_valid):
          self._bsm_wait_since_ns = now_ns
        self._bsm_torque_ready = False
      elif prev_state == LaneChangeState.preLaneChange:
        # A waiting request goes by itself once the neighbour was seen leaving. If it only stopped being seen, the driver
        # asks again: a new flick, or deliberate torque at the stock speed. A kept one may also outwait the blind-spot bit.
        ask_again = target.lost_since(self._asked_ns)
        settled = True
        if self.wait_side and self._asked_ns <= self._target_blocked_ns:  # not asked for with the lane clear
          settled = now_ns - self._target_blocked_ns >= GAP_CLEAR_NS
          if ask_again and wait_since_ns is not None and not target.lost_car_since(self._asked_ns):
            outwaited_ns = max(target.seen_ns, self._unsure_ns) + VANISHED_CLEAR_NS
            settled &= now_ns >= outwaited_ns
            ask_again = self._bsm_wait_expired(wait_since_ns, outwaited_ns)  # the request ends before that
          ask_again |= not GAP_SPEED[0] <= carstate.vEgo <= GAP_SPEED[1]
        self.ask_again = bool(self.wait_side and ask_again)
        if not np.isfinite(carstate.vEgo) or carstate.vEgo < LANE_CHANGE_SPEED_MIN:
          self._bsm_torque_ready = False
        elif not carstate.steeringPressed:
          self._bsm_torque_ready = True
        torque_confirmed = (allow_torque_start and self._bsm_torque_ready and not was_steering_pressed and self.steering_pressed
                            and not self._sprung_back(left)
                            and np.isfinite(carstate.steeringTorque) and carstate.vEgo >= LANE_CHANGE_SPEED_MIN
                            and ((carstate.steeringTorque > 0) if left else (carstate.steeringTorque < 0)))
        if carstate.steeringPressed:
          self._bsm_torque_ready = False
        self.push_ignored |= waiting and not side.available_geom
        manual_wait_start = waiting and torque_confirmed and not blue_veto
        if ((not start_veto or manual_wait_start) and side.available_geom and ((settled and not ask_again) or torque_confirmed) and not self._pushed_against
            and self._bsm_request_valid(carstate, lateral_active, carstate_valid)):
          self._torque_started = torque_confirmed
          self._start_consumed = False
          self.lane_change_state = LaneChangeState.laneChangeStarting
          self.lane_change_timer = 0.0
          self._bsm_start_pending = waiting

    self._set_desire()
