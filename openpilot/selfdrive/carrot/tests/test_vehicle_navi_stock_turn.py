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


@pytest.mark.parametrize('owner', ['off', 'carrot', 'waze', 'mapbox', 'other_turn', 'destination', 'none'])
def test_external_navigation_and_setting_own_atc(owner):
  serv = _serv(1)
  serv.lang, serv.szTBTMainText, serv.xTurnInfo, serv.nGoPosDist = 'ko', '', -1, 0
  serv.vehicle_navi_tbt_active = False
  serv.vehicle_navi_tbt_hold = None
  serv.vehicleNaviRouteDrive = owner != 'off'
  serv.external_navigation_active = owner in ('carrot', 'waze')
  serv.mapbox_nav_active = owner == 'mapbox'
  serv.xTurnInfo = 4 if owner == 'other_turn' else -1
  serv.nGoPosDist = 1000 if owner == 'destination' else 0
  cs = SimpleNamespace(vehicleNaviTurnInfo=1, vehicleNaviTurnDistance=-10., vehicleNaviTurnSource=2, vehicleNaviTurnDisplayType=0)
  serv._apply_vehicle_navi_tbt(cs)
  assert serv.vehicle_navi_tbt_active == (owner == 'none')
  assert serv.vehicle_navi_tbt_hold is None
  if owner == 'none':
    assert (serv.xTurnInfo, serv.xDistToTurn, serv.szTBTMainText) == (1, -10, '좌회전')
    serv.xTurnInfo = -1  # per-cycle reset while no external navigation is active
    cs.vehicleNaviTurnInfo = -1
    serv._apply_vehicle_navi_tbt(cs)
    assert not serv.vehicle_navi_tbt_active and serv.szTBTMainText == ''


def test_explicit_close_city_turn_holds_through_the_intersection():
  serv = _serv(1)
  serv.lang, serv.szTBTMainText, serv.xTurnInfo, serv.nGoPosDist = 'ko', '', -1, 0
  serv.vehicle_navi_tbt_active = False
  serv.vehicle_navi_tbt_hold = None
  serv.vehicleNaviRouteDrive = True
  serv.mapbox_nav_active = False
  cs = SimpleNamespace(vehicleNaviTurnInfo=2, vehicleNaviTurnDistance=20., vehicleNaviTurnSource=1, vehicleNaviTurnDisplayType=0x43)
  serv._apply_vehicle_navi_tbt(cs)
  assert (serv.xTurnInfo, serv.xDistToTurn) == (2, 20.)
  # The stock navi jumps to the next far maneuver before the apex: keep the right turn, counting down.
  serv.xTurnInfo = -1
  cs.vehicleNaviTurnInfo, cs.vehicleNaviTurnDistance, cs.vehicleNaviTurnDisplayType = 1, 600., 0x46
  serv._apply_vehicle_navi_tbt(cs, delta_dist=15.)
  assert (serv.xTurnInfo, serv.xDistToTurn) == (2, 5.)
  serv.xTurnInfo = -1
  serv._apply_vehicle_navi_tbt(cs, delta_dist=45.)
  assert (serv.xTurnInfo, serv.xDistToTurn) == (1, 600.)


def _stock_serv(monkeypatch, clock=None):
  serv = _serv(1)
  serv.lang, serv.szTBTMainText, serv.xTurnInfo, serv.nGoPosDist = 'ko', '', -1, 0
  serv.vehicle_navi_tbt_active, serv.vehicle_navi_tbt_hold = False, None
  serv.vehicleNaviRouteDrive, serv.mapbox_nav_active, serv.external_navigation_active = True, False, False
  if clock is not None:
    monkeypatch.setattr(carrot_serv.time, 'monotonic', lambda: clock[0])
  return serv


def _tbt_cs(turn, dist, display, source=1):
  return SimpleNamespace(vehicleNaviTurnInfo=turn, vehicleNaviTurnDistance=float(dist),
                         vehicleNaviTurnSource=source, vehicleNaviTurnDisplayType=display)


def test_waze_takeover_withdraws_the_stock_turn(monkeypatch):
  serv = _stock_serv(monkeypatch)
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 20, 0x43))
  assert serv.xTurnInfo == 2
  # Waze connects: active_carrot 2 skips the per-cycle xTurnInfo reset and Waze supplies no turn.
  serv.external_navigation_active = True
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 18, 0x43), delta_dist=2.)
  assert serv.xTurnInfo == -1 and not serv.vehicle_navi_tbt_active and serv.vehicle_navi_tbt_hold is None


