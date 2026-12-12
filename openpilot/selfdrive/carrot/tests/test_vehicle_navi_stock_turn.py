"""Stock-navigation turn guidance for ATC (0x2A3 TBT and selected-route ADASIS turns).

Adapted from CarrotPilot carrot-wip openpilot/selfdrive/carrot/tests/test_vehicle_navi_adasis_turn.py (34c677ef6).
EV4/PV5 (wrapped protocol) are left out: this fork does not register their 0x363 position message.
"""
import threading
from types import SimpleNamespace

import pytest

from opendbc.car import Bus, structs
from opendbc.can import CANPacker
from opendbc.car.hyundai.carstate import CANFD_NAVI_TBT_DBC, CANFD_NAVI_TBT_MSG, CarState
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.values import CAR
import openpilot.cereal.messaging as messaging
from openpilot.selfdrive.carrot import carrot_serv
from openpilot.selfdrive.carrot.tests.test_vehicle_navi_curve_junction import _make_hyundai_state, _segment_values, _step
from openpilot.selfdrive.carrot.tests.test_vehicle_speed_camera_control import _car_state, _serv

PLATFORMS = [CAR.HYUNDAI_IONIQ_9, CAR.HYUNDAI_IONIQ_5_PE, CAR.HYUNDAI_IONIQ_5_N, CAR.KIA_EV6_PE]


@pytest.fixture(params=PLATFORMS)
def navi(monkeypatch, request):
  cs, parsers, packer = _make_hyundai_state(monkeypatch, request.param)
  names = ('NEW_MSG_4B9', 'NEW_MSG_4BF', 'NEW_MSG_4B4', 'HDA_INFO_4A3')

  def frame(kind, **values):
    return Bus.pt, packer.make_can_msg(names[kind], parsers[Bus.pt].bus, values)

  def tick(t, *frames):
    return _step(cs, parsers, t, frames, v_ego=0)

  def stub(offset=54, angle=-84.375, **extra):
    values = {'STUB_OFFSET': offset, 'STUB_PATH_INDEX': 8, 'STUB_BRANCH_TYPE': 0xA9,
              'STUB_SUB_PATH_FLAGS': 0, 'STUB_ROAD_ATTR': 0xAD, 'STUB_TURN_ANGLE': angle}
    values.update(extra)
    return frame(1, **values)

  def heartbeat(link=0):
    return frame(2, POS_OFFSET=0, POS_RANGE_AVG_SPEED=0), frame(3, LinkClass=link)

  def route(value=1, path=8):
    return frame(0, **_segment_values(value, path))

  def settled(t, *frames, link=0):
    tick(t, *frames)
    return tick(t + 1.01, *heartbeat(link))

  def tbt(**values):
    bus = parsers[Bus.navi].bus
    return Bus.navi, CANPacker(CANFD_NAVI_TBT_DBC).make_can_msg(CANFD_NAVI_TBT_MSG, bus, values)

  tick(1., route(), *heartbeat())
  return SimpleNamespace(cs=cs, parsers=parsers, frame=frame, tick=tick, settled=settled, stub=stub,
                         heartbeat=heartbeat, route=route, tbt=tbt)


def test_selected_route_reaches_atc_contract_and_counts_down(navi):
  n = navi
  ret = n.settled(1.01, n.stub())  # Recorded owner payload: 54 m, -84.375 deg, rattr=0xAD.
  assert (ret.vehicleNaviTurnSource, ret.vehicleNaviTurnInfo, ret.vehicleNaviTurnDistance) == (2, 1, 54)
  n.cs.totalDistance = 20
  ret = n.tick(2.03)
  assert ret.vehicleNaviTurnDistance == 34
  # Repeated receipt of the same horizon offset cannot move the target.
  ret = n.tick(2.04, n.stub(offset=34))
  assert ret.vehicleNaviTurnDistance == 34
  assert len(n.cs.navi_turn.points) == 1
  serialized = structs.CarState(vehicleNaviTurnSource=ret.vehicleNaviTurnSource,
                                vehicleNaviTurnInfo=ret.vehicleNaviTurnInfo, vehicleNaviTurnDistance=ret.vehicleNaviTurnDistance)
  with structs.CarState.from_bytes(serialized.to_bytes()) as reader:
    assert reader.vehicleNaviTurnSource == 2 and reader.vehicleNaviTurnInfo == 1


def test_carstate_default_turn_is_inactive():
  assert structs.CarState().vehicleNaviTurnInfo == -1


