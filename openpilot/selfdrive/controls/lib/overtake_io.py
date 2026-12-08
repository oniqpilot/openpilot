"""modeld glue for overtake assist: message -> OvertakeInputs, the settings lock, and the per-event log (§7).

overtake.py stays pure; everything that touches cereal messages, Params or the filesystem is here.
"""
import datetime
import json
import math
import os
import queue
import threading
import time

from openpilot.common.constants import CV
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.controls.lib.overtake import Lead, OvertakeInputs, Target

EVENTS_DIR = '/data/media/0/overtake'
EVENTS_FILE = 'events.jsonl'
EVENTS_CAP_BYTES = 20 * 1024 * 1024
FRESH_S = .35
NAVI_TIMEOUT_S = 2.0
NAVI_ROAD_TIMEOUT_S = 10.0
PLAN_HORIZON_S = 4.0
PLACE_DEG = 1e-3  # ~100 m cells for the per-drive cancel suppression
LANE_LINE_FRESH_S = .25  # a new OEM marking frame within this much of modeld's clock (see LaneMarking)


def _fresh(sm, name, now, limit=FRESH_S):
  try:
    return bool(sm.valid[name] and sm.alive[name] and 0 <= now - sm.recv_time[name] < limit)
  except (KeyError, AttributeError, TypeError):
    return False


def _finite(v):
  return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def nav_road_category(sm, now):
  """carrotNavi roadCategory when fresh and marked valid, else None (unknown, not 'not an expressway')."""
  try:
    if not (sm.seen['carrotNavi'] and sm.valid['carrotNavi'] and sm.alive['carrotNavi']):
      return None
    if not 0 <= now - sm.recv_time['carrotNavi'] <= NAVI_TIMEOUT_S:
      return None
    navi = sm['carrotNavi']
    lane = navi.laneCurrent
    if navi.schemaVersion != 1 or not navi.connected or not navi.sessionId:
      return None
    if not (lane.meta.present and lane.roadCategoryValid and lane.meta.receivedMonoTimeNanos > 0 and
            0 <= now - lane.meta.receivedMonoTimeNanos / 1e9 <= NAVI_ROAD_TIMEOUT_S):
      return None
    return int(lane.roadCategory)
  except (AttributeError, KeyError, TypeError, ValueError):
    return None


class LaneMarking:
  """carState.leftLaneLine only while its OEM marking frame is current, else -1 (unknown). carState keeps the last
  decoded marking when the camera frame stops, so a fresh carState alone is no evidence.

  laneLineInfoMonoTime is a CAN receive stamp on the boot clock (pandad, CLOCK_BOOTTIME); modeld's `now` is
  time.monotonic(), and carState.logMonoTime is too (Python messaging). The clocks differ by a boot offset and by any
  suspend, so the stamp is never compared with `now`: the marking is current while the stamp last changed (a new
  frame arrived) within LANE_LINE_FRESH_S of modeld's own clock. The first stamp seen tells nothing about its age, and
  neither does a stamp seen after a gap in the ticks longer than LANE_LINE_FRESH_S (a model stall): carState may have
  cached a frame that arrived during the gap and has expired since, so the tracker starts over."""
  def __init__(self):
    self.stamp, self.changed_at, self.ticked_at = 0, None, None

  def left_line(self, cs, now):
    gap = self.ticked_at is None or not 0 <= now - self.ticked_at <= LANE_LINE_FRESH_S
    self.ticked_at = now
    try:
      stamp, line = int(cs.laneLineInfoMonoTime), int(cs.leftLaneLine)
    except (AttributeError, TypeError, ValueError):
      stamp, line = 0, -1
    if stamp <= 0 or gap:
      self.stamp, self.changed_at = max(stamp, 0), None
      return -1
    if stamp != self.stamp:
      self.changed_at = now if self.stamp else None
      self.stamp = stamp
    if self.changed_at is not None and 0 <= now - self.changed_at <= LANE_LINE_FRESH_S:
      return line
    return -1


def curvature_ahead(model, v_ego, t_idxs, horizon=PLAN_HORIZON_S):
  """max |yaw rate| / v over the model plan up to `horizon` seconds; NaN when the plan is missing."""
  try:
    z = model.orientationRate.z
    rates = [abs(float(z[i])) for i, t in enumerate(t_idxs) if t <= horizon and i < len(z)]
  except (AttributeError, TypeError, ValueError):
    return float('nan')
  if not rates or not _finite(v_ego) or not all(_finite(r) for r in rates):
    return float('nan')
  return max(rates) / max(v_ego, 5.)


def _target(lead):
  return Target(float(lead.dRel), float(lead.vRel), float(lead.vLead))


