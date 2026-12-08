"""Overtake assist lamp source in blink_source: meta state -> automatic ('lane', 'left') hold, AutoBlinkerControl 2 only."""
from types import SimpleNamespace as NS

import pytest

from blink_policy import Policy
from blink_source import overtake_lamp_requested


@pytest.mark.parametrize('state,expected', [('off', False), ('watch', False), ('armed', True), ('signal', True),
                                            ('changing', True), ('passing', False), ('cancelled', False), ('aborted', False)])
def test_lamp_follows_overtake_state(state, expected):
  assert overtake_lamp_requested(NS(overtakeState=state)) is expected


def test_old_messages_without_the_field_never_request():
  assert overtake_lamp_requested(NS()) is False


def run(policy, mode, auto, t0=10., frames=3, valid=True):
  hold = None
  for k in range(frames):
    _, hold = policy.update(t0 + k * .05, mode, True, [], 25., 0., 'drive', False, auto, valid)
  return hold


@pytest.mark.parametrize('mode', [0, 1])
def test_overtake_hold_needs_auto_blinker_mode_two(mode):
  p = Policy()
  run(p, mode, None)
  assert run(p, mode, ('lane', 'left')) is None


def test_overtake_hold_starts_on_edge_and_ends_with_request():
  p = Policy()
  run(p, 2, None)
  hold = run(p, 2, ('lane', 'left'))
  assert hold is not None and hold['direction'] == 'left' and hold['source'] == 'lane'
  assert run(p, 2, None, t0=11.) is None


def test_invalid_overtake_inputs_never_start_a_hold():
  p = Policy()
  run(p, 2, None)
  assert run(p, 2, ('lane', 'left'), valid=False) is None


@pytest.mark.parametrize('kick', [True, False])
def test_actual_source_loop_sends_the_overtake_permission_with_its_own_hold(monkeypatch, kick):
  """End to end through blink_source.main: the record Kick reads must carry overtake_lane_request == hold id while
  overtake.py signals, and nothing once it stops. Dropping the field from the real record fails here."""
  import json
  import sys
  from contextlib import nullcontext
  import blink_source as source
  from test_blinker import Vehicle
  from test_blinker_tbt import radar_scene, scene
  from openpilot.selfdrive.carrot.bluetooth import model as bluetooth
  s, sm, sent, clock = scene(), Vehicle(), [], [10.]
  sm['carState'] = s['cs']
  sm['carState'].steeringAngleDeg = 0.
  sm['modelV2'], sm['carrotMan'] = s['model'], s['nav']
  s['nav'].xTurnInfo = 0
  meta = sm['modelV2'].meta
  meta.desire, meta.autoTurnSignal, meta.autoTurnSignalLaneChange = 'none', 'none', False
  meta.indicatorIsolationMask, meta.overtakeState = 0, 'watch'
  sm['selfdriveState'].atcTurnStartMonoTime = 0
  sm['selfdriveState'].atcTurnDirection = 'none'
  sm['radarState'] = radar_scene()
  sm['livePose'] = NS(inputsOK=True, sensorsOK=True, posenetOK=True, orientationNED=NS(valid=True, z=0.))
  sm.seen = dict.fromkeys(sm, True)
  sm.services = list(sm)
  sm.valid = dict.fromkeys(sm, True)
  sm.alive = dict.fromkeys(sm, True)

  def tick(_):
    clock[0] = 10. + len(sent) * .05
    sm.recv_time = dict.fromkeys(sm, clock[0])
    meta.overtakeState = 'watch' if len(sent) < 4 else 'signal' if len(sent) < 24 else 'passing'
  sm.update = tick
  values = {'AutoBlinkerControl': 2, 'AutoTurnControl': 0, 'LaneChangeNeedTorque': 0}
  monkeypatch.setitem(sys.modules, 'openpilot.common.params', NS(Params=lambda: NS(
    get=lambda _: b'cp', get_int=lambda key: values.get(key, 0), get_bool=lambda key: bool(values.get(key, False)))))
  monkeypatch.setitem(sys.modules, 'openpilot.cereal', NS(messaging=NS(SubMaster=lambda _: sm),
    car=NS(CarParams=NS(from_bytes=lambda _: nullcontext(NS(
      carFingerprint='PROTOCOL_MATCHED_CAR', brand='hyundai', passive=False, openpilotLongitudinalControl=True,
      extFlags=1 << 19, radarUnavailable=False, safetyConfigs=[NS(safetyParam=32768)]))))))
  sock = NS(setblocking=lambda _: None, recv=lambda _: b'', send=lambda raw: sent.append(json.loads(raw)))
  monkeypatch.setattr(source.socket, 'socket', lambda **kw: sock)
  monkeypatch.setattr(source.select, 'select', lambda *args: ([sock] if len(sent) == 36 else [], [], []))
  monkeypatch.setattr(source.time, 'monotonic', lambda: clock[0])
  monkeypatch.setattr(source.time, 'sleep', lambda _: None)
  monkeypatch.setattr(bluetooth, 'read_json', lambda *args: {})
  monkeypatch.setattr(bluetooth, 'config', dict)

  def journal_ack(path, value):
    if path.name == 'boundary-indicator.json':
      meta.indicatorIsolationMask = value['mask']
      meta.indicatorJournalMonoTime = int(value['time'] * 1e9)
  monkeypatch.setattr(bluetooth, 'atomic_json', journal_ack)
  source.main(0, kick=kick)
  signalling = sent[:24]
  if kick:
    holds = [row for row in signalling if row['hold']]
    assert holds and all(row['hold']['source'] == 'lane' and row['hold']['direction'] == 'left' for row in holds)
    assert all(row['overtake_lane_request'] == (row['hold']['id'] if row['hold'] else None) for row in signalling)
  else:
    assert all(row['overtake_lane_request'] is None for row in signalling)  # no Kick, no permission
  assert all(row['tbt_lane_request'] is None for row in sent)
  assert all(row['overtake_lane_request'] is None for row in sent[26:])
