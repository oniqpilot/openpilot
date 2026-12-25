"""What a comma that is not the owner's does (user decision 2026-12-25): driver monitoring, the start of a lane change, the tests that drive
the car by themselves, the stop gap and the cars held as dashcam only are openpilot's own; trials and uploads are off.
It uses only names 1.0.30 had, so it runs on that version too, and fails there."""
import ast
import random
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.structs import car
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import HyundaiFlags
from openpilot.cereal import log
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.blinker.tests.test_piggyback import ioniq9_params
from openpilot.oniq.lanechange.tests.test_lever import cs, model
from openpilot.oniq.settings import store
from openpilot.oniq.settings.tests.test_store import car_params
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
from openpilot.selfdrive.monitoring import dmonitoringd
from openpilot.selfdrive.monitoring.test_monitoring import msg_ATTENTIVE, msg_DISTRACTED

OFF, PRE, STARTING = log.LaneChangeState.off, log.LaneChangeState.preLaneChange, log.LaneChangeState.laneChangeStarting
AlertLevel = log.DriverMonitoringState.AlertLevel
OTHER, IONIQ_9 = "TOYOTA_COROLLA_TSS2", "HYUNDAI_IONIQ_9"
TRIALS = ("OniqCloseUp", "OniqGarageSpeed", "OniqAlleySpeed", "OniqSteadyHand", "OniqSteerSmooth")
FROM_1_0_30 = {"LaneChangeLeverOnly": True, "LaneChangeNeedTorque": 1, **dict.fromkeys(TRIALS, True)}  # what its manager stored on every comma


def boot(params):
  """manager_init's part: the first start on this comma, then every default that is not stored yet"""
  if (Path(BASEDIR) / "openpilot/oniq/public_start.py").exists():
    from openpilot.oniq import public_start
    public_start.init(params)
  for key in params.all_keys():
    if (default := params.get_default_value(key)) is not None and params.get(key) is None:
      params.put(key, default, block=True)


@pytest.fixture(params=["fresh", "from 1.0.30"])
def params(request):
  with OpenpilotPrefix():
    params = Params()
    if request.param != "fresh":
      for key, value in FROM_1_0_30.items():
        params.put(key, value, block=True)
    boot(params)
    yield params


class Stop(Exception):
  pass


def monitor(drive):
  """dmonitoringd's own loop. drive: a (seconds, driver, engaged) list, with a function in place of a tuple run at that point."""
  steps = [s for part in drive for s in ([part] if callable(part) else [part[1:]] * int(part[0] * 20))]
  sent, clock = [], [100.]

  class SM:
    updated = {'driverStateV2': True}
    valid = {'driverStateV2': True}

    def __init__(self, *a, **kw):
      self.data = {'extrinsicsCalibration': NS(rpyCalib=[0., 0., 0.]), 'modelV2': NS(meta=NS(disengagePredictions=NS(brakeDisengageProbs=[0.]))),
                   'carState': car.CarState.new_message(vEgo=20., gearShifter='drive')}

    def update(self, _timeout=0):
      clock[0] += .05
      while steps and callable(steps[0]):
        steps.pop(0)()
      if not steps:
        raise Stop
      driver, engaged = steps.pop(0)
      self.data |= {'driverStateV2': driver, 'selfdriveState': NS(enabled=engaged)}

    def __getitem__(self, name):
      return self.data[name]

    def all_checks(self):
      return True

  pub = NS(send=lambda name, msg: sent.append(msg.driverMonitoringState))
  with (patch.object(dmonitoringd.messaging, "SubMaster", SM), patch.object(dmonitoringd.messaging, "PubMaster", lambda names: pub),
        patch.object(dmonitoringd, "config_realtime_process", lambda *a: None),
        patch.object(dmonitoringd, "Ratekeeper", lambda *a, **kw: NS(keep_time=lambda: None)),
        patch.object(dmonitoringd.time, "monotonic", lambda: clock[0]),
        pytest.raises(Stop)):
    dmonitoringd.dmonitoringd_thread()
  return sent


@pytest.mark.parametrize("stored", [None, False, True])
def test_monitoring_is_on_while_engaged_whatever_is_stored(params, stored):
  if stored is not None:
    params.put_bool("AlwaysOnDM", stored, block=True)
  sent = monitor([(3, msg_ATTENTIVE, True), (15, msg_DISTRACTED, True)])
  assert sent[-1].alertLevel == AlertLevel.three
  assert all(s.alwaysOn is bool(stored) for s in sent)


def test_always_on_means_also_while_disengaged(params):
  drive = [(3, msg_ATTENTIVE, False), (15, msg_DISTRACTED, False)]
  assert all(s.alertLevel == AlertLevel.none for s in monitor(drive))
  params.put_bool("AlwaysOnDM", True, block=True)
  assert monitor(drive)[-1].alertLevel != AlertLevel.none