class _NavSM(dict):
  def __init__(self, data):
    super().__init__(data)
    self.alive = {k: True for k in data}
    self.valid = {k: True for k in data}


def _mapbox_sm(maneuver_type, modifier, distance):
  msg = messaging.new_message('navInstruction').navInstruction
  msg.distanceRemaining, msg.timeRemaining, msg.speedLimit = 1000., 60., 0.
  msg.maneuverDistance, msg.maneuverType, msg.maneuverModifier = distance, maneuver_type, modifier
  return _NavSM({'navInstruction': msg})


@pytest.mark.parametrize('distance', [18.9, 95.])  # 18.9 truncates to the stock countdown's 18 m
def test_mapbox_replacement_with_the_same_maneuver_is_kept(monkeypatch, distance):
  serv = _stock_serv(monkeypatch)
  serv.carrot_navi_active = serv.active_count = serv.active_kisa_count = 0
  serv.is_metric, serv.nRoadLimitSpeed = True, 0
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 20, 0x43))
  serv.xDistToTurn -= 2.  # update_navi counts down: stock right turn now at 18 m
  serv.update_nav_instruction(_mapbox_sm('turn', 'right', distance))
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 18, 0x43), delta_dist=2.)
  assert (serv.xTurnInfo, serv.xDistToTurn) == (2, int(distance)) and not serv.vehicle_navi_tbt_active


def test_carrot_navi_turn_with_the_same_maneuver_is_kept(monkeypatch):
  serv = _stock_serv(monkeypatch)
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 20, 0x43))
  serv.nTBTTurnType, serv.nTBTTurnTypeNext, serv.nTBTDist, serv.nTBTDistNext = 13, -1, 150, 0  # Carrot navi right turn
  serv._update_tbt()
  serv.external_navigation_active = True
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 18, 0x43), delta_dist=2.)
  assert serv.xTurnInfo == 2 and not serv.vehicle_navi_tbt_active


def test_udp_turn_written_while_stock_publishes_is_kept(monkeypatch):
  serv = _stock_serv(monkeypatch)
  serv.nTBTTurnType, serv.nTBTTurnTypeNext, serv.nTBTDist, serv.nTBTDistNext = 12, -1, 150, 0  # external left turn
  label = serv._vehicle_navi_tbt_label
  udp = threading.Thread(target=serv._update_tbt)

  def label_then_let_udp_try(*args):
    # Reviewer interleaving: the UDP thread runs between the stock field writes and the owner flag.
    udp.start()
    udp.join(0.2)
    assert udp.is_alive()  # blocked until the stock publication is complete
    return label(*args)
  monkeypatch.setattr(serv, '_vehicle_navi_tbt_label', label_then_let_udp_try)
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 20, 0x43))
  udp.join(2.)
  assert serv.xTurnInfo == 1 and not serv.vehicle_navi_tbt_active
  monkeypatch.setattr(serv, '_vehicle_navi_tbt_label', label)
  serv.external_navigation_active = True
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 18, 0x43), delta_dist=2.)
  assert serv.xTurnInfo == 1


def test_apex_hold_never_sends_a_positive_distance(monkeypatch):
  serv = _stock_serv(monkeypatch, [100.])
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 5, 0x43))
  serv.xTurnInfo = -1
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 0, 0x43), delta_dist=1.)
  assert (serv.xTurnInfo, serv.xDistToTurn) == (2, 0.)
  serv.xTurnInfo = -1
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 0, 0x43), delta_dist=3.)
  assert (serv.xTurnInfo, serv.xDistToTurn) == (2, -3.)


@pytest.mark.parametrize('turn,display,dist', [(-1, 0xFF, 600.), (-1, 0x46, 0.)])
def test_unknown_or_invalid_tbt_releases_the_hold(monkeypatch, turn, display, dist):
  serv = _stock_serv(monkeypatch)
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 20, 0x43))
  serv.xTurnInfo = -1
  serv._apply_vehicle_navi_tbt(_tbt_cs(turn, dist, display), delta_dist=5.)
  assert serv.xTurnInfo == -1 and not serv.vehicle_navi_tbt_active and serv.vehicle_navi_tbt_hold is None