def test_unguided_most_probable_path_like_our_ioniq9_logs_never_turns(navi):
  # Every 0x4BF stub in our recorded Ioniq 9 drives: path 8, ROAD_ATTR & 8 == 0, 0x4B9 route field 0.
  n = navi
  n.tick(1.005, n.route(0, 8))
  assert n.settled(1.01, n.stub(STUB_ROAD_ATTR=0xA5)).vehicleNaviTurnInfo == -1


@pytest.mark.parametrize('extra', [{'STUB_ROAD_ATTR': 0xA6}, {'STUB_PATH_INDEX': 9},
                                   {'STUB_PATH_INDEX': 0}, {'STUB_SUB_PATH_FLAGS': 1}, {'STUB_BRANCH_TYPE': 0x49},
                                   {'STUB_OFFSET': 8191}, {'STUB_TURN_ANGLE': 28.125}, {'STUB_TURN_ANGLE': -180}])
def test_unselected_or_ambiguous_geometry_cannot_request_turn(navi, extra):
  assert navi.settled(1.01, navi.stub(**extra)).vehicleNaviTurnInfo == -1


@pytest.mark.parametrize('state,path', [(0, 8), (2, 0), (3, 63), (1, 9), (1, 0), (1, 63)])
def test_cancel_recalculate_invalid_and_path_change_drop_old_turn(navi, state, path):
  n = navi
  assert n.settled(1.01, n.stub()).vehicleNaviTurnInfo == 1
  assert n.tick(2.03, n.route(state, path)).vehicleNaviTurnInfo == -1
  # A new route announcement does not resurrect old cached geometry.
  assert n.tick(2.04, n.route()).vehicleNaviTurnInfo == -1
  assert n.settled(2.05, n.stub(angle=87.1875)).vehicleNaviTurnInfo == 2


def test_recalculation_in_same_batch_cannot_be_hidden_by_last_segment(navi):
  n = navi
  n.tick(1.01, n.stub())
  ret = n.tick(1.02, n.route(2, 0), n.route(), n.stub())
  assert ret.vehicleNaviTurnInfo == -1
  assert n.settled(1.03, n.stub(angle=87.1875)).vehicleNaviTurnInfo == 2


def test_padding_does_not_renew_route_and_horizon_is_not_a_heartbeat(navi):
  n = navi
  padding = n.frame(0, **{f'BYTE_{i + 1}': 255 for i in range(8)})
  n.tick(1.01, n.stub())
  assert n.tick(2.02, padding, *n.heartbeat()).vehicleNaviTurnInfo == 1
  assert n.tick(602., padding, *n.heartbeat()).vehicleNaviTurnInfo == -1


@pytest.mark.parametrize('loss', ['position', 'hda', 'position_invalid', 'rollback', 'clock'])
def test_lost_liveness_or_odometry_clears_candidates(navi, loss):
  n = navi
  n.tick(1.01, n.stub())
  if loss == 'position':
    ret = n.tick(2.1, n.heartbeat()[1])
  elif loss == 'hda':
    ret = n.tick(3.1, n.heartbeat()[0])
  elif loss == 'position_invalid':
    ret = n.tick(1.02, n.frame(2, POS_OFFSET=8191))
  elif loss == 'rollback':
    n.cs.totalDistance = -1
    ret = n.tick(1.02)
  else:
    ret = n.tick(0.5)
  assert ret.vehicleNaviTurnInfo == -1
  assert n.tick(4., *n.heartbeat()).vehicleNaviTurnInfo == -1


@pytest.mark.parametrize('link', [1, 2, 3, 4, 6, 7])
def test_non_city_road_does_not_turn(navi, link):
  assert navi.settled(1.01, navi.stub(), *navi.heartbeat(link), link=link).vehicleNaviTurnInfo == -1


def test_bounded_passage_hold_and_close_conflicting_points(navi):
  n = navi
  n.tick(1.01, n.stub())
  n.cs.totalDistance = 64
  n.tick(1.02)
  assert n.tick(2.02, *n.heartbeat()).vehicleNaviTurnDistance == -10
  assert n.tick(9.03, *n.heartbeat()).vehicleNaviTurnInfo == -1
  n.tick(9.04, n.stub(100), n.stub(105, angle=90))
  assert n.tick(10.06, *n.heartbeat()).vehicleNaviTurnInfo == -1


def test_approach_can_wait_at_red_light_without_renewing_passage_hold(navi):
  n = navi
  n.tick(1.01, n.stub(10))
  assert n.tick(30., *n.heartbeat()).vehicleNaviTurnInfo == 1
  n.cs.totalDistance = 46
  assert n.tick(30.01).vehicleNaviTurnInfo == -1