def test_a_tap_on_the_setting_clears_nothing(params):
  def tap(on):
    return lambda: params.put_bool("AlwaysOnDM", on, block=True)
  sent = monitor([(3, msg_ATTENTIVE, True), (15, msg_DISTRACTED, True), tap(True), (1, msg_DISTRACTED, True), tap(False), (1, msg_DISTRACTED, True)])
  assert [s.alert3Count for s in sent[-41:]] == [1] * 41 and sent[-1].alertLevel == AlertLevel.three


def modeld_helper(fingerprint):
  """The helper modeld builds for this car, from its own line."""
  tree = ast.parse((Path(BASEDIR) / "openpilot/selfdrive/modeld/modeld.py").read_text())
  call = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DH")
  from openpilot.oniq.lanechange.lever import LeverDesireHelper
  names = {"LeverDesireHelper": LeverDesireHelper, "ioniq9": fingerprint == IONIQ_9, "HyundaiFlags": HyundaiFlags,
           "CP": NS(carFingerprint=fingerprint, flags=int(HyundaiFlags.HAS_BSM))}
  return eval(compile(ast.Expression(call), "modeld.py", "eval"), names)


CLEAR = {"radar": NS(points=[]), "corner": NS(objects=[])}


def lane_change(helper, v_kph, nudge, side=CLEAR, seconds=6.):
  """The furthest a request to the left gets: the signal alone for a second, then with a nudge if asked for."""
  furthest = OFF
  lever = NS(sampleNs=0, cancelLeftNs=0, cancelRightNs=0, heldLamp=0, paintSampleNs=0)
  for i in range(int(seconds * 20)):
    now_ns = 10**12 + i * 50_000_000
    lever.sampleNs = now_ns
    pressed = nudge and i >= 60
    state = cs(left=i >= 40, v=v_kph / 3.6, pressed=pressed, torque=200. if pressed else 0.)
    helper.before_inference(state, lever, now_ns, **side)
    helper.update(state, True, .5, model(), now_ns=now_ns, **side)
    furthest = max(furthest, int(helper.lane_change_state))
  return furthest


@pytest.mark.parametrize("fingerprint", [OTHER, IONIQ_9])
@pytest.mark.parametrize("v_kph", [25, 60, 100])
def test_the_signal_alone_starts_no_lane_change(params, fingerprint, v_kph):
  assert lane_change(modeld_helper(fingerprint), v_kph, nudge=False) in (OFF, PRE)


@pytest.mark.parametrize("fingerprint", [OTHER, IONIQ_9])
def test_a_nudge_does_from_32_kph(params, fingerprint):
  assert lane_change(modeld_helper(fingerprint), 60, nudge=True) == STARTING
  assert lane_change(modeld_helper(fingerprint), 31, nudge=True) == OFF


def test_the_ioniq_9_starts_none_without_its_side_data(params):
  for missing in CLEAR:
    assert lane_change(modeld_helper(IONIQ_9), 60, nudge=True, side=CLEAR | {missing: None}) == PRE


@pytest.mark.parametrize("need_torque", [1, 0, -1])
def test_other_cars_change_lanes_as_stock_does(params, need_torque):
  params.put("LaneChangeNeedTorque", need_torque, block=True)
  for seed in range(20):
    rng, ours, stock = random.Random(seed), modeld_helper(OTHER), DesireHelper()
    left = right = pressed = beside = False
    active, v, torque = True, 15., 0.
    for i in range(1200):
      left ^= rng.random() < .02
      right ^= rng.random() < .01
      pressed ^= rng.random() < .05
      beside ^= rng.random() < .02
      active ^= rng.random() < (.005 if active else .1)
      v = min(max(v + rng.uniform(-.3, .3), 0.), 35.)
      torque = rng.uniform(-300, 300) if rng.random() < .1 else torque
      state = cs(left=left, right=right, v=v, pressed=pressed, torque=torque, lbsd=rng.random() < .02, rbsd=rng.random() < .02)
      radar = NS(points=[NS(dRel=0., yRel=3.3, vRel=0.)] if beside else [])
      prob, now_ns = rng.choice((0., .5)), 10**12 + i * 50_000_000
      ours.before_inference(state, None, now_ns, lateral_active=active, radar=radar)
      assert ours.desire == stock.desire  # what the model gets
      ours.update(state, active, prob, model(), now_ns=now_ns, radar=radar)
      stock.update(state, active, prob)
      assert (ours.model_lane_change_state, ours.lane_change_direction, ours.desire) == (
        stock.lane_change_state, stock.lane_change_direction, stock.desire), (seed, i)


@pytest.mark.parametrize("key", ["JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode", "StandstillSteerTest"])
def test_the_tests_that_drive_the_car_are_not_offered(params, key):
  params.put("CarParamsPersistent", car_params(), block=True)
  params.put_bool("IsOffroad", True, block=True)
  reader = store.ParamsReader(params)
  reader.refresh()
  assert key not in {item["key"] for item in store.items(reader)}
  assert store.change(params, reader.ctx, key, True, False) is not None
  assert not params.get_bool(key)


