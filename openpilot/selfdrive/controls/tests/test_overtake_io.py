"""overtake_io: message -> inputs (fail closed), the settings lock, and the events.jsonl writer."""
import json
import math
from types import SimpleNamespace as NS

import pytest

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib import overtake as ot
from openpilot.selfdrive.controls.lib import overtake_io as io
from openpilot.selfdrive.modeld.constants import ModelConstants


class FakeSM(dict):
  def __init__(self, now, msgs, stale=()):
    super().__init__(msgs)
    self.valid = {k: k not in stale for k in msgs}
    self.alive = dict.fromkeys(msgs, True)
    self.seen = dict.fromkeys(msgs, True)
    self.recv_time = {k: now - (5. if k in stale else 0.01) for k in msgs}
    self.logMonoTime = dict.fromkeys(msgs, 123_000_000_000)


def lead(status=True, d=45., v_lead=20., v_rel=-5.):
  return NS(status=status, dRel=d, yRel=0., vRel=v_rel, vLead=v_lead, aLeadK=0.)


def messages(**cs_kw):
  cs = {'vEgo': 25., 'vCruise': 110., 'canValid': True, 'gearShifter': 'drive', 'vehicleSensorsInvalid': False, 'trailerConnected': False,
            'steeringPressed': False, 'steeringTorque': 0., 'steeringAngleDeg': 0., 'brakePressed': False, 'gasPressed': False,
            'turnSignalDriverValid': True, 'turnSignalDriverDirection': 0, 'blinkerLever': 0, 'leftBlinker': False, 'rightBlinker': False,
            'tbtRearInputsAvailable': True, 'leftBlindspot': False, 'leftRearLongDist': 0., 'leftLaneLine': 10, 'laneLineInfoMonoTime': int(99.9e9),
            'naviMotorway': True, 'naviTunnel': False, 'schoolZoneActive': False, 'vehicleNaviFrwInfo': 0,
            'vehicleNaviJunctionType': 0, 'vehicleNaviJunctionDistance': 0.,
            'vehicleGps': NS(valid=True, latitude=37.5123, longitude=127.0456),
            'leftRearZoneValid': True, 'leftRearZoneClear': True, 'rightRearZoneValid': True, 'rightRearZoneClear': False,
            'adrvHdaMode': 2, 'adrvLaneChangeMsg': 1}
  cs.update(cs_kw)
  errors = NS(canError=False, radarFault=False, wrongConfig=False, radarUnavailableTemporary=False)
  return {
    'carState': NS(**cs), 'carControl': NS(latActive=True, longActive=True), 'selfdriveState': NS(active=True),
    'radarState': NS(radarErrors=errors, leadOne=lead(), leadsLeft=[lead(d=80., v_lead=33., v_rel=8.)], leadLeft=lead(False)),
    'driverMonitoringState': NS(alertLevel='none'), 'carrotMan': NS(xTurnInfo=0, xDistToTurn=0.),
    'carrotNavi': NS(schemaVersion=1, connected=True, sessionId='s',
                     laneCurrent=NS(roadCategory=1, roadCategoryValid=True, meta=NS(present=True, receivedMonoTimeNanos=int(99.9e9)))),
  }


def dh():
  left = NS(lane_change_available_geom=True, lane_width=3.5, dist_to_edge=7.0)
  return NS(boundary_indicator=NS(blocked=0), left=left, _is_last_lane=lambda side: False)


def model():
  return NS(orientationRate=NS(z=[0.002] * len(ModelConstants.T_IDXS)))


def build(sm, now=100., marking=None):
  return io.build_inputs(sm, now, dh=dh(), model=model(), enabled=True, kick_ready=True, t_idxs=ModelConstants.T_IDXS,
                         marking=marking)