@pytest.mark.parametrize('kind', [0, 1, 2, 3])
def test_wrong_length_does_not_enter_navigation_batch(navi, kind):
  n = navi
  frame = [n.route(), n.stub(), *n.heartbeat()][kind]
  address, data, bus = frame[1]
  n.tick(1.01, (Bus.pt, (address, data + b'\0', bus)))
  assert not any(n.parsers[Bus.pt].vl_all[address].values())


def test_compound_turns_are_not_guessed_as_independent_instructions(navi):
  n = navi
  assert n.tick(1.01, n.stub(129, -84.375)).vehicleNaviTurnInfo == -1
  n.tick(1.51, n.stub(169, -102.65625))
  ret = n.tick(2.03, *n.heartbeat())
  assert ret.vehicleNaviTurnInfo == -1


def test_small_negative_filtered_speed_at_stop_is_not_a_route_reset(navi):
  n = navi
  n.settled(1.01, n.stub())
  n.cs.totalDistance = -0.01
  ret = n.tick(2.03)
  assert ret.vehicleNaviTurnInfo == 1 and ret.vehicleNaviTurnDistance == 54


def test_overflow_cannot_hide_route_reset_and_retain_an_old_turn(navi):
  n = navi
  n.settled(1.01, n.stub())
  ret = n.tick(2.03, n.route(2, 0), *([n.route()] * 500))
  assert ret.vehicleNaviTurnInfo == -1
  assert n.settled(2.04, n.stub()).vehicleNaviTurnInfo == -1


def test_explicit_tbt_including_cancel_prevents_horizon_fallback(navi):
  n = navi
  cp = n.parsers[Bus.pt]
  n.tick(1.01, n.stub())
  assert n.cs.navi_turn.update(cp, 0., hda_fresh=True, link_class=0, tbt_present=True) is None
  assert n.tick(1.02, n.stub()).vehicleNaviTurnInfo == -1
  assert n.tick(10., n.route(), *n.heartbeat()).vehicleNaviTurnInfo == -1
  assert n.tick(10.01, n.stub()).vehicleNaviTurnInfo == -1


@pytest.mark.parametrize('icon,turn', [(0x46, 1), (0x08, -1), (0xFF, -1)])
def test_real_explicit_tbt_parser_owns_overlapping_geometry(navi, icon, turn):
  n = navi
  n.settled(1.01, n.stub(angle=90))
  ret = n.tick(2.03, n.tbt(TBT_DISPLAY_TYPE=icon, TBT_DISTANCE_TURN_POINT=100))
  assert ret.vehicleNaviTurnSource == 1 and ret.vehicleNaviTurnInfo == turn
  assert n.tick(6., n.route(), *n.heartbeat()).vehicleNaviTurnInfo == -1
  assert n.settled(6.01, n.stub(angle=90)).vehicleNaviTurnInfo == -1


def test_explicit_tbt_counts_down_between_display_steps(navi):
  n = navi
  ret = n.tick(1.01, n.tbt(TBT_DISPLAY_TYPE=0x43, TBT_DISTANCE_TURN_POINT=250, TBT_NEXT_DISTANCE=0xFFFF))
  assert (ret.vehicleNaviTurnSource, ret.vehicleNaviTurnInfo, ret.vehicleNaviTurnDistance) == (1, 2, 250)
  assert ret.vehicleNaviTurnDisplayType == 0x43
  n.cs.totalDistance += 6
  ret = n.tick(1.2, n.tbt(TBT_DISPLAY_TYPE=0x43, TBT_DISTANCE_TURN_POINT=250, TBT_NEXT_DISTANCE=0xFFFF))
  assert ret.vehicleNaviTurnDistance == pytest.approx(244)
  # Never below the next lower displayed step (10 m steps under 300 m).
  n.cs.totalDistance += 30
  ret = n.tick(1.4, n.tbt(TBT_DISPLAY_TYPE=0x43, TBT_DISTANCE_TURN_POINT=250, TBT_NEXT_DISTANCE=0xFFFF))
  assert ret.vehicleNaviTurnDistance == pytest.approx(240)


def test_explicit_tbt_reports_the_next_maneuver_distance(navi):
  n = navi
  ret = n.tick(1.01, n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=120, TBT_NEXT_DISTANCE=300, TBT_NEXT_SCALE=0))
  assert (ret.vehicleNaviTurnInfo, ret.vehicleNaviTurnNextDistance) == (1, 300.)
  ret = n.tick(1.2, n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=120, TBT_NEXT_DISTANCE=2, TBT_NEXT_SCALE=1,
                          TBT_NEXT_DIST_DECIMAL=5))
  assert ret.vehicleNaviTurnNextDistance == 2500.


def test_explicit_tbt_expires(navi):
  n = navi
  assert n.tick(1.01, n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=100)).vehicleNaviTurnInfo == 1
  ret = n.tick(3.2, *n.heartbeat())
  assert ret.vehicleNaviTurnInfo == -1 and ret.vehicleNaviTurnSource == 2


