"""BlinkerTurnSpeedCap (회전 중 속도 제한): a right blinker turn with the right road edge unknown is held to 11 km/h.

The 20:59 fixture is the logged right turn (drive 0000000b seg 10) one row per modelV2 frame: openpilot had speed
control, the driver never touched the accelerator, and the car went 12.6 -> 25.7 km/h through the turn.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.desire_lib import turn_speed_cap as tsc
from openpilot.selfdrive.controls.lib.desire_lib.turn_speed_cap import (BLINKER_TURN_SPEED_CAP_DEFAULT, BLINKER_TURN_SPEED_CAP_PARAM,
                                                                        TURN_SPEED_CAP_KPH, TurnSpeedCap,
                                                                        blinker_turn_speed_cap_enabled)
from openpilot.selfdrive.controls.tests.test_low_speed_limits import run_planner_until_mpc

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "turn_2059_right_20hz.json").read_text())
COL = {name: i for i, name in enumerate(FIXTURE["columns"])}
DESIRES = {"none": log.Desire.none, "turnRight": log.Desire.turnRight, "turnLeft": log.Desire.turnLeft}
DT = 0.05
DECEL = 1.2  # AutoNaviSpeedDecelRate default 120 (x0.01 m/s^2)
KPH = CV.KPH_TO_MS


def frames(rows=None, *, right_std=None, mirror=False, gas=None):
  """(time, model, carState) per fixture row. mirror: the same turn to the left (desire, wheel, torque, edges)."""
  for row in rows or FIXTURE["rows"]:
    desire = row[COL["desire"]]
    angle, torque = row[COL["steeringAngleDeg"]], row[COL["steeringTorque"]]
    stds = [row[COL["leftEdgeStd"]], row[COL["rightEdgeStd"]] if right_std is None else right_std]
    if mirror:
      desire = {"turnRight": "turnLeft"}.get(desire, desire)
      angle, torque, stds = -angle, -torque, stds[::-1]
    model = SimpleNamespace(meta=SimpleNamespace(desire=DESIRES[desire]), roadEdgeStds=stds)
    car = SimpleNamespace(steeringAngleDeg=angle, steeringTorque=torque, vEgo=row[COL["vEgo_kph"]] * KPH,
                          gasPressed=bool(row[COL["gasPressed"]]) if gas is None else gas(row[0]))
    yield row[0], model, car


def run(cap=None, **kw):
  cap = cap or TurnSpeedCap(DT)
  return [(t, car.vEgo, cap.update(model, car, DECEL, float(t))) for t, model, car in frames(**kw)]


def test_2059_right_turn_is_held_to_11_kph_for_the_episode():
  out = run()
  capped = [(t, v, lim) for t, v, lim in out if lim is not None]
  # Edge std first over 1.0 just after the turn desire (02.50); the episode ends when the wheel is back under 30 deg.
  assert capped[0][0] == "02.55"
  assert capped[-1][0] == "12.65"
  assert all(lim is None for t, _, lim in out if t >= "12.70")
  first_t, first_v, first_lim = capped[0]
  assert first_lim <= first_v  # starts at the current speed, never above
  at_cap = [t for t, _, lim in capped if lim == pytest.approx(TURN_SPEED_CAP_KPH * KPH)]
  assert at_cap[0] <= "03.75"  # 12.7 -> 11 km/h at 1.2 m/s^2 takes ~0.4 s; ramp then holds
  assert all(lim == pytest.approx(TURN_SPEED_CAP_KPH * KPH) for t, _, lim in capped if t >= at_cap[0])
  # What it would have changed: the log went up to 25.7 km/h inside the episode.
  assert max(v for _, v, _ in capped) / KPH == pytest.approx(25.7, abs=0.1)


def test_limit_comes_down_at_the_decel_rate_and_never_rises():
  # The fixture keeps the logged frame times (30-70 ms apart); each step drops by the rate times the real gap.
  capped = [(float(t), lim) for t, _, lim in run() if lim is not None]
  pairs = list(zip(capped, capped[1:], strict=False))
  assert all(b <= a + 1e-9 for (_, a), (_, b) in pairs)
  assert all(a - b <= DECEL * (tb - ta) + 1e-9 for (ta, a), (tb, b) in pairs)


def test_starting_fast_comes_down_gently():
  # 35 km/h when the turn starts (turn desire can fire up to 30-40 km/h): 1.2 m/s^2 down to 11 km/h, no step.
  rows = [[r[0], r[1], r[2], r[3], 35.0, 0, 2.3, 2.3] for r in FIXTURE["rows"] if "02.50" <= r[0] < "12.00"]
  limits = [lim for _, _, lim in run(rows=rows)]
  assert limits[0] == pytest.approx(35 * KPH - DECEL * DT)
  first_at_cap = next(i for i, lim in enumerate(limits) if lim <= TURN_SPEED_CAP_KPH * KPH + 1e-9)
  assert first_at_cap == pytest.approx((35 - 11) * KPH / DECEL / DT, abs=1)  # ~5.6 s


def test_known_right_edge_is_not_capped():
  assert all(lim is None for _, _, lim in run(right_std=0.6))


def test_unknown_latches_for_the_rest_of_the_episode():
  # 20:59 dips back under 1.0 m several times (02.74-03.25, 12.0-12.5); the cap holds.
  cap = TurnSpeedCap(DT)
  for t, model, car in frames():
    lim = cap.update(model, car, DECEL, float(t))
    if "02.55" <= t <= "12.65":
      assert lim is not None, t


def test_missing_edge_output_counts_as_unknown():
  # A modelV2 without roadEdgeStds (an empty list) must not crash plannerd mid-turn.
  cap, limits = TurnSpeedCap(DT), {}
  for t, model, car in frames():
    model.roadEdgeStds = []
    limits[t] = cap.update(model, car, DECEL, float(t))
  assert limits["02.50"] is not None and limits["12.65"] is not None and limits["12.70"] is None


def test_setting_off_is_not_capped():
  cap = TurnSpeedCap(DT)
  cap.enabled = False
  assert all(lim is None for _, _, lim in run(cap))


def test_left_turn_is_not_capped():
  assert all(lim is None for _, _, lim in run(mirror=True))


def test_no_turn_desire_is_not_capped():
  rows = [[r[0], "none", *r[2:6], 2.3, 2.3] for r in FIXTURE["rows"]]
  assert all(lim is None for _, _, lim in run(rows=rows))


def test_accelerator_turns_it_off_and_release_starts_again_from_the_current_speed():
  out = run(gas=lambda t: "05.00" <= t < "08.00")
  pressed = [lim for t, _, lim in out if "05.00" <= t < "08.00"]
  assert set(pressed) == {None}
  t, v, lim = next(x for x in out if x[0] >= "08.00")
  assert lim == pytest.approx(max(TURN_SPEED_CAP_KPH * KPH, v - DECEL * DT))


@pytest.fixture
def params():
  p = Params()
  yield p
  p.remove(BLINKER_TURN_SPEED_CAP_PARAM)


@pytest.mark.parametrize("default", (True, False))
def test_missing_value_takes_the_constant_default(params, monkeypatch, default):
  params.remove(BLINKER_TURN_SPEED_CAP_PARAM)
  monkeypatch.setattr(tsc, "BLINKER_TURN_SPEED_CAP_DEFAULT", default)
  assert blinker_turn_speed_cap_enabled(params) is default


def test_stored_value_wins(params):
  params.put_bool(BLINKER_TURN_SPEED_CAP_PARAM, False)
  assert blinker_turn_speed_cap_enabled(params) is False
  params.put_bool(BLINKER_TURN_SPEED_CAP_PARAM, True)
  assert blinker_turn_speed_cap_enabled(params) is True


def test_every_copy_of_the_default_matches_the_constant():
  header = (ROOT / "common" / "params_keys.h").read_text(encoding="utf-8")
  match = re.search(r'\{"BlinkerTurnSpeedCap", \{PERSISTENT, BOOL, "([01])"\}\}', header)
  assert match and bool(int(match.group(1))) is BLINKER_TURN_SPEED_CAP_DEFAULT
  assert Params().get_default_value(BLINKER_TURN_SPEED_CAP_PARAM) is BLINKER_TURN_SPEED_CAP_DEFAULT
  catalogue = json.loads((ROOT / "selfdrive" / "carrot_settings.json").read_text(encoding="utf-8"))
  entry = next(p for p in catalogue["params"] if p["name"] == BLINKER_TURN_SPEED_CAP_PARAM)
  assert bool(entry["default"]) is BLINKER_TURN_SPEED_CAP_DEFAULT
  assert any(BLINKER_TURN_SPEED_CAP_PARAM in group.get("params", []) for group in groups(catalogue))


def groups(node):
  if isinstance(node, dict):
    if "params" in node and isinstance(node["params"], list) and all(isinstance(p, str) for p in node["params"]):
      yield node
    for value in node.values():
      yield from groups(value)
  elif isinstance(node, list):
    for value in node:
      yield from groups(value)


# Planner: the production update() up to the MPC (test_low_speed_limits harness), 20:59 at 17 km/h mid-turn.
def planner_turn(n, start=0., **kw):
  """n planner updates 50 ms apart from start (s)."""
  cap = kw.pop("turn_speed_cap", None) or TurnSpeedCap(DT)
  args = {"v_ego": 17 * KPH, "desire": log.Desire.turnRight, "right_edge_std": 2.3, "steering_angle": -80.} | kw
  return [run_planner_until_mpc([], 0., turn_speed_cap=cap, now=start + i * DT, **args) for i in range(n)]


@pytest.mark.parametrize("mode", ["acc", "blended"])
def test_planner_lowers_every_cruise_target_to_11_kph(mode):
  results = planner_turn(40, mode=mode)
  assert results[0].v_cruise_kph == pytest.approx(17 - DECEL * DT * 3.6)  # starts at the current speed
  assert results[-1].v_cruise_kph == pytest.approx(TURN_SPEED_CAP_KPH)  # published cruiseTarget
  assert results[-1].carrot_v_cruise == pytest.approx(TURN_SPEED_CAP_KPH * KPH)  # what the acc MPC reads


@pytest.mark.parametrize("kw", [{"right_edge_std": 0.6}, {"gas_pressed": True}, {"desire": log.Desire.turnLeft},
                                {"desire": log.Desire.none, "steering_angle": 0.}], ids=["edge known", "gas", "left", "no turn"])
def test_planner_keeps_the_target_without_the_cap(kw):
  result = planner_turn(40, **kw)[-1]
  assert result.v_cruise_kph == pytest.approx(30.)  # the low-speed model cap floor, as without this feature
  assert result.carrot_v_cruise == pytest.approx(30 * KPH)


def test_planner_setting_off():
  cap = TurnSpeedCap(DT)
  cap.enabled = False
  assert planner_turn(40, turn_speed_cap=cap)[-1].v_cruise_kph == pytest.approx(30.)


def test_planner_never_raises_a_lower_target():
  # Carrot already below the cap (e.g. a stop): unchanged.
  assert planner_turn(40, carrot_v_cruise=2.0)[-1].carrot_v_cruise == 2.0


def test_planner_without_a_valid_model_is_not_capped():
  assert planner_turn(40, invalid={"modelV2"})[-1].v_cruise_kph == 62.


@pytest.mark.parametrize("invalid", [{"invalid": {"modelV2"}}, {"stale": {"modelV2"}}], ids=["invalid", "stale"])
def test_planner_lost_model_resets_the_turn(invalid):
  # Latched mid-turn, then the model drops out: the next turn (same side, edge known now) must not inherit the latch.
  cap = TurnSpeedCap(DT)
  assert planner_turn(10, turn_speed_cap=cap)[-1].v_cruise_kph < 17
  planner_turn(1, start=0.5, turn_speed_cap=cap, **invalid)
  assert (cap.limit, cap.edge_unknown, cap.episode.side) == (None, False, 0)
  assert planner_turn(10, start=0.55, turn_speed_cap=cap, right_edge_std=0.6)[-1].v_cruise_kph == pytest.approx(30.)


def ramp(hz, seconds, v=30 * KPH, start=0.):
  """The limit after `seconds` of updates at `hz` (right turn, edge unknown, constant speed)."""
  cap = TurnSpeedCap(DT)
  model = SimpleNamespace(meta=SimpleNamespace(desire=log.Desire.turnRight), roadEdgeStds=[0.5, 2.3])
  car = SimpleNamespace(steeringAngleDeg=-80., steeringTorque=0., vEgo=v, gasPressed=False)
  n = round(seconds * hz)
  return [cap.update(model, car, DECEL, start + k / hz) for k in range(n + 1)][-1]


@pytest.mark.parametrize("hz", [15, 20])
def test_ramp_decelerates_at_the_rate_whatever_the_update_rate(hz):
  # 1 s of updates (the first one steps the nominal 50 ms): the same drop at 15 Hz as at 20 Hz.
  assert ramp(hz, 1.) == pytest.approx(30 * KPH - DECEL * (DT + 1.))


def test_ramp_step_is_clamped_after_a_stall():
  cap = TurnSpeedCap(DT)
  model = SimpleNamespace(meta=SimpleNamespace(desire=log.Desire.turnRight), roadEdgeStds=[0.5, 2.3])
  car = SimpleNamespace(steeringAngleDeg=-80., steeringTorque=0., vEgo=30 * KPH, gasPressed=False)
  first = cap.update(model, car, DECEL, 100.)
  assert cap.update(model, car, DECEL, 102.) == pytest.approx(first - DECEL * tsc.MAX_STEP_S)
  assert cap.update(model, car, DECEL, 101.) == pytest.approx(first - DECEL * tsc.MAX_STEP_S)  # clock going back: no step