def test_good_frame_maps_every_field():
  i = build(FakeSM(100., messages()))
  assert i.enabled and i.kick_ready and i.can_valid and i.radar_valid and i.long_active and i.lat_active and not i.dm_alert
  assert math.isclose(i.v_cruise, 110 * CV.KPH_TO_MS) and i.speed_limit is None
  assert i.lead.status and i.lead.d_rel == 45. and len(i.left_targets) == 1 and i.left_targets[0].v_lead == 33.
  assert i.motorway and i.nav_road_category == 1 and i.fork_info == 0 and i.junction_distance is None
  assert i.route_turn_distance is None and i.lamps_dark and not i.lever and i.place == (37512, 127046)
  assert math.isclose(i.curvature_max, 0.002 / 25.) and i.mono_ns == 123_000_000_000


@pytest.mark.parametrize('stale,check', [
  ('carState', lambda i: not i.can_valid),
  ('radarState', lambda i: not i.radar_valid and not i.lead.status and i.left_targets == ()),
  ('selfdriveState', lambda i: not i.long_active),
  ('driverMonitoringState', lambda i: i.dm_alert),
  ('carrotNavi', lambda i: i.nav_road_category is None),
])
def test_stale_messages_fail_closed(stale, check):
  assert check(build(FakeSM(100., messages(), stale=(stale,))))


@pytest.mark.parametrize('cs_kw,check', [
  ({'turnSignalDriverValid': False}, lambda i: i.lever),
  ({'turnSignalDriverDirection': 1}, lambda i: i.lever and not i.lever_right),
  ({'turnSignalDriverDirection': 2}, lambda i: i.lever and i.lever_right),
  ({'turnSignalDriverDirection': 2, 'turnSignalDriverValid': False}, lambda i: i.lever and not i.lever_right),
  ({'leftBlinker': True}, lambda i: not i.lamps_dark),
  ({'vehicleNaviJunctionType': 1, 'vehicleNaviJunctionDistance': 800.}, lambda i: i.junction_distance == 800.),
  ({'vehicleGps': NS(valid=False, latitude=0., longitude=0.)}, lambda i: i.place is None),
])
def test_car_state_details(cs_kw, check):
  assert check(build(FakeSM(100., messages(**cs_kw))))


def test_rear_zone_fields_map_and_fail_closed():
  i = build(FakeSM(100., messages()))
  assert i.left_zone_valid and i.left_zone_clear and i.right_zone_valid and not i.right_zone_clear
  assert i.hda_mode == 2 and i.stock_lc_msg == 1
  stale = build(FakeSM(100., messages(), stale=('carState',)))
  assert not stale.left_zone_valid and not stale.left_zone_clear and stale.hda_mode == 0
  old = messages()
  for key in ('leftRearZoneValid', 'leftRearZoneClear', 'rightRearZoneValid', 'rightRearZoneClear', 'adrvHdaMode'):
    delattr(old['carState'], key)  # a car state without the new fields (older opendbc) never reads as clear
  i = build(FakeSM(100., old))
  assert not i.left_zone_clear and i.hda_mode == 0



def drive_marking(stamps, line=10, now0=100.):
  """modeld frames at DT_MDL on its own clock; stamps[k] = carState.laneLineInfoMonoTime (CAN boot clock) at frame k."""
  marking, a, lines = io.LaneMarking(), ot.OvertakeAssist(), []
  for k, stamp in enumerate(stamps):
    now = now0 + k * DT_MDL
    i = build(FakeSM(now, messages(leftLaneLine=line, laneLineInfoMonoTime=stamp)), now=now, marking=marking)
    a.pre(i)
    lines.append(i.left_line)
  return a, lines


