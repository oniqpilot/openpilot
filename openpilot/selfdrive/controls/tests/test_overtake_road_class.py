"""The expressway signal reaches overtake.py through the production Hyundai CarState path (stock 0x4A3 LinkClass)."""
import pytest

from opendbc.can.packer import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.hyundai import carstate as hyundai_carstate
from opendbc.car.hyundai.carstate import CarState
from opendbc.car.hyundai.values import CAR, HyundaiFlags
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.overtake import OvertakeAssist
from openpilot.selfdrive.controls.tests.test_overtake_io import FakeSM, build, messages

# The carState fields CarState._update_vehicle_navi_events writes that overtake_io reads for the road class.
ROAD_FIELDS = ('naviMotorway', 'naviTunnel', 'vehicleNaviFrwInfo', 'vehicleNaviJunctionType', 'vehicleNaviJunctionDistance')


class FakeParams:
  def get_int(self, key):
    return 0

  def get_bool(self, key):
    return key == "ControlsReady"  # lets CarState register the 0x4A3 frames it has seen

  def put_bool(self, key, value):
    pass

  def get(self, key):
    return repr({k: [] for k in range(-4, 8)}) if key == "FingerPrints" else ""


@pytest.fixture
def ioniq9(monkeypatch):
  monkeypatch.setattr(hyundai_carstate, "Params", FakeParams)
  CP = structs.CarParams.new_message()
  CP.carFingerprint = CAR.HYUNDAI_IONIQ_9
  CP.flags = int(HyundaiFlags.CANFD)
  CP.safetyConfigs = [structs.CarParams.SafetyConfig.new_message()]
  CS = CarState(CP)
  CS.controls_ready_count = 122
  parsers = CS.get_can_parsers_canfd(CP)
  CS.cp, CS.cp_cam, CS.cp_alt = parsers[Bus.pt], parsers[Bus.cam], parsers.get(Bus.alt)
  assert CS.hda_info_msg == "HDA_INFO_4A3"
  return CS, parsers, CANPacker("hyundai_canfd_generated")


def car_state(CS, parsers, packer, t, link_class, **hda):
  """One CarState update with a fresh 0x4A3 (or none when link_class is None); the real capnp CarState it fills."""
  frames = {bus: [] for bus in parsers}
  if link_class is not None:
    frames[Bus.pt].append(packer.make_can_msg("HDA_INFO_4A3", parsers[Bus.pt].bus,
                                              {"LinkClass": link_class, "Frwinfo": 0, **hda}))
  for bus, parser in parsers.items():
    parser.update([(int(round(t * 1e9)), frames[bus])])
  CS.monitor_fingerprint(parsers, True)
  ret = structs.CarState.new_message(vEgo=25.)
  CS._update_vehicle_navi_events(parsers[Bus.pt], ret, False, parsers.get(Bus.alt))
  return ret


def drive(ioniq9, seconds, link_class, t0=1., **hda):
  """Hyundai CarState -> overtake_io.build_inputs -> OvertakeAssist at model rate; road_class per frame."""
  CS, parsers, packer = ioniq9
  a, history = OvertakeAssist(), []
  for k in range(int(seconds / DT_MDL)):
    t = t0 + k * DT_MDL
    ret = car_state(CS, parsers, packer, t, link_class, **hda)
    i = build(FakeSM(t, messages(**{f: getattr(ret, f) for f in ROAD_FIELDS})), now=t)
    a.pre(i)
    history.append((t - t0, i.motorway, a.road_class(i), i.tunnel, a.junction_near(i)))
  return history


def test_link_class_motorway_held_60s_arms_the_road_class(ioniq9):
  history = drive(ioniq9, 61., link_class=1)
  assert all(motorway for _, motorway, *_ in history[5:])
  assert not any(road for t, _, road, *_ in history if t < 59.9)
  assert history[-1][2]