def test_shared_32_byte_camera_0x2a3_is_not_tbt_and_keeps_can_valid(navi):
  n = navi
  cp = n.parsers[Bus.navi]
  for i in range(40):
    ret = n.tick(1.01 + i * 0.01, (Bus.navi, (0x2A3, bytes(range(32)), cp.bus)))
  assert ret.vehicleNaviTurnSource == 2 and ret.vehicleNaviTurnInfo == -1
  assert cp.can_valid and not cp.bus_timeout
  # Valid 24-byte layout with a non-zero reserved byte is rejected too.
  _, dat, bus = n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=100)[1]
  bad = bytearray(dat)
  bad[4] = 1
  crc = hkg_can_fd_checksum(0x2A3, None, bad)
  bad[0], bad[1] = crc & 0xFF, crc >> 8  # valid CRC, so only the reserved-byte shape gate can reject it
  ret = n.tick(2., (Bus.navi, (0x2A3, bytes(bad), bus)))
  assert cp.vl[CANFD_NAVI_TBT_MSG]['TBT_DISPLAY_TYPE'] == 0x46  # the parser accepted the frame
  assert ret.vehicleNaviTurnSource != 1 and ret.vehicleNaviTurnInfo == -1


def test_carplay_icon_with_reused_short_distance_waits_for_confirmation(navi):
  n = navi
  carplay = {'TBT_SIDE_STREET': 0xFFFF, 'TBT_SCALE': 0, 'TBT_NEXT_DISTANCE': 0xFFFF}
  assert n.tick(1.0, n.tbt(TBT_DISPLAY_TYPE=0x43, TBT_DISTANCE_TURN_POINT=50, **carplay)).vehicleNaviTurnInfo == 2
  # The next icon arrives before its own distance: 50 m still belongs to the previous right turn.
  ret = n.tick(1.05, n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=50, **carplay))
  assert (ret.vehicleNaviTurnSource, ret.vehicleNaviTurnInfo, ret.vehicleNaviTurnDisplayType) == (1, -1, 0x46)
  # A later frame confirms it.
  assert n.tick(1.25, n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=50, **carplay)).vehicleNaviTurnInfo == 1


def test_carplay_icon_with_changed_distance_is_taken_at_once(navi):
  n = navi
  carplay = {'TBT_SIDE_STREET': 0xFFFF, 'TBT_SCALE': 0, 'TBT_NEXT_DISTANCE': 0xFFFF}
  assert n.tick(1.0, n.tbt(TBT_DISPLAY_TYPE=0x43, TBT_DISTANCE_TURN_POINT=50, **carplay)).vehicleNaviTurnInfo == 2
  ret = n.tick(1.05, n.tbt(TBT_DISPLAY_TYPE=0x46, TBT_DISTANCE_TURN_POINT=80, **carplay))
  assert (ret.vehicleNaviTurnInfo, ret.vehicleNaviTurnDistance) == (1, 80)


def test_missing_tbt_parser_never_invalidates_can():
  CP = structs.CarParams(carFingerprint=CAR.HYUNDAI_IONIQ_9)
  parsers = CarState.get_can_parsers_canfd(None, CP)
  navi = parsers[Bus.navi]
  navi.update([(int(10e9), [])])
  assert navi.can_valid and not navi.bus_timeout


@pytest.mark.parametrize('values,link,expected', [
  ({'TBT_DISPLAY_TYPE': 0x46, 'TBT_DISTANCE_TURN_POINT': 120}, 0, (1, 120.0)),
  ({'TBT_DISPLAY_TYPE': 0x43, 'TBT_DISTANCE_TURN_POINT': 2, 'TBT_SCALE': 1, 'TBT_DIST_DECIMAL': 3}, 0, (2, 2300.0)),
  ({'TBT_DISPLAY_TYPE': 0x47, 'TBT_DISTANCE_TURN_POINT': 400}, 1, (3, 400.0)),
  ({'TBT_DISPLAY_TYPE': 0x47, 'TBT_DISTANCE_TURN_POINT': 400}, 0, (1, 400.0)),
  ({'TBT_DISPLAY_TYPE': 0x93, 'TBT_DISTANCE_TURN_POINT': 900}, 1, (4, 900.0)),
  ({'TBT_DISPLAY_TYPE': 0x48, 'TBT_DISTANCE_TURN_POINT': 50}, 0, (7, 50.0)),
  ({'TBT_DISPLAY_TYPE': 0x48, 'TBT_DISTANCE_TURN_POINT': 50}, 2, (9, 50.0)),
  ({'TBT_DISPLAY_TYPE': 0x41, 'TBT_DISTANCE_TURN_POINT': 50, 'TBT_SIDE_STREET': 0xFFFF}, 0, (9, 50.0)),
  ({'TBT_DISPLAY_TYPE': 0x08, 'TBT_DISTANCE_TURN_POINT': 50}, 0, None),
  ({'TBT_DISPLAY_TYPE': 0x46, 'TBT_DISTANCE_TURN_POINT': 0xFFFF}, 0, None),
  ({'TBT_DISPLAY_TYPE': 0xEE, 'TBT_DISTANCE_TURN_POINT': 50}, 0, None),
])
def test_tbt_display_type_mapping_fails_closed(values, link, expected):
  decoded = CarState._decode_vehicle_navi_tbt(values, link)
  assert (None if decoded is None else (decoded["turn_info"], decoded["dist_m"])) == expected


