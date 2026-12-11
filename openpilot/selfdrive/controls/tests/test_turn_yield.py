"""Counter-steer in a blinker turn hands the wheel back (turn_yield.TurnEpisode / TurnYield and the DesireHelper cancel).

The fixture is the 2026-12-10 20:59 right turn (drive 0000000b seg 10) at 100 Hz: the turnRight desire from 02.50 to
06.50, the wheel at the 175 deg stop from 07.3, and the driver's pull to the left from 09.26 (torque 260 -> 1680).
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.desire_lib.turn_yield import TURN_YIELD_TORQUE, TurnEpisode, TurnYield

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "turn_2059_right.json").read_text())
DESIRES = {"none": log.Desire.none, "turnRight": log.Desire.turnRight, "turnLeft": log.Desire.turnLeft}


def replay_2059(rows=None):
  """(time, latActive after TurnYield) for every carState sample, lateral otherwise allowed."""
  turn_yield = TurnYield(DT_CTRL)
  out = []
  for t, desire, angle, torque, pressed, _ in rows or FIXTURE["rows"]:
    cs = SimpleNamespace(steeringAngleDeg=angle, steeringTorque=torque, steeringPressed=bool(pressed))
    out.append((t, turn_yield.update(DESIRES[desire], cs, True)))
  return out


def test_2059_pull_hands_the_wheel_back_within_a_tenth_of_a_second():
  states = replay_2059()
  released = [t for t, lat in states if not lat]
  assert released[0] == "09.36"  # counter-torque over 300 from 09.27; openpilot kept commanding ~-170 deg until 09.9
  assert all(lat for t, lat in states if t < "09.36")  # the uncontested turn-in (counter samples up to ~210) never yields
  assert all(not lat for t, lat in states if t >= "09.36")  # wheel still past 15 deg: stays off


def test_uncontested_turn_in_has_counter_torque_but_no_run():
  turn_in = [r for r in FIXTURE["rows"] if r[0] < "09.20"]
  assert max(r[3] for r in turn_in) > 100  # the driver touched the wheel against the turn during turn-in
  assert all(replay_2059(turn_in)[i][1] for i in range(len(turn_in)))


def test_short_spike_does_not_yield():
  episode = TurnEpisode(DT_CTRL)
  episode.update(-1, -90., 0.)
  for _ in range(episode.frames_needed - 1):
    assert not episode.update(-1, -90., TURN_YIELD_TORQUE + 500)
  assert not episode.update(-1, -90., 0.)
  for _ in range(episode.frames_needed - 1):
    assert not episode.update(-1, -90., TURN_YIELD_TORQUE + 500)


def test_same_direction_torque_and_no_turn_never_yield():
  episode = TurnEpisode(DT_CTRL)
  for _ in range(50):
    assert not episode.update(-1, -90., -1500.)  # pushing further into a right turn
  fresh = TurnEpisode(DT_CTRL)
  for _ in range(50):
    assert not fresh.update(0, -90., 1500.)  # no turn desire seen: ordinary steering is someone else's job


def test_episode_ends_when_the_wheel_returns_after_the_desire():
  episode = TurnEpisode(DT_CTRL)
  episode.update(-1, -10., 0.)
  episode.update(0, -120., 0.)  # desire gone, wheel still turned: the episode goes on
  assert episode.side == -1
  episode.update(0, -20., 0.)  # back under 30 deg
  assert episode.side == 0
  for _ in range(50):
    assert not episode.update(0, -20., 1500.)


def test_yield_resumes_like_lat_suspend_after_the_wheel_is_centred_and_released():
  turn_yield = TurnYield(DT_CTRL)
  cs = SimpleNamespace(steeringAngleDeg=-170., steeringTorque=0., steeringPressed=False)
  turn_yield.update(log.Desire.turnRight, cs, True)
  cs.steeringTorque, cs.steeringPressed = 900., True
  for _ in range(10):
    lat = turn_yield.update(log.Desire.none, cs, True)
  assert not lat
  cs.steeringAngleDeg, cs.steeringTorque, cs.steeringPressed = -5., 0., False
  for _ in range(int(TurnYield.HOLD_S / DT_CTRL) - 11):
    assert not turn_yield.update(log.Desire.none, cs, True)
  for _ in range(15):
    lat = turn_yield.update(log.Desire.none, cs, True)
  assert lat
  for _ in range(100):  # the old episode is over: no second yield from the same pull
    assert turn_yield.update(log.Desire.none, cs, True)
  assert not turn_yield.update(log.Desire.none, cs, False)  # never turns lateral on by itself


# DesireHelper: the same rule ends the turn desire for the rest of that blinker.

def car_state(right=True, torque=0., angle=0.):
  return SimpleNamespace(canValid=True, leftBlinker=False, rightBlinker=right, vEgo=12.7 * CV.KPH_TO_MS, aEgo=0.0,
                         trailerConnected=False, steeringTorque=torque, steeringPressed=abs(torque) > 300,
                         steeringAngleDeg=angle)


@pytest.fixture
def helper():
  h = DesireHelper()
  h._update_params_periodic = lambda: None
  h._process_sides = lambda car, model, radar: None
  h._check_desire_state = lambda model, car, maneuver: None
  h.enable_turn_desires = True
  for side in (h.left, h.right):
    side.lane_available = side.edge_available = side.lane_change_available = side.lane_change_available_geom = False
    side.dist_to_edge_far = 5.0
    side.side_object_detected = False
    side.bsd_hold_counter = 0
    side.lane_line_info_mod = 0
    side.lane_line_info_edge_detect = side.lane_change_available_released = False
    side.lane_available_trigger = side.lane_appeared = False
    side.lane_exist_count.counter = 0
  return h


def step(h, cs):
  return h.update(cs, SimpleNamespace(), True, 0.0, SimpleNamespace(atcType="none", carrotCmdIndex=0, carrotCmd="", carrotArg=""),
                  SimpleNamespace())


def test_counter_steer_cancels_the_turn_desire_until_the_blinker_ends(helper):
  assert step(helper, car_state(angle=-60.)) == log.Desire.turnRight
  frames = int(round(0.1 / DT_MDL))
  desires = [step(helper, car_state(torque=800., angle=-60.)) for _ in range(frames + 1)]
  assert desires[-1] == log.Desire.none and helper.turn_cancelled
  for _ in range(40):  # blinker still on, wheel back and released: still no turn
    assert step(helper, car_state(angle=0.)) == log.Desire.none
  step(helper, car_state(right=False))  # blinker off
  assert not helper.turn_cancelled
  assert step(helper, car_state()) == log.Desire.turnRight  # the next blinker is a new request


def test_short_counter_touch_keeps_the_turn(helper):
  step(helper, car_state(angle=-60.))
  step(helper, car_state(torque=800., angle=-60.))
  for _ in range(20):
    assert step(helper, car_state(angle=-60.)) == log.Desire.turnRight


def test_takeover_does_not_cancel_the_next_blinker(helper):
  # Review r1: cancel at -60 deg, release, blinker off for one model tick, on again with the wheel still at -60 deg.
  step(helper, car_state(angle=-60.))
  for _ in range(int(round(0.1 / DT_MDL)) + 1):
    step(helper, car_state(torque=800., angle=-60.))
  assert helper.turn_cancelled
  step(helper, car_state(angle=-60.))  # released
  step(helper, car_state(right=False, angle=-60.))  # blinker off for one tick
  assert step(helper, car_state(angle=-60.)) == log.Desire.turnRight
  assert not helper.turn_cancelled


@pytest.mark.parametrize("phase", range(round(DT_MDL / DT_CTRL)))
def test_counter_steer_yields_whatever_the_model_tick_phase(helper, phase):
  # Review r1: assisted right turn at -20 deg, +900 torque held 150 ms. DesireHelper (20 Hz) drops the desire after two
  # samples; controlsd (100 Hz) must still hand the wheel back although the wheel is already under 30 deg.
  turn_yield = TurnYield(DT_CTRL)
  ratio = round(DT_MDL / DT_CTRL)
  desire = log.Desire.none
  lat_states = []
  for i in range(100):
    torque = 900. if 50 <= i < 65 else 0.
    if (i + phase) % ratio == 0:
      desire = step(helper, car_state(torque=torque, angle=-20.))
    cs = SimpleNamespace(steeringAngleDeg=-20., steeringTorque=torque, steeringPressed=torque > 300)
    lat_states.append(turn_yield.update(desire, cs, True))
  assert all(lat_states[:50])
  assert not all(lat_states[50:65])