# The CAN stamp is CLOCK_BOOTTIME (pandad), modeld runs on time.monotonic(): after a suspend the boot clock is ahead,
# and the two never share an origin. Only a change of the stamp, timed on modeld's clock, may count.
@pytest.mark.parametrize('offset_s', [0., 1., 37., -90.])
@pytest.mark.parametrize('every', [1, 2])  # a camera frame every model frame, or at 10 Hz
def test_marking_freshness_is_timed_on_modelds_own_clock(offset_s, every):
  stamps = [int((100. + offset_s + (k // every) * every * DT_MDL - .02) * 1e9) for k in range(int(3. / DT_MDL))]
  a, lines = drive_marking(stamps)
  assert lines[0] == -1  # the first stamp seen says nothing about its age
  assert all(x == 10 for x in lines[every:])
  assert a.line_ok.since is not None and 100. + 3. - DT_MDL - a.line_ok.since >= ot.LINE_STABLE_S


def test_a_frozen_marking_stamp_is_no_evidence():
  live = [int((101. + k * DT_MDL) * 1e9) for k in range(20)]
  a, lines = drive_marking(live + [live[-1]] * 60)  # carState stays fresh, the camera marking frame stopped
  frozen_at = 100. + 19 * DT_MDL
  assert all(x == 10 for x in lines[1:20])
  assert all(x == (10 if 100. + k * DT_MDL - frozen_at <= io.LANE_LINE_FRESH_S else -1) for k, x in enumerate(lines) if k >= 20)
  assert lines[-1] == -1 and a.line_ok.since is None
  assert not ot.OvertakeAssist.line_dashed_white(-1) and not ot.OvertakeAssist.line_solid(-1)



def test_a_marking_cached_across_a_model_stall_is_no_evidence():
  """Model ticks at 100.00 and 100.05 s see frames received at 99.99 and 100.04 s. The model stalls while carState
  caches one last frame (100.09 s); at 102.10 s the stamp has changed since the last tick, but the frame is 2 s old.
  A tick after a gap longer than LANE_LINE_FRESH_S starts over: the stamp it sees has no known age."""
  marking, a = io.LaneMarking(), ot.OvertakeAssist()

  def tick(now, received):
    i = build(FakeSM(now, messages(leftLaneLine=10, laneLineInfoMonoTime=int(received * 1e9))), now=now, marking=marking)
    a.pre(i)
    return i.left_line
  assert tick(100.00, 99.99) == -1
  assert tick(100.05, 100.04) == 10
  assert tick(102.10, 100.09) == -1
  assert a.line_ok.since is None
  assert tick(102.15, 100.09) == -1   # still the cached frame
  assert tick(102.20, 102.19) == 10   # a new frame after the resume counts again

def test_unknown_marking_stamp_or_no_tracker_is_no_evidence():
  _, lines = drive_marking([0] * 20)
  assert all(x == -1 for x in lines)
  assert build(FakeSM(100., messages(leftLaneLine=10))).left_line == -1  # no tracker: fail closed


def test_stalk_counter_step_is_driver_input():
  stalk = io.StalkPresses()
  sm = FakeSM(100., messages(leftBlinkerStalkCount=4, rightBlinkerStalkCount=2))

  def frame():
    return build_with_stalk(sm, stalk)
  assert not frame().lever  # first sample only sets the baseline
  assert not frame().lever
  sm['carState'].leftBlinkerStalkCount = 5  # lever and direction stay neutral
  assert frame().lever
  assert not frame().lever
  sm['carState'].rightBlinkerStalkCount = 3
  assert frame().lever_right
  sm['carState'].leftBlinkerStalkCount = 6
  i = frame()
  assert i.lever and not i.lever_right


def build_with_stalk(sm, stalk):
  return io.build_inputs(sm, 100., dh=dh(), model=model(), enabled=True, kick_ready=True, t_idxs=ModelConstants.T_IDXS,
                         stalk=stalk)


def test_lateral_only_engagement_is_not_longitudinal():
  msgs = messages()
  msgs['carControl'] = NS(latActive=True, longActive=False)
  i = build(FakeSM(100., msgs))
  assert i.lat_active and not i.long_active


def test_radar_error_drops_targets():
  msgs = messages()
  msgs['radarState'].radarErrors.radarFault = True
  i = build(FakeSM(100., msgs))
  assert not i.radar_valid and not i.lead.status


def test_route_turn_and_missing_plan():
  msgs = messages()
  msgs['carrotMan'] = NS(xTurnInfo=2, xDistToTurn=1200.)
  assert build(FakeSM(100., msgs)).route_turn_distance == 1200.
  assert math.isnan(io.curvature_ahead(NS(), 25., ModelConstants.T_IDXS))
  assert math.isnan(io.curvature_ahead(NS(orientationRate=NS(z=[math.nan] * 33)), 25., ModelConstants.T_IDXS))


class FakeParams:
  def __init__(self, **values):
    self.values = values

  def get_bool(self, key):
    if key not in self.values:
      raise KeyError(key)
    return bool(self.values[key])

  def get_int(self, key):
    return int(self.values.get(key, 0))


@pytest.mark.parametrize('values,kick,expected', [
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2}, True, (True, True)),
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 0, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2}, True, (False, True)),
  ({'OvertakeAssistHighway': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2}, True, (False, True)),  # unknown key = off
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 0}, True, (True, False)),
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 0, 'AutoBlinkerControl': 2}, True, (True, False)),
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2}, False, (True, False)),
  # Automatic lane change must be "Signal only" (0): "Gently push the wheel" (1) or "Off" (-1) never arm an overtake.
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2,
    'LaneChangeNeedTorque': 1}, True, (False, True)),
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2,
    'LaneChangeNeedTorque': -1}, True, (False, True)),
  ({'OvertakeAssistHighway': 1, 'OvertakeKickVerified': 1, 'CanfdBlinkerKick': 1, 'AutoBlinkerControl': 2,
    'LaneChangeNeedTorque': 'unreadable'}, True, (False, True)),
])
def test_lock(values, kick, expected):
  assert io.read_lock(FakeParams(**values), kick, 'HYUNDAI_IONIQ_9', 'HYUNDAI_IONIQ_9') == expected


