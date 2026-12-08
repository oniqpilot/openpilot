"""Overtake assist (expressway, left only): blinker first, then the ordinary lane-change path.

Design: openpilot-lab .work/handoffs/oniqpilot-overtake-design-report.md (§3-§5, §7). Ticket 2 scope.

Ownership split:
  * This module decides WHEN: trigger, gates, the legal blinker lead, timeouts, cooldowns, the strict
    opposite-torque cancel and the pre-crossing abort. It never steers and never writes CAN.
  * The lamp is requested through modelV2.meta.overtakeState (blink_source -> Kick); the Kick process
    alone writes the `overtake_lane_request` journal flag after its own frames were sent.
  * DesireHelper owns motion. It admits the lit left lamp only while that flag is fresh and
    `lamp_admissible` is true, starts only when `start_ok`, and drops the change on `drop_change`.

Everything unknown, stale or non-finite fails closed. Ticks at the modeld rate (DT_MDL, 20 Hz).
"""
import math
import secrets
from dataclasses import dataclass, field

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL

OvertakeState = log.OvertakeState
OvertakeReason = log.OvertakeReason
LaneChangeState = log.LaneChangeState

# §4.2 expressway thresholds (first release, conservative; tuned later from the event log).
SPEED_MIN = 70 * CV.KPH_TO_MS
SPEED_MAX = 100 * CV.KPH_TO_MS
CLASS_SPEED_MIN = 70 * CV.KPH_TO_MS   # §4.1 sanity: above this for CLASS_SPEED_HOLD_S
CLASS_SPEED_HOLD_S = 60.
CLASS_LIMIT_MIN = 80 * CV.KPH_TO_MS   # a known cluster limit below this is not an expressway
DEFICIT = 15 * CV.KPH_TO_MS           # Δ
TRIGGER_HOLD_S = 8.                   # T_hold
LEAD_ACCEL_MAX = 0.3
LEGAL_SIGNAL_M = 100.                 # 시행령 별표 2: 고속도로 100 m before the course change
SIGNAL_MIN_S = 3.0
SIGNAL_TIMEOUT_S = 12.
ADMIT_TIMEOUT_S = 3.                  # lamp requested -> lit and admitted by DesireHelper
# Hard gate failures that also end CHANGING before the crossing. Lane-geometry/lead reasons (roadClass, junction,
# solidLine, leadGone) stay SIGNAL-only: they are judged before the move, not re-read halfway over the line.
CHANGING_HARD = frozenset({'system', 'driverMonitor'})
HDA_READY = 2  # stock HDA_MODE2 at which the ADRV populates its rear zones (rear-detect report §1)
REAR_QUIET_S = 5.                     # T_rear: no left BSD and no rear-zone reading
REAR_READING_M = 0.05                 # corner zone reports 0 with nothing; 0.1-25.0 m with a car (25.0 = distance unknown)
FRONT_GAP_S, FRONT_GAP_M = 1.5, 30.
FRONT_PREDICT_S = 3.
FRONT_ABORT_S = 1.0                   # §3.4 pre-crossing abort
LEFT_LEAD_MARGIN = 10 * CV.KPH_TO_MS
BESIDE_LEAD_M = 15.
LEAD_DRIFT_M = 0.4                    # lead yRel moving left this much within LEAD_DRIFT_S
LEAD_DRIFT_S = 1.
LEAD_LOST_S = 1.
LINE_STABLE_S = 2.
GEOM_STABLE_S = 2.
LANE_WIDTH_MIN = 3.0
EDGE_LANES_MIN = 1.5
CURVATURE_MAX = 1 / 1500.
DRIVER_STEER_QUIET_S = 3.
DRIVER_LEVER_QUIET_S = 5.
DRIVER_PEDAL_QUIET_S = 5.
# Coverage (be honest about it): junction distances exist only while stock navigation has route guidance, and only
# for the junctions it announced (up to 2500 m, carState.vehicleNaviJunctionAheadDistance). Without guidance the gate
# rests on what is known anyway: the expressway class (road_class), Frwinfo (a fork within ~500 m), tunnels, and the
# navigation route-turn distance. An unannounced junction farther than ~500 m is not seen.
JUNCTION_MIN_M = 1500.
ROUTE_EXIT_MIN_M = 2000.
COOLDOWN_LANE_CHANGE_S = 20.
COOLDOWN_CANCEL_S = 180.
COOLDOWN_OVERTAKE_S = 90.
COOLDOWN_ATTEMPT_S = 30.              # after any ended attempt (abort/return/timeout); the trigger must also re-hold
CANCEL_WINDOW_S = 600.
CANCELS_PER_DRIVE_OFF = 2
DISPLAY_HOLD_S = 2.                   # cancelled/aborted stay visible this long with their reason (ticket 3 contract)

