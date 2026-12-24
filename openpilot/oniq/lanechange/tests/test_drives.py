"""Recorded moments of real drives: side sensors, lane lines, lamp and speed of every model frame, nothing about the place."""
import json
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.oniq.lanechange.lever import LeverDesireHelper
from openpilot.oniq.lanechange.side import VEHICLE
from openpilot.oniq.lanechange.tests.test_lever import PRE, STARTING, cs
from openpilot.oniq.lanechange.tests.test_side import corner, radar
from openpilot.selfdrive.modeld.constants import ModelConstants

X = ModelConstants.X_IDXS
DRIVES = Path(__file__).parent / "drives"
LAMP_ON = 204  # frame of the lever tap in beside_unseen.json
LAMP_OFF = 286
LAST_SEEN = 155


class Drive:
  """One recording: ms, m/s, left lamp, left blind-spot bit, corner radar, front radar, lines and their probabilities, edges
  and their stds, model leads (prob, x, y, v), and what 1.0.26 did."""

  def __init__(self, name):
    recorded = json.loads((DRIVES / name).read_text())
    self.x, self.frames = recorded["x"], recorded["frames"]

  def model(self, frame):
    def line(y):
      return NS(x=X, y=np.interp(X, self.x, y).tolist())  # the recording keeps the first 75 m, a few points

    lines, probs, edges, stds, leads = frame[6:11]
    return NS(laneLines=[line(y) for y in lines], laneLineProbs=probs, roadEdges=[line(y) for y in edges], roadEdgeStds=stds,
              leadsV3=[NS(prob=p, x=[x], y=[y], v=[v]) for p, x, y, v in leads])

  def run(self, silent=range(0), side_check=True):
    """(state, why the left is blocked) per frame. `silent`: frames in which no sensor sees anything beside or ahead of us."""
    dh, out = LeverDesireHelper(need_torque=0, lever_min_kph=20., side_data_required=side_check), []
    for i, frame in enumerate(self.frames):
      ms, v, lamp, bit, side, front = frame[:6]
      now, m, blind = 1_000_000_000 + ms * 1_000_000, self.model(frame), i in silent or not side_check
      if blind:
        side, front, bit, m.leadsV3 = (), (), 0, []
      c = cs(v=v, left=bool(lamp), lbsd=bool(bit))
      kw = {"radar": radar(*front), "corner": corner(*side)}
      dh.before_inference(c, None, now, **kw)
      dh.update(c, True, 0., m, now_ns=now, **kw)
      out.append((dh.lane_change_state, dh.gate[True].blocked(now)))
    return out


@pytest.fixture(scope="module")
def beside_unseen():
  """2026-12-24 12:06:31 to 12:06:45, 48 km/h: a white car comes level with us and stays there. No sensor saw it for the
  2.4 s up to the lever tap, and the blind-spot bit never lit. 1.0.26 started toward it one frame after the tap."""
  return Drive("beside_unseen.json")


def test_recording_is_the_moment_it_says(beside_unseen):
  frames = beside_unseen.frames
  assert [f[2] for f in frames] == [0] * LAMP_ON + [1] * (LAMP_OFF - LAMP_ON) + [0] * (len(frames) - LAMP_OFF)
  assert not any(f[3] for f in frames)
  beside = [any(x < 6 and 1 < y < 6 for x, y, _ in (*f[4], *f[5])) for f in frames]
  assert all(beside[:LAST_SEEN + 1]) and not any(beside[LAST_SEEN + 1:LAMP_ON + 1]) and beside[LAMP_ON + 1]
  assert frames[LAMP_ON + 1][11] == "laneChangeStarting"


def test_only_the_side_check_keeps_us_here(beside_unseen):
  states = [s for s, _ in beside_unseen.run(side_check=False)]
  assert STARTING in states[LAMP_ON:LAMP_ON + 3]


def test_car_level_with_us_blocks_for_the_whole_request(beside_unseen):
  asked = beside_unseen.run()[LAMP_ON:LAMP_OFF]
  assert {s for s, _ in asked} == {PRE} and {why for _, why in asked} == {VEHICLE}


@pytest.mark.parametrize("start", range(0, LAMP_OFF, 14))
def test_survives_every_sensor_missing_it_for_1_4_s(beside_unseen, start):
  # as long as the blind-spot bit was off with a car beside us at 12:09:29 of the same drive
  asked = beside_unseen.run(silent=range(start, start + 28))[LAMP_ON:LAMP_OFF]
  assert {s for s, _ in asked} == {PRE} and all(why for _, why in asked)
