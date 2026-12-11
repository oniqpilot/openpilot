import ast
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.cereal import log
from openpilot.selfdrive.carrot.carrot_functions import A_CRUISE_MAX_BP_CARROT
from openpilot.selfdrive.controls.lib.desire_lib.turn_speed_cap import TurnSpeedCap
from openpilot.selfdrive.controls.lib import low_speed_limits
from openpilot.selfdrive.controls.lib.cutin_predecel import apply_cutin_predecel_accel_limit
from openpilot.selfdrive.controls.lib.low_speed_limits import DOWNHILL_MIN_ACCEL, limit_accel_downhill, limit_cruise_to_model_speed
from openpilot.selfdrive.controls.lib.turn_accel import get_future_curvature, limit_accel_in_turns
from openpilot.selfdrive.modeld.constants import ModelConstants

TIMES = np.asarray(ModelConstants.T_IDXS)
RAMP_PITCH = math.radians(-7.5)  # Route 9 apartment ramp, 02:50:46-02:50:48.


@pytest.mark.parametrize("pitch_deg", [4.0, 0.0, -1.0, -2.0])
def test_flat_uphill_and_gentle_downhill_keep_the_ceiling(pitch_deg):
  assert limit_accel_downhill(1.9, math.radians(pitch_deg)) == 1.9


def test_ramp_ceiling_leaves_room_for_gravity():
  # Planned +1.9 on the -7.5 deg ramp becomes about 0.6; gravity adds about 1.3.
  assert limit_accel_downhill(1.9, RAMP_PITCH) == pytest.approx(1.9 - 9.81 * math.sin(math.radians(7.5)), abs=1e-6)
  assert limit_accel_downhill(1.9, RAMP_PITCH) == pytest.approx(0.62, abs=0.01)


def test_ceiling_phases_in_without_a_step():
  pitches = np.radians(np.arange(-1.5, -4.6, -0.05))
  ceilings = [limit_accel_downhill(1.9, p) for p in pitches]
  assert all(b <= a + 1e-9 for a, b in zip(ceilings, ceilings[1:], strict=False))
  assert max(abs(b - a) for a, b in zip(ceilings, ceilings[1:], strict=False)) < 0.05
  assert limit_accel_downhill(1.9, math.radians(-3.0)) == pytest.approx(1.9 - 0.5 * 9.81 * math.sin(math.radians(3.0)))


def test_steep_ramp_standstill_can_still_pull_away():
  assert limit_accel_downhill(1.6, math.radians(-10.0)) == DOWNHILL_MIN_ACCEL
  assert limit_accel_downhill(0.2, math.radians(-10.0)) == 0.2  # Never raises a lower ceiling.


@pytest.mark.parametrize("pitch", [math.nan, math.inf])
def test_invalid_pitch_keeps_the_ceiling(pitch):
  assert limit_accel_downhill(1.9, pitch) == 1.9


class Messages(dict):
  # SubMaster stand-in: every service valid and alive unless listed in invalid or stale. Its frequency check fails
  # (a 15 Hz model) when low_freq is set; the planner must not depend on it.
  def __init__(self, data, invalid=(), stale=(), low_freq=False, now=0.):
    super().__init__(data)
    self.logMonoTime = dict.fromkeys(data, int(now * 1e9))
    self.valid = {service: service not in invalid for service in data}
    self.alive = {service: service not in stale for service in data}
    self.low_freq = low_freq

  def all_checks(self, service_list):
    return not self.low_freq and all(self.valid[s] and self.alive[s] for s in service_list)