# §5 strict cancel. modeld runs at 20 Hz, so "held >= 0.15 s" is 3 consecutive modeld frames of an opposite
# steeringPressed (which itself already needs > 5 frames at 100 Hz), and "|torque| >= 1.6 x threshold for 2
# consecutive frames" is 2 consecutive modeld frames (0.1 s) of opposite torque at or above STRONG_TORQUE.
CANCEL_HOLD_FRAMES = 3
STRONG_TORQUE = 400.
STRONG_FRAMES = 2
EXPLICIT_PRESS_S = 0.3
EXPLICIT_ANGLE_DEG = 2.

ACTIVE = (OvertakeState.armed, OvertakeState.signal, OvertakeState.changing)
HARD = ('roadClass', 'junction', 'solidLine', 'lateralLost', 'driverMonitor', 'leadGone', 'system')


def finite(*values):
  return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values)


@dataclass(frozen=True)
class Target:
  d_rel: float
  v_rel: float
  v_lead: float = float('nan')


@dataclass(frozen=True)
class Lead:
  status: bool
  d_rel: float = float('nan')
  y_rel: float = float('nan')
  v_lead: float = float('nan')
  a_lead: float = float('nan')


@dataclass(frozen=True)
class OvertakeInputs:
  """One modeld frame. Speeds in m/s, distances in m. None means unknown."""
  now: float
  mono_ns: int = 0
  enabled: bool = False               # OvertakeAssistHighway and OvertakeKickVerified (the lock)
  kick_ready: bool = False            # Kick configured + CanfdBlinkerKick + AutoBlinkerControl == 2
  v_ego: float = float('nan')
  v_cruise: float = float('nan')
  speed_limit: float | None = None    # cluster limit; not decoded on the device yet (ticket 5)
  long_active: bool = False
  lat_active: bool = False
  drive: bool = False
  can_valid: bool = False
  sensors_valid: bool = False
  trailer: bool = True
  radar_valid: bool = False
  dm_alert: bool = True
  steering_pressed: bool = False
  steering_torque: float = 0.
  steering_angle: float = 0.
  brake: bool = False
  gas: bool = False
  lever: bool = False
  lever_right: bool = False           # the driver asked for the other side: stalk right or a right counter step
  lamps_dark: bool = False            # neither lamp lit and no other indication owns the lamps
  lead: Lead = field(default_factory=lambda: Lead(False))
  left_targets: tuple = ()            # Target(dRel, vRel, vLead) of every left radar target
  bsd_fresh: bool = False             # OEM BSD frame (0x1BA) fresh
  left_bsd: bool = True
  left_rear_d: float = float('nan')     # logged only; admission uses the zone flags below
  left_zone_valid: bool = False       # carState.leftRearZoneValid: every discovered rear display source fresh
  left_zone_clear: bool = False       # carState.leftRearZoneClear: valid and exactly "nothing" (silence is never clear)
  right_zone_valid: bool = False
  right_zone_clear: bool = False
  hda_mode: int = 0                   # carState.adrvHdaMode (stock HDA_MODE2); rear zones are populated mainly at 2
  stock_lc_msg: int = 0               # carState.adrvLaneChangeMsg; logged only until field data shows its meaning
  left_line: int = -1                 # carState.leftLaneLine (colour*10 + type) while its marking frame is fresh, else -1
  left_geom: bool = False
  left_last_lane: bool = True
  left_lane_width: float = float('nan')
  left_edge_dist: float = float('nan')
  curvature_max: float = float('nan') # max |curvature| now and over the next 4 s of the model plan
  motorway: bool = False              # fresh stock 0x4A3 LinkClass 1
  nav_road_category: int | None = None  # carrotNavi roadCategory when fresh and valid
  tunnel: bool = True
  school_zone: bool = True
  fork_info: int = -1                 # 0x4A3 Frwinfo, 0 = none
  junction_distance: float | None = None  # stock-navi distance to the next junction/taper when one is announced
  route_turn_distance: float | None = None  # navigation turn/exit distance when the route has one
  place: tuple | None = None          # coarse position cell for the per-drive cancel suppression