def _stock_serv(monkeypatch, clock=None):
  serv = _serv(1)
  serv.lang, serv.szTBTMainText, serv.xTurnInfo, serv.xDistToTurn, serv.nGoPosDist = 'ko', '', -1, 0, 0
  serv.vehicle_navi_stock_turn, serv.vehicle_navi_guidance, serv.vehicle_navi_tbt_hold = None, None, None
  serv.vehicleNaviRouteDrive, serv.mapbox_nav_active, serv.mapbox_route_selected = True, False, False
  if clock is not None:
    monkeypatch.setattr(carrot_serv.time, 'monotonic', lambda: clock[0])
  return serv


def _tbt_cs(turn, dist, display, source=1):
  return SimpleNamespace(vehicleNaviTurnInfo=turn, vehicleNaviTurnDistance=float(dist),
                         vehicleNaviTurnSource=source, vehicleNaviTurnDisplayType=display)


def _track(serv, cs, delta_dist=0.):
  serv._update_vehicle_navi_stock_turn(cs, delta_dist)
  turn = serv._select_turn()
  return turn.turn_info, turn.dist


@pytest.mark.parametrize('owner', ['off', 'carrot', 'waze', 'mapbox', 'mapbox_route', 'other_turn', 'destination', 'none'])
def test_external_navigation_and_setting_own_atc(monkeypatch, owner):
  serv = _stock_serv(monkeypatch)
  serv.vehicleNaviRouteDrive = owner != 'off'
  serv.carrot_navi_active = owner == 'carrot'
  serv.active_kisa_count = 100 if owner == 'waze' else 0
  serv.mapbox_nav_active = owner == 'mapbox'
  serv.mapbox_route_selected = owner == 'mapbox_route'  # route kept while navInstruction dropped out
  serv.xTurnInfo, serv.xDistToTurn, serv.szTBTMainText = (4, 300., 'other') if owner == 'other_turn' else (-1, 0, 'ext')
  serv.nGoPosDist = 1000 if owner == 'destination' else 0
  serv._update_vehicle_navi_stock_turn(_tbt_cs(1, -10., 0, source=2))
  turn = serv._select_turn()
  if owner == 'none':
    assert turn == (1, -10., '좌회전', 0, None)
  else:
    assert (turn.turn_info, turn.dist, turn.text, turn.stock_display_type) == (serv.xTurnInfo, serv.xDistToTurn, serv.szTBTMainText, None)
  # The stock path never writes the external-navigation fields.
  assert (serv.xTurnInfo, serv.szTBTMainText) == ((4, 'other') if owner == 'other_turn' else (-1, 'ext'))


def test_explicit_close_city_turn_holds_through_the_intersection(monkeypatch):
  serv = _stock_serv(monkeypatch)
  assert _track(serv, _tbt_cs(2, 20, 0x43)) == (2, 20.)
  # The stock navi jumps to the next far maneuver before the apex: keep the right turn, counting down.
  assert _track(serv, _tbt_cs(1, 600, 0x46), 15.) == (2, 5.)
  assert _track(serv, _tbt_cs(1, 600, 0x46), 45.) == (1, 600.)


@pytest.mark.parametrize('turn,display', [(1, 0x46), (7, 0x48)])
def test_closer_new_instruction_replaces_the_held_turn(monkeypatch, turn, display):
  serv = _stock_serv(monkeypatch)
  _track(serv, _tbt_cs(2, 20, 0x43))
  selected = _track(serv, _tbt_cs(turn, 12, display), 1.)
  assert selected == ((1, 12.) if turn == 1 else (-1, 0))
  if turn == 7:
    assert serv._select_turn().stock_guidance[:3] == ('turn', 'uturn', 12.)