def test_carplay_roundabout_releases_the_city_turn_hold(monkeypatch):
  serv = _stock_serv(monkeypatch)
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 20, 0x43))
  serv.xTurnInfo = -1
  serv._apply_vehicle_navi_tbt(_tbt_cs(10, 25, 0x44), delta_dist=5.)
  assert serv.xTurnInfo == -1 and not serv.vehicle_navi_tbt_active
  assert serv.vehicle_navi_guidance[:3] == ('roundabout', 'right', 25.)


def test_tbt_stuck_at_zero_drops_the_turn_after_35_m(monkeypatch):
  clock = [100.]
  serv = _stock_serv(monkeypatch, clock)
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 0, 0x43))
  assert (serv.xTurnInfo, serv.xDistToTurn) == (2, 0.)
  seen = []
  for _ in range(4):
    serv.xTurnInfo = -1
    clock[0] += 0.5
    serv._apply_vehicle_navi_tbt(_tbt_cs(2, 0, 0x43), delta_dist=10.)
    seen.append(serv.xTurnInfo)
  assert seen == [2, 2, 2, -1]
  assert serv.xDistToTurn == -30.  # counted down, not pinned at 0 m
  # Still stuck at 0 m: no re-arm.
  serv._apply_vehicle_navi_tbt(_tbt_cs(2, 0, 0x43), delta_dist=0.)
  assert serv.xTurnInfo == -1


def test_tbt_stuck_at_zero_drops_the_turn_after_8_s(monkeypatch):
  clock = [100.]
  serv = _stock_serv(monkeypatch, clock)
  serv._apply_vehicle_navi_tbt(_tbt_cs(1, 0, 0x46))
  serv.xTurnInfo = -1
  clock[0] += 7.9
  serv._apply_vehicle_navi_tbt(_tbt_cs(1, 0, 0x46), delta_dist=0.)
  assert serv.xTurnInfo == 1
  serv.xTurnInfo = -1
  clock[0] += 0.2
  serv._apply_vehicle_navi_tbt(_tbt_cs(1, 0, 0x46), delta_dist=0.)
  assert serv.xTurnInfo == -1 and not serv.vehicle_navi_tbt_active


def test_stock_uturn_is_shown_but_never_fed_to_atc(monkeypatch):
  serv = _stock_serv(monkeypatch)
  serv._apply_vehicle_navi_tbt(_tbt_cs(7, 5, 0x48))
  assert serv.xTurnInfo == -1 and not serv.vehicle_navi_tbt_active
  assert serv.vehicle_navi_guidance == ('turn', 'uturn', 5., '유턴')


class _SM(dict):
  def __init__(self):
    super().__init__()
    self.alive = {'navInstruction': False}
    self.valid = {'navInstruction': False}


@pytest.mark.parametrize('active_carrot', [0, 3, 4, 6])  # stock camera / section / school zone raise active_carrot
def test_stock_turn_is_shown_while_stock_speed_control_is_active(active_carrot):
  serv = _serv(1)
  serv.active_carrot, serv.active_kisa_count, serv.carrot_navi_active = active_carrot, 0, False
  serv.nRoadLimitSpeed, serv.xTurnInfo, serv.xDistToTurn, serv.szTBTMainText = 50, 2, 120., '우회전'
  serv.vehicle_navi_tbt_active, serv.vehicle_navi_tbt_display_type, serv.vehicle_navi_guidance = True, 0x43, None
  inst = serv._nav_instruction_message(_SM())
  assert inst.valid
  assert (inst.navInstructionCarrot.maneuverType, inst.navInstructionCarrot.maneuverModifier) == ('turn', 'right')
  assert inst.navInstructionCarrot.maneuverDistance == 120.


def test_no_guidance_sends_invalid_instruction():
  serv = _serv(1)
  serv.active_carrot, serv.active_kisa_count, serv.carrot_navi_active = 3, 0, False
  serv.xTurnInfo, serv.vehicle_navi_tbt_active, serv.vehicle_navi_guidance = -1, False, None
  assert not serv._nav_instruction_message(_SM()).valid