def test_the_lane_change_settings_are_offered_on_the_ioniq_9_only(params):
  titles = {"lane change by turn signal", "wait for a gap to change lanes"}
  for fields, shown in (({}, titles), ({"carFingerprint": OTHER, "brand": "toyota"}, set())):
    params.put("CarParamsPersistent", car_params(**fields), block=True)
    reader = store.ParamsReader(params)
    reader.refresh()
    assert {item["title"] for item in store.items(reader)} & titles == shown


def make_card():
  from openpilot.selfdrive.car.card import Car
  CP = ioniq9_params()
  CP.openpilotLongitudinalControl = True
  CI = CarInterface(CP)
  return Car(CI, interfaces[CI.CP.carFingerprint].RadarInterface(CI.CP))


def test_the_wheel_does_not_turn_by_itself_even_when_asked_over_ssh(params):
  params.put_bool("OpenpilotEnabledToggle", True, block=True)
  params.put_bool("StandstillSteerTest", True, block=True)
  assert make_card().standstill_steer is None


@pytest.mark.parametrize("alive,valid", [(True, True), (True, False), (False, True)])
def test_the_cars_own_hands_on_prompt_shows_unless_our_monitoring_runs(params, alive, valid):
  params.put_bool("OpenpilotEnabledToggle", True, block=True)
  card = make_card()
  card.initialized_prev = True
  seen = []
  card.CI.apply = lambda CC, now: (seen.append(getattr(card.CI.CC, "driver_watched", True)), (CC.actuators, []))[1]
  card.pm = NS(send=lambda *a: None)
  card.sm = NS(all_alive=lambda names=None: True, all_checks=lambda names=None: True, frame=1,
               alive={"driverMonitoringState": alive}, valid={"driverMonitoringState": valid})
  card.blinker_piggyback = NS(update=lambda CS, CC, now: CC)
  card.controls_update(NS(canValid=True), NS(actuators=None))
  assert seen == [alive and valid]


def test_the_shorter_stop_gap_is_the_ioniq_9s(params):
  for fingerprint, closer in ((IONIQ_9, True), ("HYUNDAI_IONIQ_5", False), (OTHER, False)):
    assert LongitudinalPlanner(NS(openpilotLongitudinalControl=True, carFingerprint=fingerprint)).closer_stop is closer


@pytest.mark.parametrize("key", TRIALS)
def test_the_trials_are_off(params, key):
  assert params.get(key) is False


@pytest.mark.parametrize("dongle_id", [None, "0123456789abcdef"])
def test_nothing_goes_to_comma(params, dongle_id):
  from openpilot.system.athena import registration
  from openpilot.system.manager.process_config import managed_processes
  if dongle_id is not None:
    params.put("DongleId", dongle_id, block=True)
  calls = []

  def refuse(endpoint, **kw):
    calls.append(endpoint)
    raise NotImplementedError  # the one error stock's registration loop lets through

  with (patch.object(registration, "api_get", refuse), patch.object(registration, "get_key_pair", lambda: ("RS256", "private", "public")),
        patch.object(registration.jwt, "encode", lambda *a, **kw: "token"), patch.object(registration.HARDWARE, "get_imei", lambda: "0")):
    try:
      registration.register()
    except NotImplementedError:
      pass
  assert calls == []
  assert params.get("DongleId") == dongle_id  # kept, for the day he turns uploads on
  assert not any(managed_processes[name].should_run(started, params, None) for name in ("uploader", "manage_athenad") for started in (False, True))
  assert not registration.is_registered_device()


# The cars comma's release branches only record with (is_release in opendbc). The Ioniq 9 is none of them.
DASHCAM_ON_RELEASE = {
  "ACURA_RDX_3G_MMR",
  "TOYOTA_RAV4_PRIME", "TOYOTA_SIENNA_4TH_GEN", "TOYOTA_YARIS",
  "AUDI_Q5_MK1", "PORSCHE_MACAN_MK1", "VOLKSWAGEN_CADDY_MK3", "VOLKSWAGEN_JETTA_MK6", "VOLKSWAGEN_PASSAT_NMS", "VOLKSWAGEN_SHARAN_MK2",
}


def platform(fingerprint, is_release):
  return interfaces[fingerprint].get_params(fingerprint, {bus: {} for bus in range(8)}, [], alpha_long=True, is_release=is_release, docs=False)


def test_the_cars_held_as_dashcam_only_are_those_of_commas_release(params):
  """With card's own call: what it changes for every car there is."""
  from openpilot.selfdrive.car import card
  asked = []

  def get_car(can_recv, can_send, set_obd, alpha_long, is_release, cached):
    asked.append(is_release)
    raise Stop

  with (patch.object(card, "get_car", get_car), patch.object(card.messaging, "recv_one_retry", lambda sock: NS(can=[0])), pytest.raises(Stop)):
    card.Car()
  assert {str(f) for f in interfaces if platform(f, asked[0]).to_bytes() != platform(f, False).to_bytes()} == DASHCAM_ON_RELEASE
  assert all(platform(f, asked[0]).dashcamOnly for f in DASHCAM_ON_RELEASE)
