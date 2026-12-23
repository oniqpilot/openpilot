from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib import longitudinal_planner
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import CLOSER_STOP_OFFSET, LongitudinalMpc
from openpilot.selfdrive.modeld.constants import ModelConstants
from opendbc.car.hyundai.values import CAR as HYUNDAI

Personality = log.LongitudinalPersonality


def make_lead(d_rel, v_ego, v_lead=0.0, present=True):
  return SimpleNamespace(present=present, radar=present, radarTrackId=7 if present else -1, dRel=d_rel, vLead=v_lead, vRel=v_lead - v_ego,
                         aLeadK=0.0, aLeadTau=1.5, modelProb=0.99 if present else 0.0)


def approach(mpc, v_ego, distances, v_lead=0.0):
  for d_rel in distances:
    mpc.set_weights(True, personality=Personality.aggressive)
    mpc.set_cur_state(v_ego, 0.0)
    mpc.update(None, SimpleNamespace(leadOne=make_lead(d_rel, v_ego, v_lead), leadTwo=make_lead(0.0, v_ego, present=False)), personality=Personality.aggressive)
  return mpc.stop_offset


@pytest.fixture
def mpc():
  m = LongitudinalMpc()
  m.closer_stop = True
  return m


def test_gentle_approach_gets_the_shorter_gap(mpc):
  assert approach(mpc, 3.0, [30.0 - 0.15 * i for i in range(40)]) == pytest.approx(CLOSER_STOP_OFFSET)


def test_firm_approach_keeps_the_full_gap(mpc):
  # 42 km/h, stopped bus seen at 65 m
  assert approach(mpc, 11.7, [65.0 - 0.585 * i for i in range(60)]) == 0.0


def test_offset_is_given_back_when_the_stop_turns_firm(mpc):
  assert approach(mpc, 3.0, [30.0 - 0.15 * i for i in range(40)]) > 1.0
  assert approach(mpc, 5.0, [20.0 - 0.25 * i for i in range(30)]) == 0.0


def test_offset_is_given_back_at_creep_speed_when_the_room_closes(mpc):
  assert approach(mpc, 3.0, [30.0 - 0.15 * i for i in range(40)]) > 1.0
  assert approach(mpc, 1.9, [7.0 - 0.095 * i for i in range(30)]) == 0.0


def test_offset_stays_through_the_end_of_a_gentle_stop(mpc):
  assert approach(mpc, 3.0, [30.0 - 0.15 * i for i in range(40)]) == pytest.approx(CLOSER_STOP_OFFSET)
  approach(mpc, 3.0, [20.0, 16.0])
  for v_ego in (2.5, 2.0, 1.5, 1.0, 0.5):  # an even 0.4 m/s^2 to the shortened gap
    assert approach(mpc, v_ego, [4.5 + v_ego ** 2 / 0.8]) == pytest.approx(CLOSER_STOP_OFFSET), v_ego


def test_offset_stays_in_a_rolling_queue(mpc):
  assert approach(mpc, 3.0, [30.0 - 0.15 * i for i in range(40)]) == pytest.approx(CLOSER_STOP_OFFSET)
  approach(mpc, 1.5, [20.0, 15.5, 11.0, 6.5])
  assert approach(mpc, 0.9, [4.8] * 30, v_lead=0.9) == pytest.approx(CLOSER_STOP_OFFSET)


def test_queue_at_rest_does_not_start_a_closer_stop(mpc):
  assert approach(mpc, 0.0, [20.0] * 40) == 0.0


def published_target(monkeypatch, personality, closer_stop, v_ego=1.5, d_rel=3.6):
  monkeypatch.setattr(longitudinal_planner, "stop_feature_enabled", lambda key, params=None: closer_stop and key == "CloserLeadStop")
  for name in ("RoadSpeedLimit", "SpeedCameraSlowdown", "LongPack", "EarlyLeadDecel", "SmoothModelStop"):
    monkeypatch.setattr(getattr(longitudinal_planner, name), "create", classmethod(lambda cls, *args, **kwargs: None))
  CP = SimpleNamespace(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5, radarUnavailable=False,
                       carFingerprint=HYUNDAI.HYUNDAI_IONIQ_9)
  planner = longitudinal_planner.LongitudinalPlanner(CP, init_v=v_ego)
  car = SimpleNamespace(vEgo=v_ego, vEgoRaw=v_ego, aEgo=0.0, vCruise=60.0, vEgoCluster=v_ego, standstill=False, gasPressed=False, brakePressed=False,
                        cruiseState=SimpleNamespace(standstill=False), steeringAngleDeg=0.0)
  steps = len(ModelConstants.T_IDXS)
  model_lead = SimpleNamespace(prob=0.0, x=[0.0], a=[0.0] * len(ModelConstants.LEAD_T_IDXS))
  model = SimpleNamespace(action=SimpleNamespace(desiredAcceleration=0.5, shouldStop=False),
                          position=SimpleNamespace(x=[2.0 * i for i in range(steps)], t=ModelConstants.T_IDXS),
                          velocity=SimpleNamespace(x=[v_ego] * steps), orientationRate=SimpleNamespace(z=[]), leadsV3=[model_lead, model_lead])

  class Snapshot(dict):
    valid = {'carState': True, 'modelV2': True, 'radarState': True}
    logMonoTime = {}

    def all_checks(self, *args):
      return True

  for frame in range(20):
    now = 1_000_000_000 + frame * 50_000_000
    sm = Snapshot(carState=car, modelV2=model, vehicleParameters=SimpleNamespace(roll=0.0),
                  selfdriveState=SimpleNamespace(personality=personality, enabled=True, experimentalMode=False),
                  controlsState=SimpleNamespace(forceDecel=False, longControlState=LongCtrlState.pid),
                  radarState=SimpleNamespace(leadOne=make_lead(d_rel + v_ego * 0.05 * (19 - frame), v_ego), leadTwo=make_lead(0.0, v_ego, present=False),
                                             mdMonoTime=now))
    sm.logMonoTime = {'carState': now, 'modelV2': now, 'radarState': now}
    planner.update(sm)
  return planner.published_a_target, planner.output_a_target