@pytest.mark.parametrize('fingerprint,granted_for', [
  ('HYUNDAI_IONIQ_9', 'KIA_EV9'),  # the car was swapped; the raw param may still read 1 for a few seconds
  ('HYUNDAI_IONIQ_9', ''), ('', ''), ('', 'HYUNDAI_IONIQ_9'),
])
def test_lock_needs_the_kick_test_granted_for_this_car(fingerprint, granted_for):
  values = FakeParams(OvertakeAssistHighway=1, OvertakeKickVerified=1, CanfdBlinkerKick=1, AutoBlinkerControl=2)
  assert io.read_lock(values, True, fingerprint, granted_for) == (False, True)


def store(path, value):
  path.write_text(json.dumps(value))
  return path


def test_kick_test_grant_reads_ticket_one_store(tmp_path):
  path = tmp_path / 'kick_lamp_test.json'
  grant = io.KickTestGrant(str(path))
  assert grant.fingerprint() == ''  # missing file
  store(path, {'results': {}, 'verified': 'HYUNDAI_IONIQ_9'})
  assert grant.fingerprint() == 'HYUNDAI_IONIQ_9'
  store(path, {'results': {}, 'verified': ''})  # ticket 1 clears the grant
  assert grant.fingerprint() == ''
  for bad in ('{', '[]', '{"verified": 1}'):
    path.write_text(bad)
    assert grant.fingerprint() == ''
  assert io.KICK_TEST_STORE.endswith('/state/kick_lamp_test.json')


def lock_for(params, path, fingerprint='HYUNDAI_IONIQ_9'):
  return io.OvertakeLock(params, True, fingerprint, grant=io.KickTestGrant(str(path)))


def test_switching_off_takes_effect_on_the_next_frame(tmp_path):
  """modeld calls OvertakeFrames.inputs every model frame; no cached lock survives a settings write."""
  params = FakeParams(OvertakeAssistHighway=1, OvertakeKickVerified=1, CanfdBlinkerKick=1, AutoBlinkerControl=2)
  path = store(tmp_path / 'kick_lamp_test.json', {'verified': 'HYUNDAI_IONIQ_9'})
  frames = io.OvertakeFrames(lock_for(params, path))
  helper = dh()
  sm = FakeSM(100., messages())

  def frame():
    return frames.inputs(sm, 100., dh=helper, model=model(), t_idxs=ModelConstants.T_IDXS)

  assert frame().enabled and frame().kick_ready
  store(path, {'verified': 'KIA_EV9_LONGER'})  # granted for another car
  assert not frame().enabled
  store(path, {'verified': 'HYUNDAI_IONIQ_9'})
  assert frame().enabled
  params.values['OvertakeAssistHighway'] = 0
  assert not frame().enabled
  params.values.update(OvertakeAssistHighway=1, OvertakeKickVerified=0)  # the Kick test revoked its pass
  assert not frame().enabled
  params.values.update(OvertakeKickVerified=1, CanfdBlinkerKick=0)
  assert not frame().kick_ready