def run_planner_until_mpc(orientation, a_desired, *, accel_max=1.9, v_ego=4.0, v_cruise_kph=62., model_v=None,
                          mode='acc', carrot_v_cruise=None, invalid=(), stale=(), low_freq=False,
                          desire=log.Desire.none, right_edge_std=0.5, steering_angle=0., gas_pressed=False,
                          turn_speed_cap=None, now=0.):
  # Execute the production update() up to the MPC limits, as test_turn_accel does.
  path = Path(__file__).resolve().parents[1] / 'lib' / 'longitudinal_planner.py'
  tree = ast.parse(path.read_text(encoding='utf-8'))
  cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'LongitudinalPlanner')
  update = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'update')
  namespace = {'np': np, 'CV': SimpleNamespace(KPH_TO_MS=1/3.6, MS_TO_KPH=3.6), 'V_CRUISE_MAX': 145.,
               'V_CRUISE_UNSET': 255., 'LongCtrlState': SimpleNamespace(off='off'), 'ACCEL_MAX': 2., 'ACCEL_MIN': -3.5,
               'A_CRUISE_MIN': -2.,
               'get_coast_accel': lambda pitch: 0., 'get_future_curvature': get_future_curvature,
               'limit_accel_in_turns': limit_accel_in_turns, 'get_cutin_predecel_accel_limit': lambda _: None,
               'apply_cutin_predecel_accel_limit': apply_cutin_predecel_accel_limit,
               **{name: getattr(low_speed_limits, name) for name in dir(low_speed_limits) if not name.startswith('_')}}
  exec(compile(ast.Module(body=[update], type_ignores=[]), str(path), 'exec'), namespace)
  speed = v_ego if model_v is None else model_v
  model = SimpleNamespace(
    position=SimpleNamespace(x=TIMES * speed, y=np.zeros_like(TIMES), z=np.zeros_like(TIMES)),
    velocity=SimpleNamespace(x=np.full_like(TIMES, speed)), orientationRate=SimpleNamespace(z=np.zeros_like(TIMES)),
    action=SimpleNamespace(desiredVelocity=speed), meta=SimpleNamespace(desire=desire), roadEdgeStds=[0.5, right_edge_std])
  sm = Messages({'modelV2': model, 'selfdriveState': SimpleNamespace(experimentalMode=False),
        'carState': SimpleNamespace(vEgo=v_ego, vCruise=v_cruise_kph, vCluRatio=1., standstill=False, gasPressed=gas_pressed,
                                    steeringAngleDeg=steering_angle, steeringTorque=0.),
        'carControl': SimpleNamespace(orientationNED=orientation), 'radarState': None,
        'controlsState': SimpleNamespace(longControlState='pid', forceDecel=False, desiredCurvature=0., curvature=0.)},
                invalid, stale, low_freq, now)
  carrot = SimpleNamespace(update=lambda *args: v_cruise_kph, mode=mode, soft_hold_active=False,
                           v_cruise=v_cruise_kph / 3.6 if carrot_v_cruise is None else carrot_v_cruise,
                           get_carrot_accel=lambda _: accel_max, leadAccelResponse=5,
                           lane_change_active=False, autoNaviSpeedDecelRate=1.2)
  captured = []

  class StopBeforeSolver(Exception):
    pass

  def stop(*args):
    raise StopBeforeSolver

  planner = SimpleNamespace(CP=SimpleNamespace(openpilotLongitudinalControl=True),
                            mpc=SimpleNamespace(set_accel_limits=lambda *args: captured.extend(args), set_cur_state=stop),
                            a_desired=a_desired, reset_decel_timer=0, output_should_stop=False,
                            coasting_param_time=0., dt=0.05, vCluRatio=1., v_cruise_kph=0.,
                            turn_speed_cap=TurnSpeedCap(0.05) if turn_speed_cap is None else turn_speed_cap,
                            v_desired_filter=SimpleNamespace(update=lambda value: value),
                            parse_model=lambda _: (0., 0., 0., 0., 1.), update_lead_tracks=lambda _: (0, 0))
  with pytest.raises(StopBeforeSolver):
    namespace['update'](planner, sm, carrot)
  return SimpleNamespace(accel_max=captured[1], v_cruise_kph=planner.v_cruise_kph, carrot_v_cruise=carrot.v_cruise)


def test_planner_ramp_ceiling_follows_the_existing_slew_limit():
  # Entering the ramp with the flat-road plan at +1.9, the ceiling falls at the existing 0.05 per plan step.
  a_desired, ceilings = 1.9, []
  for _ in range(40):
    a_desired = run_planner_until_mpc([0., RAMP_PITCH, 0.], a_desired).accel_max
    ceilings.append(a_desired)
  assert ceilings[0] == pytest.approx(1.85)
  assert all(b <= a for a, b in zip(ceilings, ceilings[1:], strict=False))
  assert ceilings[-1] == pytest.approx(limit_accel_downhill(1.9, RAMP_PITCH))


@pytest.mark.parametrize("orientation", [[0., 0., 0.], [0., math.radians(3.5), 0.], []])
def test_planner_keeps_flat_uphill_and_missing_pose_ceiling(orientation):
  assert run_planner_until_mpc(orientation, 0.).accel_max == pytest.approx(1.9)


def test_planner_launch_on_ramp_uses_the_downhill_ceiling():
  assert run_planner_until_mpc([0., RAMP_PITCH, 0.], 0.).accel_max == pytest.approx(0.62, abs=0.01)


def test_planner_ramp_ceiling_with_valid_alive_low_frequency_car_control():
  # carControl valid and recent but below SubMaster's frequency bound: the -7.5 deg pitch still limits 1.9 to ~0.62.
  assert run_planner_until_mpc([0., RAMP_PITCH, 0.], 0., low_freq=True).accel_max == pytest.approx(0.62, abs=0.01)


def test_planner_ignores_stale_car_control_pitch():
  # Leveled out, but carControl stopped updating with its last -7.5 deg pitch: the ceiling is not reduced.
  assert run_planner_until_mpc([0., RAMP_PITCH, 0.], 0., stale={'carControl'}).accel_max == pytest.approx(1.9)