class TorqueCancel:
  """Opposite-torque cancel for overtake-origin maneuvers only; ordinary lane changes keep their rule."""
  def __init__(self, left=True):
    self.left = left
    self.press_frames = 0
    self.strong_frames = 0
    self.press_s = 0.
    self.peak = 0.
    self.angle_start = None
    self.angle_against = 0.
    self.last_angle = None

  def opposite(self, torque):
    return torque < 0 if self.left else torque > 0

  def update(self, pressed, torque, angle):
    opposite = finite(torque) and self.opposite(torque)
    if pressed and opposite:
      self.press_frames += 1
      self.press_s += DT_MDL
    else:
      self.press_frames = 0
    self.strong_frames = self.strong_frames + 1 if opposite and abs(torque) >= STRONG_TORQUE else 0
    if opposite and (pressed or self.strong_frames):
      self.peak = max(self.peak, abs(torque))
      if self.angle_start is None and finite(angle):
        self.angle_start = self.last_angle if self.last_angle is not None else angle  # the angle before the press
    if self.angle_start is not None and finite(angle):
      self.angle_against = max(self.angle_against, (self.angle_start - angle) if self.left else (angle - self.angle_start))
    if finite(angle) and self.angle_start is None:
      self.last_angle = angle
    return self.press_frames >= CANCEL_HOLD_FRAMES or self.strong_frames >= STRONG_FRAMES

  def label(self):
    return 'explicit' if self.press_s >= EXPLICIT_PRESS_S or self.angle_against >= EXPLICIT_ANGLE_DEG else 'short'


class Held:
  """Seconds a condition has held continuously (0 while false)."""
  def __init__(self):
    self.since = None

  def update(self, now, value):
    self.since = (self.since if self.since is not None else now) if value else None
    return now - self.since if self.since is not None else 0.