def test_modeld_entry_carries_a_live_marking_and_stalk_steps_into_the_overtake(tmp_path):
  """Successive frames through the entry point modeld uses: the same trackers see every frame, so a live dashed
  marking reaches OvertakeAssist (2 s hold) and a stalk-counter step is driver input."""
  params = FakeParams(OvertakeAssistHighway=1, OvertakeKickVerified=1, CanfdBlinkerKick=1, AutoBlinkerControl=2)
  frames = io.OvertakeFrames(lock_for(params, store(tmp_path / 'kick_lamp_test.json', {'verified': 'HYUNDAI_IONIQ_9'})))
  a, helper, lines = ot.OvertakeAssist(), dh(), []
  for k in range(int(3. / DT_MDL)):
    now = 100. + k * DT_MDL
    # the CAN boot clock runs 37 s ahead of modeld's clock; a new marking frame arrives every model frame
    cs = messages(leftLaneLine=10, laneLineInfoMonoTime=int((now + 37. - .02) * 1e9), leftBlinkerStalkCount=4,
                  rightBlinkerStalkCount=0)
    i = frames.inputs(FakeSM(now, cs), now, dh=helper, model=model(), t_idxs=ModelConstants.T_IDXS)
    a.pre(i)
    lines.append(i.left_line)
    assert i.enabled and not i.lever
  assert lines[0] == -1 and all(x == 10 for x in lines[1:])
  assert a.line_ok.since is not None and now - a.line_ok.since >= ot.LINE_STABLE_S
  now += DT_MDL
  cs = messages(leftLaneLine=10, laneLineInfoMonoTime=int((now + 37. - .02) * 1e9), leftBlinkerStalkCount=5,
                rightBlinkerStalkCount=0)
  assert frames.inputs(FakeSM(now, cs), now, dh=helper, model=model(), t_idxs=ModelConstants.T_IDXS).lever


def test_modeld_feeds_and_publishes_the_overtake_only_through_the_entry_points():
  """modeld builds one OvertakeFrames for the run and calls OT.pre(OT_FRAMES.inputs(...)) every frame; it never calls
  build_inputs itself (where the trackers could be left out). After DesireHelper it publishes through publish_overtake."""
  import ast
  from pathlib import Path
  tree = ast.parse((Path(io.__file__).parents[2] / 'modeld' / 'modeld.py').read_text())
  calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
  pre = [c for c in calls if c.func.attr == 'pre' and isinstance(c.func.value, ast.Name) and c.func.value.id == 'OT']
  assert len(pre) == 1 and len(pre[0].args) == 1
  arg = pre[0].args[0]
  assert isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute) and arg.func.attr == 'inputs'
  assert isinstance(arg.func.value, ast.Name) and arg.func.value.id == 'OT_FRAMES'
  made = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and any(getattr(t, 'id', None) == 'OT_FRAMES' for t in n.targets)]
  assert len(made) == 1 and isinstance(made[0].value, ast.Call) and getattr(made[0].value.func, 'id', None) == 'OvertakeFrames'
  names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
  assert 'build_inputs' not in names and 'frame_inputs' not in names
  # After DesireHelper.update, one publish_overtake(OT, DH, modelv2_send.modelV2.meta): post() and the meta fields the
  # Kick lamp request reads. modeld never calls OT.post or writes the meta fields itself.
  dh_update = [c for c in calls if c.func.attr == 'update' and isinstance(c.func.value, ast.Name) and c.func.value.id == 'DH']
  publish = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'publish_overtake']
  assert len(dh_update) == 1 and len(publish) == 1 and publish[0].lineno > dh_update[0].lineno > pre[0].lineno
  assert [ast.unparse(a) for a in publish[0].args] == ['OT', 'DH', 'modelv2_send.modelV2.meta']
  assert not [c for c in calls if c.func.attr == 'post' and getattr(c.func.value, 'id', None) == 'OT']
  assert 'overtakeState' not in names and 'overtakeReason' not in names