class StalkPresses:
  """A press that reached carState only as a stalk-counter step (press and release between model frames, lever and
  direction already neutral) is still driver input: it ends the overtake and hands the request over (§5).
  update() returns the sides that stepped since the last frame: 1 left, 2 right, 3 both, 0 none."""
  def __init__(self):
    self.last = None

  def update(self, cs):
    try:
      counts = (int(cs.leftBlinkerStalkCount), int(cs.rightBlinkerStalkCount))
    except (AttributeError, TypeError, ValueError):
      return 0
    last, self.last = self.last, counts
    if last is None:
      return 0
    return (1 if counts[0] != last[0] else 0) | (2 if counts[1] != last[1] else 0)


def build_inputs(sm, now, *, dh, model, enabled, kick_ready, t_idxs, stalk=None, marking=None):
  """One frame of OvertakeInputs from modeld's SubMaster and the DesireHelper of the previous frame."""
  cs, cc, ss = sm['carState'], sm['carControl'], sm['selfdriveState']
  radar, dm, nav = sm['radarState'], sm['driverMonitoringState'], sm['carrotMan']
  car_fresh = _fresh(sm, 'carState', now) and _fresh(sm, 'carControl', now)
  radar_ok = _fresh(sm, 'radarState', now)
  if radar_ok:
    e = radar.radarErrors
    radar_ok = not (e.canError or e.radarFault or e.wrongConfig or e.radarUnavailableTemporary)
  lead_msg = radar.leadOne
  lead = Lead(bool(lead_msg.status), float(lead_msg.dRel), float(lead_msg.yRel), float(lead_msg.vLead),
              float(lead_msg.aLeadK)) if radar_ok and lead_msg.status else Lead(False)
  targets = tuple(_target(t) for t in (*radar.leadsLeft, radar.leadLeft) if t.status) if radar_ok else ()
  driver_valid = bool(getattr(cs, 'turnSignalDriverValid', False))
  pressed = stalk.update(cs) if stalk is not None else 0
  lever = (not driver_valid or bool(getattr(cs, 'blinkerLever', 0)) or getattr(cs, 'turnSignalDriverDirection', 0) != 0 or
           bool(pressed))
  # A right counter edge is a recorded press on its own, even when this frame's direction sample is invalid.
  lever_right = (driver_valid and getattr(cs, 'turnSignalDriverDirection', 0) == 2) or bool(pressed & 2)
  gps = getattr(cs, 'vehicleGps', None)
  place = None
  if gps is not None and getattr(gps, 'valid', False) and _finite(gps.latitude) and _finite(gps.longitude):
    place = (round(gps.latitude / PLACE_DEG), round(gps.longitude / PLACE_DEG))
  junction = None
  if getattr(cs, 'vehicleNaviJunctionType', 0) != 0:
    junction = float(cs.vehicleNaviJunctionDistance)
  ahead = float(getattr(cs, 'vehicleNaviJunctionAheadDistance', -1.))
  if not math.isfinite(ahead) or ahead >= 0:  # NaN fails the gate below; -1 = none announced
    junction = ahead if junction is None else min(junction, ahead)
  route_turn = None
  if _fresh(sm, 'carrotMan', now, 1.0) and nav.xTurnInfo > 0 and nav.xDistToTurn > 0:
    route_turn = float(nav.xDistToTurn)
  mask = int(dh.boundary_indicator.blocked) if dh is not None else 1
  left = dh.left if dh is not None else None
  v_ego = float(cs.vEgo)
  return OvertakeInputs(
    now=now, mono_ns=int(sm.logMonoTime['carState']), enabled=enabled, kick_ready=kick_ready,
    v_ego=v_ego, v_cruise=float(cs.vCruise) * CV.KPH_TO_MS, speed_limit=None,
    long_active=bool(ss.active) and bool(cc.longActive) and _fresh(sm, 'selfdriveState', now),
    lat_active=bool(cc.latActive),
    drive=str(cs.gearShifter) == 'drive', can_valid=bool(cs.canValid) and car_fresh,
    sensors_valid=not getattr(cs, 'vehicleSensorsInvalid', True), trailer=bool(cs.trailerConnected), radar_valid=radar_ok,
    dm_alert=not _fresh(sm, 'driverMonitoringState', now, 1.0) or str(dm.alertLevel) != 'none',
    steering_pressed=bool(cs.steeringPressed), steering_torque=float(cs.steeringTorque), steering_angle=float(cs.steeringAngleDeg),
    brake=bool(cs.brakePressed), gas=bool(cs.gasPressed), lever=lever, lever_right=lever_right,
    lamps_dark=not cs.leftBlinker and not cs.rightBlinker and mask == 0,
    lead=lead, left_targets=targets,
    bsd_fresh=bool(getattr(cs, 'tbtRearInputsAvailable', False)), left_bsd=bool(cs.leftBlindspot),
    left_rear_d=float(cs.leftRearLongDist), left_line=marking.left_line(cs, now) if marking is not None else -1,
    left_zone_valid=bool(getattr(cs, 'leftRearZoneValid', False)) and car_fresh,
    left_zone_clear=bool(getattr(cs, 'leftRearZoneClear', False)) and car_fresh,
    right_zone_valid=bool(getattr(cs, 'rightRearZoneValid', False)) and car_fresh,
    right_zone_clear=bool(getattr(cs, 'rightRearZoneClear', False)) and car_fresh,
    hda_mode=int(getattr(cs, 'adrvHdaMode', 0)) if car_fresh else 0,
    stock_lc_msg=int(getattr(cs, 'adrvLaneChangeMsg', 0)),
    left_geom=bool(left is not None and left.lane_change_available_geom),
    left_last_lane=bool(left is None or dh._is_last_lane(left)),
    left_lane_width=float(left.lane_width) if left is not None else float('nan'),
    left_edge_dist=float(left.dist_to_edge) if left is not None else float('nan'),
    curvature_max=curvature_ahead(model, v_ego, t_idxs),
    motorway=bool(getattr(cs, 'naviMotorway', False)), nav_road_category=nav_road_category(sm, now),
    tunnel=bool(getattr(cs, 'naviTunnel', True)), school_zone=bool(getattr(cs, 'schoolZoneActive', True)),
    fork_info=int(getattr(cs, 'vehicleNaviFrwInfo', -1)), junction_distance=junction, route_turn_distance=route_turn,
    place=place,
  )