@pytest.mark.parametrize('link_class', [0, 2, None])
def test_no_motorway_link_class_never_arms(ioniq9, link_class):
  history = drive(ioniq9, 61., link_class=link_class)
  assert not any(motorway or road for _, motorway, road, *_ in history)


def test_stale_link_class_drops_the_motorway_signal(ioniq9):
  CS, parsers, packer = ioniq9
  assert car_state(CS, parsers, packer, 1., 1).naviMotorway
  assert car_state(CS, parsers, packer, 1.5, None).naviMotorway  # within the 2 s HDA timeout
  assert not car_state(CS, parsers, packer, 3.5, None).naviMotorway


@pytest.mark.parametrize('tunnel_exist', [1, 2, 3])
def test_stock_tunnel_indication_blocks_through_the_producer(ioniq9, tunnel_exist):
  history = drive(ioniq9, 2., link_class=1, TunnelExist=tunnel_exist)
  assert all(tunnel and junction for *_, tunnel, junction in history[5:])


def test_no_tunnel_and_a_stale_frame_read_as_no_stock_tunnel(ioniq9):
  history = drive(ioniq9, 2., link_class=1, TunnelExist=0)
  assert not any(tunnel for *_, tunnel, _ in history)
  CS, parsers, packer = ioniq9
  assert car_state(CS, parsers, packer, 10., 1, TunnelExist=1).naviTunnel
  assert not car_state(CS, parsers, packer, 12.5, None).naviTunnel   # past the 2 s HDA timeout


def junction_inputs(ioniq9, ahead_m, *, route_state=0, frw_info=0):
  """CarState's junction output with one known stock taper `ahead_m` metres ahead -> overtake inputs and gate."""
  CS, _, _ = ioniq9
  CS.totalDistance = 10_000.
  CS.vehicleNaviCurveRouteState = route_state
  CS.vehicleNaviJunctions = [{"start": 10_000. + ahead_m, "end": 10_000. + ahead_m + 200., "type": 1, "side": 2, "lane": 0,
                              "source": "taper"}] if ahead_m is not None else []
  ret = structs.CarState.new_message(vEgo=25.)
  CS._update_vehicle_navi_junction_output(ret, 1, frw_info, True)
  i = build(FakeSM(100., messages(**{f: getattr(ret, f) for f in ROAD_FIELDS + JUNCTION_FIELDS})))
  return ret, i, OvertakeAssist().junction_near(i)


JUNCTION_FIELDS = ('vehicleNaviJunctionAheadDistance',)


@pytest.mark.parametrize('ahead_m', [0., 599., 1000., 1499.])
def test_a_known_stock_junction_within_the_gate_range_blocks(ioniq9, ahead_m):
  ret, i, near = junction_inputs(ioniq9, ahead_m)
  assert near and i.junction_distance == pytest.approx(ahead_m)
  # The 600 m navigation output used by speed control and the display is unchanged.
  assert ret.vehicleNaviJunctionType == (1 if ahead_m <= 600. else 0)


@pytest.mark.parametrize('ahead_m', [1600., None])
def test_a_junction_beyond_the_range_or_none_known_leaves_the_gate_open(ioniq9, ahead_m):
  ret, i, near = junction_inputs(ioniq9, ahead_m)
  assert not near
  if ahead_m is None:
    assert i.junction_distance is None and ret.vehicleNaviJunctionAheadDistance == -1.
  else:
    assert i.junction_distance == pytest.approx(ahead_m) == ret.vehicleNaviJunctionAheadDistance


def test_junctions_are_unknown_without_stock_route_guidance(ioniq9):
  """Without route guidance (route state 2/3) stock navigation announces no junction distances at all: the gate then
  rests on Frwinfo (a fork within ~500 m) and the route-turn distance, as documented on JUNCTION_MIN_M."""
  ret, i, near = junction_inputs(ioniq9, 1000., route_state=3)
  assert ret.vehicleNaviJunctionAheadDistance == -1. and not near
  _, i, near = junction_inputs(ioniq9, None, route_state=3, frw_info=2)
  assert near