def test_unreadable_frame_fails_closed(tmp_path):
  params = FakeParams(OvertakeAssistHighway=1, OvertakeKickVerified=1, CanfdBlinkerKick=1, AutoBlinkerControl=2)
  lock = lock_for(params, store(tmp_path / 'kick_lamp_test.json', {'verified': 'HYUNDAI_IONIQ_9'}))
  helper = NS(kick_supported=True)  # no boundary_indicator/left: build_inputs raises
  i = io.OvertakeFrames(lock).inputs(FakeSM(100., messages()), 100., dh=helper, model=model(), t_idxs=ModelConstants.T_IDXS)
  assert not i.enabled and i.now == 100.


def event(n=0):
  return {'v': 1, 'id': f'{n}-overtake', 'road_class': 'highway', 'route': None, 't': {'armed': 1, 'signal': None, 'start': None,
          'crossing': None, 'end': 2}, 'ctx_armed': {'v_ego': 25.}, 'ctx_start': None, 'outcome': 'aborted', 'cancel': None,
          'abort_reason': 'timeout', 'brake_during': False, 'near_miss': {'bsd': False, 'zone': False, 'min_rear_d': None},
          'wall_time': None, 'returned': False}


def test_event_log_appends_and_mirrors_cloudlog(tmp_path):
  logged = []
  log = io.EventLog(directory=str(tmp_path), route=lambda: '0000004c--a1b2c3d4e5',
                    cloudlog_event=lambda name, **kw: logged.append((name, kw)), threaded=False)
  log(event(1))
  log(event(2))
  lines = (tmp_path / 'events.jsonl').read_text().splitlines()
  assert [json.loads(x)['id'] for x in lines] == ['1-overtake', '2-overtake']
  first = json.loads(lines[0])
  assert first['route'] == '0000004c--a1b2c3d4e5' and first['wall_time'] and first['v'] == 1
  assert logged[0][0] == 'overtakeEvent' and logged[0][1]['id'] == '1-overtake' and logged[0][1]['t']['end'] == 0.0


def test_cloudlog_copy_has_no_route_time_or_place(tmp_path):
  logged = []
  log = io.EventLog(directory=str(tmp_path), route=lambda: '0000004c--a1b2c3d4e5',
                    cloudlog_event=lambda name, **kw: logged.append(kw), threaded=False)
  e = event(1)
  e['ctx_armed'] = {'v_ego': 25., 'place': [37512, 127046]}
  e['ctx_start'] = {'v_ego': 26., 'place': [37513, 127046]}
  log(e)
  local = json.loads((tmp_path / 'events.jsonl').read_text().splitlines()[0])
  assert local['route'] and local['wall_time'] and local['ctx_armed']['place'] == [37512, 127046]
  text = json.dumps(logged[0])
  for key in ('route', 'wall_time', 'place', '0000004c', '37512'):
    assert key not in text
  assert logged[0]['ctx_armed'] == {'v_ego': 25.} and logged[0]['outcome'] == 'aborted'



