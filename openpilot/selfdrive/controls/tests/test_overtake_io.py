"""overtake_io: message -> inputs (fail closed), the settings lock, and the events.jsonl writer."""
import json
import math
from types import SimpleNamespace as NS

import pytest

from openpilot.common.constants import CV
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
            'tbtRearInputsAvailable': True, 'leftBlindspot': False, 'leftRearLongDist': 0., 'leftLaneLine': 10,
            'naviMotorway': True, 'naviTunnel': False, 'schoolZoneActive': False, 'vehicleNaviFrwInfo': 0,
            'vehicleNaviJunctionType': 0, 'vehicleNaviJunctionDistance': 0.,
            'vehicleGps': NS(valid=True, latitude=37.5123, longitude=127.0456)}
  cs.update(cs_kw)
  errors = NS(canError=False, radarFault=False, wrongConfig=False, radarUnavailableTemporary=False)
  return {
    'carState': NS(**cs), 'carControl': NS(latActive=True), 'selfdriveState': NS(active=True),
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


def build(sm, now=100.):
  return io.build_inputs(sm, now, dh=dh(), model=model(), enabled=True, kick_ready=True, t_idxs=ModelConstants.T_IDXS)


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
  ({'turnSignalDriverDirection': 1}, lambda i: i.lever),
  ({'leftBlinker': True}, lambda i: not i.lamps_dark),
  ({'vehicleNaviJunctionType': 1, 'vehicleNaviJunctionDistance': 800.}, lambda i: i.junction_distance == 800.),
  ({'vehicleGps': NS(valid=False, latitude=0., longitude=0.)}, lambda i: i.place is None),
])
def test_car_state_details(cs_kw, check):
  assert check(build(FakeSM(100., messages(**cs_kw))))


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
])
def test_lock(values, kick, expected):
  assert io.read_lock(FakeParams(**values), kick) == expected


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
  assert logged[0][0] == 'overtakeEvent' and logged[0][1]['id'] == '1-overtake'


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