@pytest.mark.parametrize("closer_stop", [True, False])
@pytest.mark.parametrize("personality", [Personality.aggressive, Personality.standard, Personality.relaxed])
def test_queue_guard_does_not_depend_on_settings(monkeypatch, personality, closer_stop):
  published, planned = published_target(monkeypatch, personality, closer_stop)
  assert published < planned - 0.3


def confirmations(ranges, speeds, track=7):
  """Feeds 20 Hz radar reports of a stopped lead: does the guard trust it after each one?"""
  CP = SimpleNamespace(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5, radarUnavailable=False,
                       carFingerprint=HYUNDAI.HYUNDAI_IONIQ_9)
  planner = longitudinal_planner.LongitudinalPlanner(CP)
  out = []
  for i, (d_rel, v_ego) in enumerate(zip(ranges, speeds, strict=True)):
    now = 1_000_000_000 + i * 50_000_000
    lead = make_lead(d_rel, v_ego)
    sm = type("Snapshot", (dict,), {"valid": {"radarState": True}, "logMonoTime": {"modelV2": now, "radarState": now}})(
      radarState=SimpleNamespace(leadOne=lead, mdMonoTime=now))
    out.append(planner.update_queue_lead(sm, True))
  return out


def test_range_switch_does_not_delay_the_guard():
  ranges = [5.975 - 0.075 * i for i in range(5)] + [3.6 - 0.075 * i for i in range(6)]
  got = confirmations(ranges, [1.5] * 11)
  assert not any(got[:5]) and all(got[5:])


def test_flat_range_is_trusted_no_longer_once_the_car_moves():
  speeds = [0.2] * 6 + [min(1.5, 0.2 + 0.04 * i) for i in range(60)]
  got = confirmations([3.6] * len(speeds), speeds)
  lost = next(i for i, v in enumerate(speeds) if v > 1.0)
  assert not any(got[lost:])


def test_drifting_reflection_point_keeps_the_guard():
  ranges = [3.4 - 0.04 * i for i in range(6)] + [3.28, 3.36] + [3.32 - 0.04 * i for i in range(10)]
  assert all(confirmations(ranges, [0.8] * len(ranges))[5:])


def test_range_that_settles_after_a_few_moving_samples_is_not_trusted():
  assert not any(confirmations([4.45, 4.32] + [4.19] * 40, [4.5] * 42))


def test_range_that_jumps_back_and_forth_is_not_trusted():
  ranges = [4.45, 4.275, 4.10, 3.925] + [4.425, 3.925] * 15
  assert not any(confirmations(ranges, [3.5] * len(ranges))[5:])


def test_switches_with_time_between_keep_the_guard():
  ranges = [r - 0.05 * i for i, r in enumerate(([4.2] * 6 + [6.7] * 6) * 3)]
  assert all(confirmations(ranges, [1.0] * len(ranges))[5:])


def test_two_reflection_points_that_both_close_keep_the_guard():
  for v_ego in (0.5, 1.0, 3.9):
    ranges = [5.2 - 0.05 * v_ego * i + (0.55 if i >= 4 and i % 2 else 0.0) for i in range(24)]
    assert all(confirmations(ranges, [v_ego] * len(ranges))[6:]), v_ego
  ranges = [4.4 - 0.05 * i for i in range(12)] + [6.2, 6.15, 3.7, 3.65, 6.0]
  assert all(confirmations(ranges, [1.0] * len(ranges))[5:])


def test_two_standing_reflection_points_are_not_trusted():
  for v_ego in (1.0, 2.0, 3.5, 4.9):
    ranges = [4.45 - 0.05 * v_ego * i for i in range(4)] + [4.425, 3.925] * 20
    assert not any(confirmations(ranges, [v_ego] * len(ranges))[12:]), v_ego


def test_hold_outlasts_a_doubted_range_but_not_a_lost_or_departing_lead():
  CP = SimpleNamespace(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5, radarUnavailable=False,
                       carFingerprint=HYUNDAI.HYUNDAI_IONIQ_9)
  for d_rel, tracked, held in ((3.38, True, True), (3.38, False, False), (3.46, True, False)):
    planner = longitudinal_planner.LongitudinalPlanner(CP)
    assert not planner.queue_hold(False, make_lead(3.2, 0.8), 0.8, True, tracked=True)  # only a confirmed lead starts it
    assert planner.queue_hold(True, make_lead(3.2, 0.8), 0.8, True, tracked=True)
    assert planner.queue_hold(False, make_lead(d_rel, 0.8), 0.8, False, tracked=tracked) == held


def test_trusted_range_that_stops_moving_loses_the_guard():
  ranges = [6.0 - 0.1 * i for i in range(20)] + [4.1] * 20
  got = confirmations(ranges, [2.0] * 40)
  assert all(got[5:20]) and not any(got[25:])


def test_small_speed_error_at_a_crawl_keeps_the_guard():
  assert all(confirmations([3.8] * 400, [0.08] * 400)[5:])