KPH = 1 / 3.6


@pytest.mark.parametrize("v_ego_kph, model_kph, set_kph, expected_kph", [
  (15, 28.4, 62, 34.08),  # Route 9 ramp, 02:50:46.9: the model planned 28 km/h, set 60.
  (9, 22.6, 62, 30.),  # Route 9 02:51:13: model 23 km/h, 30 km/h floor.
  (5, 3., 62, 30.),  # Standstill or stop ahead: the floor, never the model's stop speed.
  (15, 28.4, 25, 25.),  # Never above the set speed.
  (39.9, 20., 62, 30.),
])
def test_low_speed_cruise_capped_at_model_speed(v_ego_kph, model_kph, set_kph, expected_kph):
  capped = limit_cruise_to_model_speed(set_kph * KPH, v_ego_kph * KPH, model_kph * KPH)
  assert capped == pytest.approx(expected_kph * KPH)


@pytest.mark.parametrize("v_ego_kph, model_v", [(40., 20 * KPH), (60., 20 * KPH), (15., math.nan)])
def test_model_speed_cap_off_at_40_kph_or_without_model(v_ego_kph, model_v):
  assert limit_cruise_to_model_speed(62 * KPH, v_ego_kph * KPH, model_v) == 62 * KPH


def test_planner_caps_acc_cruise_target_at_model_speed():
  result = run_planner_until_mpc([], 0., v_ego=15 * KPH, model_v=28.4 * KPH)
  assert result.carrot_v_cruise == pytest.approx(28.4 * 1.2 * KPH)  # What the acc MPC reads.
  assert result.v_cruise_kph == pytest.approx(28.4 * 1.2)  # Published cruiseTarget.


def test_planner_keeps_carrot_stop_speed_below_the_cap():
  # Carrot's own lower target (e.g. the soft stop speed) is never raised.
  result = run_planner_until_mpc([], 0., v_ego=15 * KPH, model_v=28.4 * KPH, carrot_v_cruise=2.0)
  assert result.carrot_v_cruise == 2.0


@pytest.mark.parametrize("v_ego_kph, mode", [(45., 'acc'), (15., 'blended')])
def test_planner_model_cap_only_below_40_in_acc(v_ego_kph, mode):
  result = run_planner_until_mpc([], 0., v_ego=v_ego_kph * KPH, model_v=28.4 * KPH, mode=mode)
  assert result.carrot_v_cruise == pytest.approx(62 * KPH)
  assert result.v_cruise_kph == 62.


def test_planner_ignores_invalid_model_speed():
  # An invalid or stale modelV2 frame with desiredVelocity 0 at 35 km/h and 60 set: no cap, the target stays 60.
  for bad in ({'invalid': {'modelV2'}}, {'stale': {'modelV2'}}):
    result = run_planner_until_mpc([], 0., v_ego=35 * KPH, v_cruise_kph=60., model_v=0., **bad)
    assert result.v_cruise_kph == 60.
    assert result.carrot_v_cruise == pytest.approx(60 * KPH)
  assert run_planner_until_mpc([], 0., v_ego=35 * KPH, v_cruise_kph=60., model_v=0.).v_cruise_kph == 30.  # valid


def test_planner_caps_with_a_fresh_valid_15_hz_model():
  # A valid, recent modelV2 arriving at 15 Hz fails SubMaster's frequency check; the cap still applies.
  result = run_planner_until_mpc([], 0., v_ego=35 * KPH, v_cruise_kph=60., model_v=24 * KPH, low_freq=True)
  assert result.v_cruise_kph == pytest.approx(30.)
  assert result.carrot_v_cruise == pytest.approx(30 * KPH)


def test_unset_accel_set_1_defaults_to_160():
  # An unset param takes its params_keys.h default (manager writes it at startup). CruiseMaxVals1 (10-40 km/h) is
  # 160, so the low-speed ceiling is 1.6 m/s^2, not the old 2.0. The settings catalog shows the same default.
  root = Path(__file__).resolve().parents[4]
  keys = (root / 'openpilot/common/params_keys.h').read_text(encoding='utf-8')
  defaults = [int(re.search(rf'\{{"CruiseMaxVals{i}", \{{PERSISTENT, INT, "(\d+)"\}}\}}', keys).group(1)) for i in range(7)]
  assert defaults[1] == 160
  for kph in (10, 25, 39):
    assert np.interp(kph / 3.6, A_CRUISE_MAX_BP_CARROT, defaults) / 100. == pytest.approx(1.6)
  catalog = json.loads((root / 'openpilot/selfdrive/carrot_settings.json').read_text(encoding='utf-8'))
  setting = next(x for x in catalog['params'] if x.get('name') == 'CruiseMaxVals1')
  assert setting['default'] == defaults[1]