# Ticket 1 (carrot server features/kick_test.py STORE_PATH) keeps the car fingerprint the Kick lamp test granted
# OvertakeKickVerified for under the key "verified". Keep this path in step with it.
KICK_TEST_STORE = os.path.join(os.environ.get('CARROT_DATA_DIR', '/data/carrot'), 'state', 'kick_lamp_test.json')


class KickTestGrant:
  """The fingerprint stored with the Kick test pass; '' when absent or unreadable. Re-read only when the file changes."""
  def __init__(self, path=KICK_TEST_STORE):
    self.path, self.key, self.value = path, None, ''

  def fingerprint(self):
    try:
      st = os.stat(self.path)
    except OSError:
      self.key, self.value = None, ''
      return ''
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    if key != self.key:
      try:
        with open(self.path, encoding='utf-8') as f:
          data = json.load(f)
        value = data.get('verified') if isinstance(data, dict) else ''
      except (OSError, ValueError):
        value = ''
      self.key, self.value = key, value if isinstance(value, str) else ''
    return self.value


def read_lock(params, kick_supported, fingerprint, granted_for):
  """(enabled, kick_ready). The toggle works only after the Kick test page set OvertakeKickVerified for this very
  car (§8): a car swap can leave the raw param set for a few seconds, so the stored fingerprint must match too."""
  def get_bool(key):
    try:
      return params.get_bool(key)
    except Exception:
      return False
  def get_int(key):
    try:
      return params.get_int(key)
    except Exception:
      return 0
  def signal_only():
    try:
      return params.get_int('LaneChangeNeedTorque') == 0
    except Exception:
      return False
  same_car = bool(fingerprint) and granted_for == fingerprint
  # Automatic lane change must be "Signal only" (LaneChangeNeedTorque 0): with "Gently push the wheel" the driver's
  # nudge starts every change, with "Off" none starts, so an overtake that would start by itself never arms.
  enabled = same_car and get_bool('OvertakeAssistHighway') and get_bool('OvertakeKickVerified') and signal_only()
  kick_ready = bool(kick_supported) and get_bool('CanfdBlinkerKick') and get_int('AutoBlinkerControl') == 2
  return enabled, kick_ready


class OvertakeLock:
  """modeld's per-frame view of the settings lock."""
  def __init__(self, params, kick_supported, fingerprint, grant=None):
    self.params, self.kick_supported, self.fingerprint = params, kick_supported, str(fingerprint or '')
    self.grant = grant if grant is not None else KickTestGrant()

  def read(self):
    return read_lock(self.params, self.kick_supported, self.fingerprint, self.grant.fingerprint())