class OvertakeAssist:
  def __init__(self, sink=None):
    self.sink = sink                  # called with one finished event dict (ticket 6 schema)
    self.state = OvertakeState.off
    self.reason = OvertakeReason.none
    self.state_since = 0.
    self.start_ok = False
    self.drop_change = False
    self.gates_ok = False
    self.blocked_by = ''
    self.trigger = Held()
    self.class_speed = Held()
    self.line_ok = Held()
    self.geom_ok = Held()
    self.rear_quiet = Held()
    self.zones_alive = False  # R4: a rear zone produced a reading this drive, so its "nothing" is believable
    self.lead_lost = Held()
    self.last_steer = self.last_lever = self.last_pedal = -1e9
    self.last_lane_change = -1e9
    self.last_overtake = -1e9
    self.last_cancel = -1e9
    self.last_attempt_end = -1e9
    self.cancels = []
    self.cancel_places = set()
    self.off_for_drive = False
    self.signal_distance = 0.
    self.cancel = TorqueCancel()
    self.crossed = False
    self.lead_y = []
    self.event = None
    self.inputs = None
    self.lc_state = LaneChangeState.off

  # ── gates ──
  def road_class(self, i):
    """Expressway when every available source agrees. 0x162 (cluster limit) is optional until ticket 5."""
    if not i.motorway:
      return False
    if i.nav_road_category is not None and i.nav_road_category not in (0, 1):
      return False  # second source disagrees -> UNKNOWN
    if i.speed_limit is not None and not (finite(i.speed_limit) and i.speed_limit >= CLASS_LIMIT_MIN):
      return False
    return self.class_speed.since is not None and i.now - self.class_speed.since >= CLASS_SPEED_HOLD_S

  def junction_near(self, i):
    if i.tunnel or i.school_zone or i.fork_info != 0:
      return True
    if i.junction_distance is not None and not (finite(i.junction_distance) and i.junction_distance >= JUNCTION_MIN_M):
      return True
    return i.route_turn_distance is not None and not (finite(i.route_turn_distance) and i.route_turn_distance >= ROUTE_EXIT_MIN_M)

  @staticmethod
  def line_dashed_white(raw):
    return isinstance(raw, int) and raw == 10  # white (1x) + dashed (x0); solid/double/yellow/blue/unknown fail

  @staticmethod
  def line_solid(raw):
    return isinstance(raw, int) and raw >= 0 and raw % 10 != 0

  def rear_reading(self, i):
    """Anything but fresh, live evidence of an empty left rear counts as a reading (rear-detect report, R1-R5):
    stale/absent BSD, a lit BSD, an invalid or non-empty left zone, or the stock HDA not ready (zones unpopulated)."""
    return not i.bsd_fresh or i.left_bsd or not i.left_zone_clear or i.hda_mode != HDA_READY

  def zone_reading(self, i):
    return i.hda_mode == HDA_READY and ((i.left_zone_valid and not i.left_zone_clear) or
                                        (i.right_zone_valid and not i.right_zone_clear))

  def front_left(self, i, gap_s=FRONT_GAP_S, gap_m=FRONT_GAP_M, project=True):
    if not i.radar_valid or not finite(i.v_ego):
      return False
    need = max(gap_s * i.v_ego, gap_m)
    left_lead = None
    for t in i.left_targets:
      if not finite(t.d_rel, t.v_rel):
        return False
      if t.d_rel <= 0:
        continue  # rear admission is BSD/zones, never radar rear distance
      if t.d_rel < need or (project and t.d_rel + t.v_rel * FRONT_PREDICT_S < need):
        return False
      if left_lead is None or t.d_rel < left_lead.d_rel:
        left_lead = t
    if project and left_lead is not None and i.lead.status:
      v_left = left_lead.v_lead if finite(left_lead.v_lead) else i.v_ego + left_lead.v_rel
      if not finite(v_left, i.lead.v_lead) or v_left < i.lead.v_lead + LEFT_LEAD_MARGIN:
        return False
    return True

  def v_target(self, i):
    if not finite(i.v_cruise) or i.v_cruise <= 0:
      return float('nan')
    limit = i.speed_limit if i.speed_limit is not None and finite(i.speed_limit) and i.speed_limit > 0 else math.inf
    return min(i.v_cruise, limit)

  def trigger_now(self, i):
    lead, v_target = i.lead, self.v_target(i)
    return (i.long_active and i.lat_active and lead.status and finite(lead.d_rel, lead.v_lead, lead.a_lead, i.v_ego, v_target) and
            lead.d_rel <= max(3.0 * i.v_ego, 40.) and lead.v_lead <= v_target - DEFICIT and
            i.v_ego <= v_target - DEFICIT / 2 and lead.a_lead < LEAD_ACCEL_MAX)

  def lead_behaviour(self, i):
    lead = i.lead
    if not lead.status or not finite(lead.d_rel, lead.y_rel):
      return False
    if self.lead_y and lead.y_rel - min(y for _, y in self.lead_y) > LEAD_DRIFT_M:
      return False  # drifting left: likely overtaking itself (22조①)
    return not any(finite(t.d_rel) and abs(t.d_rel - lead.d_rel) < BESIDE_LEAD_M for t in i.left_targets)

  def gates(self, i, phase):
    """(all_ok, hard_reason). hard_reason is set only for conditions that end a SIGNAL (§3.3)."""
    if not (i.enabled and i.kick_ready and i.drive and i.can_valid and i.sensors_valid and not i.trailer and i.radar_valid):
      return False, 'system'
    if not i.lat_active:
      return False, 'lateralLost'
    if i.dm_alert:
      return False, 'driverMonitor'
    if not self.road_class(i):
      return False, 'roadClass'
    if self.junction_near(i):
      return False, 'junction'
    if self.line_solid(i.left_line):
      return False, 'solidLine'
    lead_ok = i.lead.status and finite(i.lead.v_lead, i.v_ego)
    if phase != 'watch' and self.lead_lost.since is not None and i.now - self.lead_lost.since >= LEAD_LOST_S:
      return False, 'leadGone'
    if phase != 'watch' and lead_ok and i.lead.v_lead > self.v_target(i) - DEFICIT / 2:
      return False, 'leadGone'  # the lead pulled away: the deficit fell below Δ/2
    checks = (
      ('speed', finite(i.v_ego) and SPEED_MIN <= i.v_ego <= SPEED_MAX),
      ('line', self.line_ok.since is not None and i.now - self.line_ok.since >= LINE_STABLE_S),
      ('geometry', self.geom_ok.since is not None and i.now - self.geom_ok.since >= GEOM_STABLE_S),
      ('rear', self.zones_alive and self.rear_quiet.since is not None and i.now - self.rear_quiet.since >= REAR_QUIET_S),
      ('front', self.front_left(i)),
      ('lead', self.lead_behaviour(i)),
      ('curvature', finite(i.curvature_max) and i.curvature_max <= CURVATURE_MAX),
    )
    for name, ok in checks:
      if not ok:
        self.blocked_by = name
        return False, None
    self.blocked_by = ''
    return True, None

  def driver_quiet(self, i):
    return (i.now - self.last_steer >= DRIVER_STEER_QUIET_S and i.now - self.last_lever >= DRIVER_LEVER_QUIET_S and
            i.now - self.last_pedal >= DRIVER_PEDAL_QUIET_S)

  def cooldown_ok(self, i):
    return (not self.off_for_drive and i.now - self.last_lane_change >= COOLDOWN_LANE_CHANGE_S and
            i.now - self.last_cancel >= COOLDOWN_CANCEL_S and i.now - self.last_overtake >= COOLDOWN_OVERTAKE_S and
            i.now - self.last_attempt_end >= COOLDOWN_ATTEMPT_S and
            (i.place is None or i.place not in self.cancel_places))

  # ── tick ──
  def pre(self, i: OvertakeInputs):
    """Before DesireHelper.update. Uses the previous frame's DesireHelper result (see post)."""
    self.inputs = i
    self.start_ok = self.drop_change = False
    self._track(i)
    if not i.enabled:
      if self.state in ACTIVE:
        self._end(i, OvertakeState.aborted, 'system')
      elif self.state not in (OvertakeState.cancelled, OvertakeState.aborted) or i.now - self.state_since >= DISPLAY_HOLD_S:
        self._finish_display(i)
        self._set(i, OvertakeState.off)
      return

    ok, hard = self.gates(i, 'watch' if self.state in (OvertakeState.off, OvertakeState.watch) else 'active')
    self.gates_ok = ok
    s = self.state
    if s == OvertakeState.off:
      self._set(i, OvertakeState.watch)
    elif s in (OvertakeState.cancelled, OvertakeState.aborted, OvertakeState.passing):
      self._measure_cancel(i)
      if i.now - self.state_since >= DISPLAY_HOLD_S:
        self._finish_display(i)
        self._set(i, OvertakeState.watch)
    elif s == OvertakeState.watch:
      held = self.trigger.since is not None and i.now - self.trigger.since >= TRIGGER_HOLD_S
      if held and ok and self.driver_quiet(i) and self.cooldown_ok(i) and i.lamps_dark and self.lc_state == LaneChangeState.off:
        self._begin(i)
    elif s == OvertakeState.armed:
      if hard:
        self._end(i, OvertakeState.aborted, hard)
      elif i.lever:
        self._end(i, OvertakeState.aborted, 'system')
      elif i.now - self.state_since >= ADMIT_TIMEOUT_S:
        self._end(i, OvertakeState.aborted, 'system')  # lamp never lit / not admitted
    elif s == OvertakeState.signal:
      if self.cancel.update(i.steering_pressed, i.steering_torque, i.steering_angle):
        self._cancelled(i, 'torqueSignal', 'signal')
      elif hard:
        self._end(i, OvertakeState.aborted, hard)
      elif i.lever:
        self._end(i, OvertakeState.aborted, 'system')  # the driver's lever wins
      elif i.now - self.state_since >= SIGNAL_TIMEOUT_S:
        self._end(i, OvertakeState.aborted, 'timeout')
      else:
        self.start_ok = ok and self.signal_distance >= LEGAL_SIGNAL_M and i.now - self.state_since >= SIGNAL_MIN_S
    elif s == OvertakeState.changing:
      if self.cancel.update(i.steering_pressed, i.steering_torque, i.steering_angle):
        self._cancelled(i, 'torqueLate' if self.crossed else 'torqueMoving', 'late' if self.crossed else 'moving')
      elif i.lever_right:
        self._end(i, OvertakeState.aborted, 'system')  # the driver asked for the other side: drop the whole change
      elif not self.crossed and hard in CHANGING_HARD:
        self._end(i, OvertakeState.aborted, hard)  # system/driver-monitor failure before the crossing: go back
      elif not self.crossed and (self.rear_reading(i) or not self.front_left(i, FRONT_ABORT_S, 0., project=False)):
        self._end(i, OvertakeState.aborted, 'rear' if self.rear_reading(i) else 'front')
        self.drop_change = True
      elif not i.lat_active:
        self._end(i, OvertakeState.aborted, 'lateralLost')

  def post(self, origin, lc_state, crossing_since, lc_end=None):
    """After DesireHelper.update: origin = DesireHelper latched this overtake's lamp; lc_end = how DesireHelper ended
    the lane change on this frame ('finished', 'timeout' or None)."""
    i = self.inputs
    if i is None:
      return
    self.lc_state = lc_state
    if lc_state in (LaneChangeState.laneChangeStarting, LaneChangeState.laneChangeFinishing):
      self.last_lane_change = i.now
    s = self.state
    if s == OvertakeState.armed and origin and lc_state == LaneChangeState.preLaneChange:
      self._set(i, OvertakeState.signal)
      self.signal_distance = 0.
      self._stamp('signal', i)
    elif s == OvertakeState.signal:
      if origin and lc_state == LaneChangeState.laneChangeStarting:
        self._set(i, OvertakeState.changing)
        self.last_overtake = i.now
        self._stamp('start', i)
        self.event['ctx_start'] = self.context(i)
      elif not origin or lc_state == LaneChangeState.off:
        self._end(i, OvertakeState.aborted, 'system', outcome='interrupted')
    elif s == OvertakeState.changing:
      if not self.crossed and crossing_since >= 0:
        self.crossed = True
        self._stamp('crossing', i)
      if not origin or lc_state == LaneChangeState.off:
        if lc_state == LaneChangeState.off and self.crossed and lc_end == 'finished':
          self._set(i, OvertakeState.passing)
          self._close(i, 'completed')
        elif lc_end == 'timeout':
          self._end(i, OvertakeState.aborted, 'timeout')  # crossed or not, the change never finished
        else:
          self._end(i, OvertakeState.aborted, 'system', outcome='interrupted')

  @property
  def lamp_admissible(self):
    return self.state in ACTIVE

  # ── internals ──
  def _track(self, i):
    self.trigger.update(i.now, self.trigger_now(i))
    self.class_speed.update(i.now, i.motorway and finite(i.v_ego) and i.v_ego > CLASS_SPEED_MIN)
    self.line_ok.update(i.now, self.line_dashed_white(i.left_line))
    self.geom_ok.update(i.now, i.left_geom and not i.left_last_lane and finite(i.left_lane_width, i.left_edge_dist) and
                        i.left_lane_width >= LANE_WIDTH_MIN and i.left_edge_dist >= EDGE_LANES_MIN * i.left_lane_width)
    self.rear_quiet.update(i.now, not self.rear_reading(i))
    self.zones_alive |= self.zone_reading(i)
    self.lead_lost.update(i.now, not i.lead.status)
    if i.steering_pressed:
      self.last_steer = i.now
    if i.lever:
      self.last_lever = i.now
    if i.brake or i.gas:
      self.last_pedal = i.now
    self.lead_y = [(t, y) for t, y in self.lead_y if i.now - t <= LEAD_DRIFT_S]
    if i.lead.status and finite(i.lead.y_rel):
      self.lead_y.append((i.now, i.lead.y_rel))
    else:
      self.lead_y = []
    if self.state == OvertakeState.signal and finite(i.v_ego):
      self.signal_distance += max(i.v_ego, 0.) * DT_MDL
    if self.event is not None and self.state in (OvertakeState.signal, OvertakeState.changing):
      self.event['brake_during'] |= bool(i.brake)
      if self.state == OvertakeState.changing:
        near = self.event['near_miss']
        near['bsd'] |= bool(i.left_bsd)
        if (i.left_zone_valid and not i.left_zone_clear) or (finite(i.left_rear_d) and i.left_rear_d > REAR_READING_M):
          near['zone'] = True
        if finite(i.left_rear_d) and i.left_rear_d > REAR_READING_M:
          near['min_rear_d'] = i.left_rear_d if near['min_rear_d'] is None else min(near['min_rear_d'], i.left_rear_d)

  def _measure_cancel(self, i):
    """Keep measuring a cancel press through the display hold so its label (§5) is honest."""
    if self.state != OvertakeState.cancelled or self.event is None:
      return
    if i.steering_pressed and finite(i.steering_torque) and self.cancel.opposite(i.steering_torque):
      self.cancel.press_s += DT_MDL
      self.cancel.peak = max(self.cancel.peak, abs(i.steering_torque))
    if self.cancel.angle_start is not None and finite(i.steering_angle):
      d = (self.cancel.angle_start - i.steering_angle) if self.cancel.left else (i.steering_angle - self.cancel.angle_start)
      self.cancel.angle_against = max(self.cancel.angle_against, d)

  def _set(self, i, state, reason='none'):
    if state != self.state:
      if self.state in ACTIVE and state not in ACTIVE:
        self.last_attempt_end = i.now
        self.trigger.since = None  # a new attempt needs a fresh T_hold
      self.state, self.state_since = state, i.now
    self.reason = getattr(OvertakeReason, reason)

  def _begin(self, i):
    self._set(i, OvertakeState.armed)
    self.cancel = TorqueCancel(left=True)
    self.crossed = False
    self.event = {
      # A random id: one built from the timestamp would tie the cloud copy to the drive's recorded frames.
      'v': 1, 'id': secrets.token_hex(8), 'road_class': 'highway', 'route': None,
      't': {'armed': i.mono_ns or None, 'signal': None, 'start': None, 'crossing': None, 'end': None},
      'ctx_armed': self.context(i), 'ctx_start': None, 'outcome': None, 'cancel': None, 'abort_reason': None,
      'brake_during': False, 'near_miss': {'bsd': False, 'zone': False, 'min_rear_d': None}, 'wall_time': None,
      # True when the wheels had started toward the target lane and the change was dropped before the crossing:
      # the model steers back to the origin lane (an expected, human-like outcome, not a failure).
      'returned': False,
    }

  def _stamp(self, key, i):
    if self.event is not None:
      self.event['t'][key] = i.mono_ns or None

  def _cancelled(self, i, reason, phase):
    self.drop_change = True
    self._mark_return()
    self._set(i, OvertakeState.cancelled, reason)
    self.last_cancel = i.now
    self.cancels = [t for t in self.cancels if i.now - t < CANCEL_WINDOW_S] + [i.now]
    if len(self.cancels) >= CANCELS_PER_DRIVE_OFF:
      self.off_for_drive = True
    if i.place is not None:
      self.cancel_places.add(i.place)
    if self.event is not None:
      self.event['outcome'] = 'cancelled'
      self.event['cancel'] = {'phase': phase}
      self._stamp('end', i)

  def _end(self, i, state, reason, outcome=None):
    self.drop_change = True
    self._mark_return()
    self._set(i, state, reason)
    self._close(i, outcome or ('timeout' if reason == 'timeout' else 'aborted'), reason)

  def _mark_return(self):
    if self.event is not None and self.state == OvertakeState.changing and not self.crossed:
      self.event['returned'] = True

  def _close(self, i, outcome, reason=None):
    if self.event is None:
      return
    self.event['outcome'] = outcome
    self.event['abort_reason'] = reason if outcome in ('aborted', 'interrupted') else None
    self._stamp('end', i)
    if outcome != 'cancelled':
      self._emit()

  def _finish_display(self, i):
    if self.event is not None and self.event.get('outcome') == 'cancelled':
      self.event['cancel'].update(torque_peak=round(self.cancel.peak, 1), duration_s=round(self.cancel.press_s, 2),
                                  label_quality=self.cancel.label())
      self._emit()

  def _emit(self):
    event, self.event = self.event, None
    if event is not None and self.sink is not None:
      try:
        self.sink(event)
      except Exception:
        pass

  @staticmethod
  def context(i):
    lead = i.lead
    left_lead = min((t for t in i.left_targets if finite(t.d_rel) and t.d_rel > 0), key=lambda t: t.d_rel, default=None)
    r = lambda v: round(v, 2) if finite(v) else None  # noqa: E731
    return {
      'v_ego': r(i.v_ego), 'v_cruise': r(i.v_cruise), 'speed_limit': r(i.speed_limit) if i.speed_limit is not None else None,
      'motorway': i.motorway, 'nav_road_category': i.nav_road_category, 'fork_info': i.fork_info,
      'junction_distance': r(i.junction_distance) if i.junction_distance is not None else None,
      'route_turn_distance': r(i.route_turn_distance) if i.route_turn_distance is not None else None,
      'lead': {'status': lead.status, 'd_rel': r(lead.d_rel), 'v_lead': r(lead.v_lead), 'a_lead': r(lead.a_lead)},
      'left_lead': {'d_rel': r(left_lead.d_rel), 'v_rel': r(left_lead.v_rel)} if left_lead else None,
      'left_bsd': i.left_bsd, 'bsd_fresh': i.bsd_fresh, 'left_rear_d': r(i.left_rear_d),
      'left_zone_valid': i.left_zone_valid, 'left_zone_clear': i.left_zone_clear, 'hda_mode': i.hda_mode,
      'stock_lc_msg': i.stock_lc_msg,
      'left_line': i.left_line, 'left_lane_width': r(i.left_lane_width), 'left_edge_dist': r(i.left_edge_dist),
      'curvature_max': r(i.curvature_max), 'dm_alert': i.dm_alert, 'place': list(i.place) if i.place else None,
    }