@pytest.fixture
def navi_cycle(monkeypatch):
  """Drive the real CarrotServ.update_navi cycle and record what ATC (update_auto_turn) receives."""
  values = {"VehicleNaviRouteDrive": 1, "IsMetric": 1, "AutoRoadSpeedLimitOffset": -1, "AutoNaviSpeedCtrlMode": 2,
            "AutoNaviSpeedSafetyFactor": 100, "VehicleNaviCanControl": 1}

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
  monkeypatch.setattr(serv, "_update_carrot_navi", lambda _sm: False)
  monkeypatch.setattr(serv, "_update_gps", lambda *_args: 0.)
  atc = []

  def update_auto_turn(_v, _sm, x_turn_info, x_dist_to_turn, check_steer=False):
    if check_steer:
      atc.append((x_turn_info, x_dist_to_turn))
    return 250., "none", 250., 0.
  monkeypatch.setattr(serv, "update_auto_turn", update_auto_turn)
  CS = _car_state(speed_limit=0, distance=0, v_ego=10.)
  CS.vehicleNaviTurnInfo, CS.vehicleNaviTurnDistance, CS.vehicleNaviTurnSource, CS.vehicleNaviTurnDisplayType = 2, 20., 1, 0x43

  class SubMaster(dict):
    def __init__(self, **kw):
      super().__init__(**kw)
      self.alive = {"carState": True, "selfdriveState": True, "navInstruction": False}
      self.valid = {"navInstruction": False}

  sm = SubMaster(carState=CS, selfdriveState=SimpleNamespace(distanceTraveled=0.))
  pm = SimpleNamespace(send=lambda *_args: None)

  def cycle(traveled, turn_dist=None, mapbox=None):
    sm['selfdriveState'].distanceTraveled = traveled
    if turn_dist is not None:
      CS.vehicleNaviTurnDistance = turn_dist
    if mapbox is not None:
      sm['navInstruction'] = _mapbox_sm(*mapbox)['navInstruction']
      sm.alive['navInstruction'] = sm.valid['navInstruction'] = True
    serv.update_navi("", sm, pm, 200., [], [], 200., "gpsLocationExternal")
    return atc[-1]

  return serv, CS, cycle


def test_cycle_stock_turn_reaches_atc_and_counts_down(navi_cycle):
  serv, CS, cycle = navi_cycle
  assert cycle(0.) == (2, 20.)
  assert cycle(2., 18.) == (2, 18.)


def test_cycle_waze_connection_withdraws_the_stock_turn(navi_cycle):
  serv, CS, cycle = navi_cycle
  assert cycle(0.) == (2, 20.)
  serv.update_kisa({"kisawazecurrentspd": 50})  # Waze connects: active_carrot 2, no turn of its own
  assert cycle(2., 18.)[0] == -1
  assert not serv.vehicle_navi_tbt_active


def test_cycle_external_sdi_only_connection_withdraws_the_stock_turn(navi_cycle):
  serv, CS, cycle = navi_cycle
  assert cycle(0.) == (2, 20.)
  serv.active_count, serv.active_sdi_count = 80, 80  # external app with SDI only: active_carrot 2, no turn
  assert cycle(2., 18.)[0] == -1


@pytest.mark.parametrize('distance', [18.9, 95.])
def test_cycle_mapbox_takeover_with_the_same_maneuver_is_kept(navi_cycle, distance):
  serv, CS, cycle = navi_cycle
  assert cycle(0.) == (2, 20.)
  assert cycle(2., 18., mapbox=('turn', 'right', distance)) == (2, int(distance))
  assert not serv.vehicle_navi_tbt_active


def test_cycle_udp_guidance_arriving_during_stock_cleanup_keeps_its_text(navi_cycle):
  serv, CS, cycle = navi_cycle
  assert cycle(0.) == (2, 20.)
  payload = {"nRoadLimitSpeed": 50, "nTBTTurnType": 12, "nTBTDist": 150, "szTBTMainText": "Left at Main St",
             "nTBTTurnTypeNext": -1, "nGoPosDist": 3000}
  udp = threading.Thread(target=serv.update, args=(payload,))
  locked = serv._apply_vehicle_navi_tbt_locked

  def cleanup_while_udp_arrives(*args):
    # Reviewer interleaving: UDP guidance lands after the stock apply took the lock, before its cleanup.
    udp.start()
    udp.join(0.2)
    assert udp.is_alive()  # guidance text and turn wait for the stock apply as one unit
    return locked(*args)
  serv._apply_vehicle_navi_tbt_locked = cleanup_while_udp_arrives
  cycle(2., 18.)
  udp.join(2.)
  assert (serv.xTurnInfo, serv.szTBTMainText) == (1, "Left at Main St") and not serv.vehicle_navi_tbt_active