class OvertakeFrames:
  """modeld's per-frame entry point. It owns the trackers that must see every successive frame (stalk counter, lane
  marking), so modeld cannot forget to pass them. The lock is read every frame so that switching the setting off (or
  a revoked OvertakeKickVerified) takes effect on the next model frame, never after a polling interval."""
  def __init__(self, lock):
    self.lock, self.stalk, self.marking = lock, StalkPresses(), LaneMarking()

  def inputs(self, sm, now, *, dh, model, t_idxs):
    enabled, kick_ready = self.lock.read()
    try:
      return build_inputs(sm, now, dh=dh, model=model, enabled=enabled, kick_ready=kick_ready, t_idxs=t_idxs,
                          stalk=self.stalk, marking=self.marking)
    except Exception:  # unreadable inputs fail closed (disabled), never stop the model loop
      cloudlog.exception("overtake inputs")
      return OvertakeInputs(now=now)



def publish_overtake(ot, dh, meta):
  """modeld, after DesireHelper.update: the overtake learns how DesireHelper took this frame (post), and modelV2.meta
  carries its state and reason; the Kick lamp request and the display read them from there."""
  ot.post(dh.overtake_origin_id is not None, dh.lane_change_state, dh.crossing.since, dh.lane_change_end)
  meta.overtakeState = ot.state
  meta.overtakeReason = ot.reason

LOCAL_ONLY_KEYS = frozenset({'route', 'wall_time', 'place', 'latitude', 'longitude'})


def cloud_copy(value):
  """The event without anything that identifies a drive, a time of day or a place."""
  if isinstance(value, dict):
    return {k: cloud_copy(v) for k, v in value.items() if k not in LOCAL_ONLY_KEYS}
  if isinstance(value, (list, tuple)):
    return [cloud_copy(v) for v in value]
  return value


def relative_phases(t):
  """Phase times (logMonoTime ns) as seconds after arming, 0.1 s. The exact values would match the drive's recorded
  carState frames, so they stay in the local file only."""
  if not isinstance(t, dict):
    return None
  armed = t.get('armed')
  def rel(v):
    return round((v - armed) / 1e9, 1) if isinstance(v, int) and isinstance(armed, int) and armed > 0 else None
  return {k: rel(v) for k, v in t.items()}


def cloud_event(event):
  copy = cloud_copy(event)
  copy['t'] = relative_phases(event.get('t'))
  return copy


class EventLog:
  """Append one JSON line per finished event (ticket 6 schema), off the model loop.

  At EVENTS_CAP_BYTES the file is renamed to events-YYYYmmdd-HHMMSS.jsonl and a new one starts; lines are never
  rewritten. Also mirrored to cloudlog as overtakeEvent.

  Privacy, by design: the local file keeps the route ID, the wall-clock time and the coarse position cell
  (ctx_*.place, ~100 m). It is device-local and user-owned; the owner's own NAS feedback loop (ticket 6) needs them
  to find the drive and the spot again, and so do the exact phase times (t.*, logMonoTime). Nothing that identifies a
  drive, a time of day or a place leaves the device: the cloudlog copy goes through cloud_event(), which strips
  LOCAL_ONLY_KEYS at any depth and keeps the phase times only relative to arming. The event id is random.
  """
  def __init__(self, directory=EVENTS_DIR, route=lambda: None, cloudlog_event=None, cap=EVENTS_CAP_BYTES, threaded=True):
    self.directory, self.route, self.cloudlog_event, self.cap = directory, route, cloudlog_event, cap
    self.queue = queue.Queue(maxsize=64)
    self.thread = None
    if threaded:
      self.thread = threading.Thread(target=self._run, name='overtake-events', daemon=True)
      self.thread.start()

  def __call__(self, event):
    event = dict(event)
    try:
      event['route'] = self.route()
    except Exception:
      event['route'] = None
    event['wall_time'] = datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')
    if self.cloudlog_event is not None:
      try:
        self.cloudlog_event('overtakeEvent', **cloud_event(event))
      except Exception:
        pass
    if self.thread is None:
      self.write(event)
    else:
      try:
        self.queue.put_nowait(event)
      except queue.Full:
        pass  # never block the model loop

  def _run(self):
    while True:
      self.write(self.queue.get())

  def write(self, event):
    try:
      os.makedirs(self.directory, exist_ok=True)
      path = os.path.join(self.directory, EVENTS_FILE)
      line = json.dumps(event, separators=(',', ':'), allow_nan=False, default=str) + '\n'
      if os.path.exists(path) and os.path.getsize(path) + len(line) > self.cap:
        stamp = time.strftime('%Y%m%d-%H%M%S')
        target = os.path.join(self.directory, f'events-{stamp}.jsonl')
        suffix = 1
        while os.path.exists(target):
          target = os.path.join(self.directory, f'events-{stamp}-{suffix}.jsonl')
          suffix += 1
        os.replace(path, target)
      with open(path, 'a', encoding='utf-8') as f:
        f.write(line)
        f.flush()
      return True
    except (OSError, ValueError, TypeError):
      return False