@pytest.mark.parametrize('turn,display,dist', [(-1, 0xFF, 600.), (-1, 0x46, 0.)])
def test_unknown_or_invalid_tbt_releases_the_hold(monkeypatch, turn, display, dist):
  serv = _stock_serv(monkeypatch)
  _track(serv, _tbt_cs(2, 20, 0x43))
  assert _track(serv, _tbt_cs(turn, dist, display), 5.)[0] == -1
  assert serv.vehicle_navi_tbt_hold is None


def test_carplay_roundabout_releases_the_city_turn_hold(monkeypatch):
  serv = _stock_serv(monkeypatch)
  _track(serv, _tbt_cs(2, 20, 0x43))
  assert _track(serv, _tbt_cs(10, 25, 0x44), 5.)[0] == -1
  assert serv._select_turn().stock_guidance[:3] == ('roundabout', 'right', 25.)


def test_tbt_stuck_at_zero_drops_the_turn_after_35_m(monkeypatch):
  clock = [100.]
  serv = _stock_serv(monkeypatch, clock)
  assert _track(serv, _tbt_cs(2, 0, 0x43)) == (2, 0.)
  seen = []
  for _ in range(4):
    clock[0] += 0.5
    seen.append(_track(serv, _tbt_cs(2, 0, 0x43), 10.))
  assert seen == [(2, -10.), (2, -20.), (2, -30.), (-1, 0)]
  assert _track(serv, _tbt_cs(2, 0, 0x43))[0] == -1  # still stuck at 0 m: no re-arm


def test_tbt_stuck_at_zero_drops_the_turn_after_8_s(monkeypatch):
  clock = [100.]
  serv = _stock_serv(monkeypatch, clock)
  _track(serv, _tbt_cs(1, 0, 0x46))
  clock[0] += 7.9
  assert _track(serv, _tbt_cs(1, 0, 0x46))[0] == 1
  clock[0] += 0.2
  assert _track(serv, _tbt_cs(1, 0, 0x46))[0] == -1


def test_apex_hold_never_sends_a_positive_distance(monkeypatch):
  serv = _stock_serv(monkeypatch, [100.])
  _track(serv, _tbt_cs(2, 5, 0x43))
  assert _track(serv, _tbt_cs(2, 0, 0x43), 1.) == (2, 0.)
  assert _track(serv, _tbt_cs(2, 0, 0x43), 3.) == (2, -3.)


def test_stock_uturn_is_shown_but_never_fed_to_atc(monkeypatch):
  serv = _stock_serv(monkeypatch)
  assert _track(serv, _tbt_cs(7, 5, 0x48))[0] == -1
  assert serv._select_turn().stock_guidance == ('turn', 'uturn', 5., '유턴')


class _SM(dict):
  def __init__(self):
    super().__init__()
    self.alive = {'navInstruction': False}
    self.valid = {'navInstruction': False}


@pytest.mark.parametrize('active_carrot', [0, 3, 4, 6])  # stock camera / section / school zone raise active_carrot
def test_stock_turn_is_shown_while_stock_speed_control_is_active(active_carrot):
  serv = _serv(1)
  serv.active_carrot, serv.active_kisa_count, serv.carrot_navi_active, serv.nRoadLimitSpeed = active_carrot, 0, False, 50
  inst = serv._nav_instruction_message(_SM(), carrot_serv.SelectedTurn(2, 120., '우회전', 0x43, None))
  assert inst.valid
  assert (inst.navInstructionCarrot.maneuverType, inst.navInstructionCarrot.maneuverModifier) == ('turn', 'right')
  assert inst.navInstructionCarrot.maneuverDistance == 120.


def test_no_guidance_sends_invalid_instruction():
  serv = _serv(1)
  serv.active_carrot, serv.active_kisa_count, serv.carrot_navi_active = 3, 0, False
  assert not serv._nav_instruction_message(_SM(), carrot_serv.SelectedTurn(-1, 0, '', None, None)).valid


class _NavSM(dict):
  def __init__(self, data):
    super().__init__(data)
    self.alive = {k: True for k in data}
    self.valid = {k: True for k in data}


def _mapbox_msg(maneuver_type, modifier, distance):
  msg = messaging.new_message('navInstruction').navInstruction
  msg.distanceRemaining, msg.timeRemaining, msg.speedLimit = 1000., 60., 0.
  msg.maneuverDistance, msg.maneuverType, msg.maneuverModifier = distance, maneuver_type, modifier
  return msg


UDP_LEFT_TURN = {"nRoadLimitSpeed": 50, "nTBTTurnType": 12, "nTBTDist": 150, "szTBTMainText": "Left at Main St",
                 "nTBTTurnTypeNext": -1, "nGoPosDist": 3000}