def test_cloudlog_copy_has_no_monotonic_timestamps(tmp_path):
  """Exact logMonoTime values would match the recorded carState frames of the drive: the cloud copy keeps only the
  phase times relative to arming (0.1 s), and the event id is random."""
  logged = []
  log = io.EventLog(directory=str(tmp_path), cloudlog_event=lambda name, **kw: logged.append(kw), threaded=False)
  e = event(1)
  e['id'] = 'a3f09c1e5b7d2468'
  e['t'] = {'armed': 123_456_789_012, 'signal': 124_756_789_012, 'start': None, 'crossing': None, 'end': 129_356_789_012}
  log(e)
  local = json.loads((tmp_path / 'events.jsonl').read_text().splitlines()[0])
  assert local['t']['armed'] == 123_456_789_012  # the device-local file keeps them for the drive review (ticket 6)
  cloud = logged[0]
  assert cloud['t'] == {'armed': 0.0, 'signal': 1.3, 'start': None, 'crossing': None, 'end': 5.9}
  assert '123456' not in json.dumps(cloud) and cloud['id'] == 'a3f09c1e5b7d2468'

def test_event_log_rotates_at_cap_without_rewriting(tmp_path):
  log = io.EventLog(directory=str(tmp_path), cap=600, threaded=False)
  for n in range(6):
    log(event(n))
  archives = sorted(tmp_path.glob('events-*.jsonl'), key=lambda p: p.stat().st_mtime_ns)
  current = (tmp_path / 'events.jsonl').read_text().splitlines()
  assert archives and all(p.stat().st_size <= 600 for p in archives)
  ids = [json.loads(x)['id'] for p in archives for x in p.read_text().splitlines()] + [json.loads(x)['id'] for x in current]
  assert ids == [f'{n}-overtake' for n in range(6)]


def test_event_log_write_failure_is_swallowed(tmp_path):
  blocker = tmp_path / 'file'
  blocker.write_text('x')
  log = io.EventLog(directory=str(blocker / 'sub'), threaded=False)
  log(event())  # must not raise


def test_settings_text_says_overtake_needs_signal_only_lane_change():
  from pathlib import Path
  catalog = json.loads((Path(io.__file__).parents[2] / 'carrot_settings.json').read_text(encoding='utf-8'))
  items = catalog if isinstance(catalog, list) else catalog['params']
  item = next(x for x in items if isinstance(x, dict) and x.get('name') == 'OvertakeAssistHighway')
  assert '「자동 차로 변경」이 「지시등만 켜면」일 때만' in item['descr']
  assert 'Automatic lane change is set to "Signal only"' in item['edescr']
  assert '变道使用转向力矩' in item['cdescr']


def test_a_right_counter_edge_counts_even_when_the_direction_sample_is_invalid(tmp_path):
  """A valid right press and then a bad lever frame in the same card batch: carState publishes the incremented right
  counter with turnSignalDriverValid false. The edge alone asks for the other side and ends a changing overtake."""
  from dataclasses import replace
  from openpilot.selfdrive.controls.tests.test_overtake import FakeDH, good, run, until
  params = FakeParams(OvertakeAssistHighway=1, OvertakeKickVerified=1, CanfdBlinkerKick=1, AutoBlinkerControl=2)
  frames = io.OvertakeFrames(lock_for(params, store(tmp_path / 'kick_lamp_test.json', {'verified': 'HYUNDAI_IONIQ_9'})))

  def frame(**cs):
    return frames.inputs(FakeSM(100., messages(**cs)), 100., dh=dh(), model=model(), t_idxs=ModelConstants.T_IDXS)
  assert not frame(leftBlinkerStalkCount=4, rightBlinkerStalkCount=2).lever_right   # baseline
  i = frame(leftBlinkerStalkCount=4, rightBlinkerStalkCount=3, turnSignalDriverValid=False, turnSignalDriverDirection=0)
  assert i.can_valid and i.lever and i.lever_right
  # The same lever reading ends an overtake that is changing lanes (before the crossing).
  a, fake_dh = ot.OvertakeAssist(), FakeDH(cross_after=30.)
  t, _ = run(a, fake_dh, 0., 61., lead=ot.Lead(False))
  t = until(a, fake_dh, t, lambda: a.state == ot.OvertakeState.changing)
  a.pre(replace(good(t), lever=i.lever, lever_right=i.lever_right))
  assert a.state == ot.OvertakeState.aborted and a.drop_change
