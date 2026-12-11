"""BlinkerTurnDesire (깜빡이 회전 보조): the setting that lets a blinker turn become a model turn desire.

Inputs follow the 2026-12-10 20:59 right turn (drive 0000000b seg 10): right blinker at 12.7 km/h, no lane lines,
no road edge on the right (`hioniq-right-turn-curb-report.md`). This is a unit test from those numbers, not a log replay.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib import desire_helper as dh_module
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.desire_lib import turn_yield
from openpilot.selfdrive.controls.lib.desire_lib.constants import LaneChangeDirection, LaneChangeState, TurnDirection
from openpilot.selfdrive.controls.lib.desire_lib.turn_yield import (BLINKER_TURN_DESIRE_DEFAULT, BLINKER_TURN_DESIRE_PARAM,
                                                                    blinker_turn_desire_enabled)

ROOT = Path(__file__).resolve().parents[3]
KEY = BLINKER_TURN_DESIRE_PARAM


def car_state(v_kph, right=True, a_ego=0.0):
  return SimpleNamespace(canValid=True, leftBlinker=not right, rightBlinker=right, vEgo=v_kph * CV.KPH_TO_MS, aEgo=a_ego,
                         trailerConnected=False, steeringTorque=0.0, steeringPressed=False, steeringAngleDeg=0.0)


def carrot_man(atc_type="none"):
  return SimpleNamespace(atcType=atc_type, carrotCmdIndex=0, carrotCmd="", carrotArg="")


def laneless(side):
  side.lane_available = False
  side.edge_available = False
  side.dist_to_edge_far = 5.0
  side.lane_change_available_geom = False
  side.lane_change_available = False
  side.side_object_detected = False
  side.bsd_hold_counter = 0
  side.lane_line_info_mod = 0
  side.lane_line_info_edge_detect = False
  side.lane_change_available_released = False
  side.lane_available_trigger = False
  side.lane_appeared = False
  side.lane_exist_count.counter = 0


def make_helper():
  helper = DesireHelper()
  helper._process_sides = lambda car, model, radar: None
  helper._check_desire_state = lambda model, car, maneuver: None
  laneless(helper.left)
  laneless(helper.right)
  return helper


def drive(helper, cs, cm, frames=40):
  desires = []
  for _ in range(frames):
    desires.append(helper.update(cs, SimpleNamespace(), True, 0.0, cm, SimpleNamespace()))
  return desires


@pytest.fixture
def params():
  p = Params()
  yield p
  p.remove(KEY)


CASES = [
  pytest.param(car_state(12.7), carrot_man(), log.Desire.turnRight, id="20:59 right blinker 12.7 km/h"),
  pytest.param(car_state(12.7, right=False), carrot_man(), log.Desire.turnLeft, id="left blinker 12.7 km/h"),
  pytest.param(car_state(35.0, a_ego=-1.5), carrot_man(), log.Desire.turnRight, id="braking at 35 km/h"),
  pytest.param(SimpleNamespace(**{**vars(car_state(12.7)), "rightBlinker": False}), carrot_man("turn right"),
               log.Desire.turnRight, id="ATC turn right"),
]


@pytest.mark.parametrize("cs,cm,turn", CASES)
def test_setting_on_keeps_the_turn_desire(params, cs, cm, turn):
  params.put_bool(KEY, True)
  assert turn in drive(make_helper(), cs, cm)


@pytest.mark.parametrize("cs,cm,turn", CASES)
def test_setting_off_never_emits_a_turn_or_a_lane_change(params, cs, cm, turn):
  params.put_bool(KEY, False)
  helper = make_helper()
  desires = drive(helper, cs, cm)
  assert set(desires) == {log.Desire.none}
  assert helper.lane_change_state == LaneChangeState.off
  assert helper.turn_direction == TurnDirection.none
  assert helper.lane_change_direction == LaneChangeDirection.none


def test_setting_is_read_at_construction_and_live(params):
  params.put_bool(KEY, False)
  helper = make_helper()
  assert not helper.enable_turn_desires
  params.put_bool(KEY, True)
  helper.frame = 99
  drive(helper, car_state(12.7), carrot_man(), frames=1)  # frame 100: the periodic read
  assert helper.enable_turn_desires


@pytest.mark.parametrize("default", (True, False))
def test_missing_value_takes_the_constant_default(params, monkeypatch, default):
  params.remove(KEY)
  monkeypatch.setattr(turn_yield, "BLINKER_TURN_DESIRE_DEFAULT", default)
  assert blinker_turn_desire_enabled(params) is default
  assert dh_module.blinker_turn_desire_enabled is blinker_turn_desire_enabled
  assert make_helper().enable_turn_desires is default


def test_every_copy_of_the_default_matches_the_constant():
  header = (ROOT / "common" / "params_keys.h").read_text(encoding="utf-8")
  match = re.search(r'\{"BlinkerTurnDesire", \{PERSISTENT, BOOL, "([01])"\}\}', header)
  assert match and bool(int(match.group(1))) is BLINKER_TURN_DESIRE_DEFAULT
  assert Params().get_default_value(KEY) is BLINKER_TURN_DESIRE_DEFAULT
  catalogue = json.loads((ROOT / "selfdrive" / "carrot_settings.json").read_text(encoding="utf-8"))
  entry = next(p for p in catalogue["params"] if p["name"] == KEY)
  assert bool(entry["default"]) is BLINKER_TURN_DESIRE_DEFAULT