SHARED_FIELDS = ('xTurnInfo', 'xDistToTurn', 'szTBTMainText', 'nGoPosDist', 'xTurnInfoNext', 'xDistToTurnNext',
                 'nTBTTurnType', 'nTBTDist', 'navType', 'navModifier', 'mapbox_nav_active', 'active_count', 'active_kisa_count')


@pytest.fixture
def navi_cycle(monkeypatch):
  """Drive the real CarrotServ.update_navi cycle; record what ATC (update_auto_turn) receives and the carrotMan publish."""
  def make(setting=1, real_atc=False):
    values = {"VehicleNaviRouteDrive": setting, "IsMetric": 1, "AutoRoadSpeedLimitOffset": -1, "AutoNaviSpeedCtrlMode": 2,
              "AutoNaviSpeedSafetyFactor": 100, "VehicleNaviCanControl": 1,
              "AutoTurnControl": 2, "AutoTurnControlSpeedTurn": 20, "AutoTurnControlTurnEnd": 3, "AutoNaviSpeedDecelRate": 120}

    class Params:
      def __init__(self, *_args):
        pass

      def get(self, key):
        return str(values.get(key, 0))

      def get_int(self, key):
        return int(self.get(key))

      def get_float(self, key):
        return float(self.get(key))

      def get_bool(self, key):
        return bool(self.get_int(key))

    monkeypatch.setattr(carrot_serv, "Params", Params)
    serv = carrot_serv.CarrotServ()
    serv._update_carrot_navi = lambda _sm: False
    serv._update_gps = lambda *_args: 0.
    atc = []

    def update_auto_turn(_v, _sm, x_turn_info, x_dist_to_turn, check_steer=False):
      if check_steer:
        atc.append((x_turn_info, x_dist_to_turn))
      return 250., "none", 250., 0.
    if real_atc:
      real = serv.update_auto_turn

      def update_auto_turn(v, sm_, x_turn_info, x_dist_to_turn, check_steer=False):  # noqa: F811
        if check_steer:
          atc.append((x_turn_info, x_dist_to_turn))
        return real(v, sm_, x_turn_info, x_dist_to_turn, check_steer)
    serv.update_auto_turn = update_auto_turn
    CS = _car_state(speed_limit=0, distance=0, v_ego=10.)
    CS.vehicleNaviTurnInfo, CS.vehicleNaviTurnDistance, CS.vehicleNaviTurnSource, CS.vehicleNaviTurnDisplayType = 2, 20., 1, 0x43

    class SubMaster(dict):
      def __init__(self, **kw):
        super().__init__(**kw)
        self.alive = {"carState": True, "selfdriveState": True, "navInstruction": False}
        self.valid = {"navInstruction": False}

    sm = SubMaster(carState=CS, selfdriveState=SimpleNamespace(distanceTraveled=0.))
    sent = {}
    pm = SimpleNamespace(send=lambda name, message: sent.update({name: message}))

    def cycle(traveled, turn_dist=None, mapbox=None):
      sm['selfdriveState'].distanceTraveled = traveled
      if turn_dist is not None:
        CS.vehicleNaviTurnDistance = turn_dist
      if mapbox is not None:
        sm['navInstruction'] = _mapbox_msg(*mapbox)
        sm.alive['navInstruction'] = sm.valid['navInstruction'] = True
      serv.update_navi("", sm, pm, 200., [], [], 200., "gpsLocationExternal")
      cm = sent['carrotMan'].carrotMan
      assert (cm.xTurnInfo, cm.xDistToTurn) == (atc[-1][0], int(atc[-1][1]))  # ATC and the published message agree
      return atc[-1], cm

    return serv, CS, cycle
  return make


def test_cycle_stock_turn_reaches_atc_and_carrot_man(navi_cycle):
  serv, CS, cycle = navi_cycle()
  turn, cm = cycle(0.)
  assert turn == (2, 20.) and cm.szTBTMainText == serv._vehicle_navi_tbt_label(0x43, 2) != ''
  assert cycle(2., 18.)[0] == (2, 18.)
  assert (serv.xTurnInfo, serv.szTBTMainText) == (-1, '')  # never written into the external fields


def test_cycle_waze_connection_takes_over(navi_cycle):
  serv, CS, cycle = navi_cycle()
  assert cycle(0.)[0] == (2, 20.)
  serv.update_kisa({"kisawazecurrentspd": 50})  # Waze connects: active_carrot 2, no turn of its own
  assert cycle(2., 18.)[0][0] == -1


def test_cycle_external_sdi_only_connection_takes_over(navi_cycle):
  serv, CS, cycle = navi_cycle()
  assert cycle(0.)[0] == (2, 20.)
  serv.active_count, serv.active_sdi_count = 80, 80  # external app with SDI only: active_carrot 2, no turn
  assert cycle(2., 18.)[0][0] == -1


def test_cycle_external_udp_turn_takes_over_with_its_text(navi_cycle):
  serv, CS, cycle = navi_cycle()
  assert cycle(0.)[0] == (2, 20.)
  serv.update(dict(UDP_LEFT_TURN))
  turn, cm = cycle(2., 18.)
  assert turn[0] == 1 and cm.szTBTMainText == "Left at Main St"


@pytest.mark.parametrize('distance', [18.9, 95.])  # 18.9 truncates to the stock countdown's 18 m
def test_cycle_mapbox_takeover_with_the_same_maneuver_is_kept(navi_cycle, distance):
  serv, CS, cycle = navi_cycle()
  assert cycle(0.)[0] == (2, 20.)
  assert cycle(2., 18., mapbox=('turn', 'right', distance))[0] == (2, int(distance))


@pytest.mark.parametrize('seam', ['before_stock', 'before_select', 'after_select'])
def test_cycle_stock_setting_never_changes_external_state(navi_cycle, seam):
  """Same external inputs, setting on vs off, UDP guidance injected inside the cycle: identical shared state."""
  def run(setting):
    serv, CS, cycle = navi_cycle(setting)
    stock, select = serv._update_vehicle_navi_stock_turn, serv._select_turn
    inject = {'done': False}

    def udp_once():
      if not inject['done'] and serv.totalDistance >= 2.:
        inject['done'] = True
        serv.update(dict(UDP_LEFT_TURN))

    def stock_hook(*args):
      if seam == 'before_stock':
        udp_once()
      return stock(*args)

    def select_hook():
      if seam == 'before_select':
        udp_once()
      turn = select()
      if seam == 'after_select':
        udp_once()
      return turn
    serv._update_vehicle_navi_stock_turn, serv._select_turn = stock_hook, select_hook
    snapshots = []
    for traveled, dist in ((0., 20.), (2., 18.), (4., 16.), (6., 14.)):
      cycle(traveled, dist)
      snapshots.append({k: getattr(serv, k) for k in SHARED_FIELDS})
    assert inject['done'] and serv.xTurnInfo == 1
    return snapshots
  assert run(1) == run(0)


def test_cycle_stock_turn_drives_the_route_speed_window_and_turn_countdown(navi_cycle):
  serv, CS, cycle = navi_cycle()
  serv.update_params = lambda: None  # keep the modes set below
  serv.turnSpeedControlMode, serv.autoNaviCountDownMode = 2, 2
  CS.vehicleNaviTurnDistance = 800.
  _, cm = cycle(0.)
  assert cm.desiredSource != "route"  # mode 2: route speed only within -500..500 m of the selected turn
  CS.vehicleNaviTurnDistance = 300.
  _, cm = cycle(2.)
  assert cm.desiredSource == "route"
  assert 0 < cm.xTurnCountDown < 100  # countdown runs on the stock distance


def test_route_selection_hands_the_mapbox_route_flag_to_the_service(navi_cycle):
  """carrot_man route selection -> CarrotServ: a selected Mapbox route blocks stock ATC without navInstruction."""
  from openpilot.selfdrive.carrot.tests.test_carrot_navi_route_bridge import _man
  serv, CS, cycle = navi_cycle()
  man = _man()
  man.carrot_serv = serv
  assert cycle(0.)[0] == (2, 20.)
  man.route_source.mapbox = ((37.5, 127.0), (37.6, 127.1))
  man._select_navigation_route(None)  # Mapbox route selected; navInstruction stays dropped
  assert serv.mapbox_route_selected
  assert cycle(2., 18.)[0][0] == -1
  man.route_source.mapbox = ()
  man._select_navigation_route(None)
  assert not serv.mapbox_route_selected
  assert cycle(4., 16.)[0] == (2, 16.)


def test_cycle_stock_right_turn_drives_the_real_atc(navi_cycle):
  """No stub: AutoTurnControl 2 turns the stock right turn into the published atcType and a turn-speed target."""
  serv, CS, cycle = navi_cycle(real_atc=True)
  CS.vehicleNaviTurnDistance = 100.
  _, cm = cycle(0.)
  assert cm.atcType == "atc right" and cm.xTurnInfo == 2  # auto lane change toward the turn
  CS.vehicleNaviTurnDistance = 40.
  _, cm = cycle(60.)
  assert cm.atcType == "turn right"
  assert cm.desiredSource == "atc" and cm.desiredSpeed < 50
  CS.vehicleNaviTurnInfo = 7  # stock U-turn: display only, no ATC
  _, cm = cycle(70.)
  assert cm.xTurnInfo == -1 and cm.atcType == "none"
