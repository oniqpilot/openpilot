"""Lever-only lane change (LeverDesireHelper): starts, gates, cancels, timeout and the setting.

Inputs are plain objects with the stock field names; the model has four lane lines and two road edges as modelV2.
"""
import ast
import random
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from opendbc.car.structs import CarState

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper, LaneChangeDirection, LaneChangeState
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.oniq.lanechange.side import VANISH_HOLD
from openpilot.oniq.lanechange.lever import (
  COUNTER_PUSH_FRAMES, NO_LANE_FRAMES, PARAM, PARAM_BSM_TIMEOUT, PARAM_LEVER_ONLY, PARAM_MIN_KPH,
  PARAM_READ_FRAMES, LeverDesireHelper,
)

OFF, PRE, STARTING = LaneChangeState.off, LaneChangeState.preLaneChange, LaneChangeState.laneChangeStarting
V = 20.0  # m/s, above the stock 20 mph minimum


UNSEEN = int(VANISH_HOLD / DT_MDL) + 1  # frames until a neighbour that just stopped being seen no longer blocks


def line(y):
  return SimpleNamespace(y=[y] * len(ModelConstants.T_IDXS))


def model(left_room=3.7, right_room=3.7, edge_extra=3.0, probs=(0.9, 0.9, 0.9, 0.9)):
  """Ego lane +-1.8 m (modelV2 y is positive to the right). `*_room` is the room to the next line on that side; the road
  edge is `edge_extra` further."""
  return SimpleNamespace(
    laneLines=[line(-1.8 - left_room), line(-1.8), line(1.8), line(1.8 + right_room)],
    laneLineProbs=list(probs),
    roadEdges=[line(-1.8 - left_room - edge_extra), line(1.8 + right_room + edge_extra)],
  )


def traj(at1, at2):
  """y over the model horizon: at1 at t <= 1 s, at2 at t >= 2 s, linear between."""
  return SimpleNamespace(y=list(np.interp(ModelConstants.T_IDXS, [1.0, 2.0], [at1, at2])))


def left_side(outer, current, edge, outer_prob=0.9):
  """A model with the given left trajectories (each a traj) and an ordinary right side."""
  m = model()
  m.laneLines[0], m.laneLines[1], m.roadEdges[0] = outer, current, edge
  m.laneLineProbs[0] = outer_prob
  return m


NO_LEFT_LANE = {'left_room': 0.3, 'edge_extra': 0.0}  # line and road edge right next to the ego lane


def cs(left=False, right=False, v=V, pressed=False, torque=0.0, lbsd=False, rbsd=False):
  return SimpleNamespace(vEgo=v, leftBlinker=left, rightBlinker=right, steeringPressed=pressed, steeringTorque=torque,
                         leftBlindspot=lbsd, rightBlindspot=rbsd)


class Drive:
  def __init__(self, need_torque=0, lever_min_kph=40):
    self.dh = LeverDesireHelper(need_torque=need_torque, lever_min_kph=lever_min_kph)

  def step(self, n=1, carstate=None, lat=True, prob=0.0, m=None):
    m = model() if m is None else m
    for _ in range(n):
      self.dh.update(carstate if carstate is not None else cs(), lat, prob, m)
    return self.dh.lane_change_state

  def warm(self, m=None):
    """Engaged, no lamp, long enough for the lane-room counters (0.2 s sustain + 0.2 s count)."""
    return self.step(int(1.0 / DT_MDL), m=m)


class TestLeverStart(OpenpilotTestCase):
  def test_lever_alone_starts(self):
    d = Drive()
    d.warm()
    assert d.step(carstate=cs(left=True)) == PRE  # the edge frame, as stock
    assert d.step(carstate=cs(left=True)) == STARTING
    assert d.dh.lane_change_direction == LaneChangeDirection.left
    assert d.dh.desire == log.Desire.laneChangeLeft

  def test_right(self):
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(right=True))
    assert d.dh.lane_change_state == STARTING and d.dh.desire == log.Desire.laneChangeRight

  def test_torque_setting_waits_for_torque(self):
    d = Drive(need_torque=1)
    d.warm()
    assert d.step(40, carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING

  def test_torque_still_starts_in_lever_mode_without_lane_room(self):
    d = Drive()
    d.warm(m=model(**NO_LEFT_LANE))
    assert d.step(40, carstate=cs(left=True), m=model(**NO_LEFT_LANE)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0), m=model(**NO_LEFT_LANE)) == STARTING

  def test_no_lane_room_blocks(self):
    d = Drive()
    d.warm(m=model(**NO_LEFT_LANE))
    assert d.step(40, carstate=cs(left=True), m=model(**NO_LEFT_LANE)) == PRE

  def test_road_edge_room_is_enough(self):
    # no lane line on the left (prob not used), but the road edge is far: 12.16 edge_available
    m = model(left_room=5.0, edge_extra=0.0)
    d = Drive()
    d.warm(m=m)
    assert d.step(2, carstate=cs(left=True), m=m) == STARTING

  def test_lane_room_must_last(self):
    d = Drive()
    d.warm(m=model(**NO_LEFT_LANE))
    d.step(carstate=cs(left=True), m=model(**NO_LEFT_LANE))
    # the lane opens: 1 s running mean, 0.2 s sustain and 0.2 s count before it is free
    assert d.step(3, carstate=cs(left=True), prob=0.5) == PRE
    assert d.step(int(2.0 / DT_MDL), carstate=cs(left=True), prob=0.5) == STARTING

  def test_no_model_never_starts_without_torque(self):
    d = LeverDesireHelper(need_torque=0, lever_min_kph=40)
    for _ in range(40):
      d.update(cs(), True, 0.0)
    for _ in range(40):
      d.update(cs(left=True), True, 0.0)
    assert d.lane_change_state == PRE

  def test_below_speed(self):
    d = Drive()
    d.warm()
    assert d.step(10, carstate=cs(left=True, v=8.0)) == OFF

  def test_lateral_off(self):
    d = Drive()
    d.warm()
    assert d.step(10, carstate=cs(left=True), lat=False) == OFF


class TestRoomGeometry(OpenpilotTestCase):
  """Review r1 repros: the room must be toward the requested side, at matching times, and from this frame."""

  def flick_left(self, m, warm_m=None):
    """STARTING if a held left lamp starts a change within 2 s, else the state (PRE when it waits)."""
    d = Drive()
    d.warm(m=m if warm_m is None else warm_m)
    state = d.step(carstate=cs(left=True), m=m)
    for _ in range(40):
      state = d.step(carstate=cs(left=True), m=m, prob=0.5)  # the model follows a started change
      if state == STARTING:
        return state
    return state

  def test_edge_on_the_other_side_is_no_room(self):
    # left current line -1.8, left outer -2.1, "left" road edge predicted at +1.0 (right of the current line)
    m = left_side(traj(-2.1, -2.1), traj(-1.8, -1.8), traj(1.0, 1.0))
    assert self.flick_left(m) == PRE
    m = left_side(traj(-2.1, -2.1), traj(-1.8, -1.8), traj(1.0, 1.0), outer_prob=0.1)  # edge alone decides
    assert self.flick_left(m) == PRE

  def test_line_and_edge_compared_at_the_same_time(self):
    # 1 s: current -1.8, edge -5.3 (3.5 m); 2 s: current -5.8, edge -6.1 (0.3 m). Outer line 0.3 m off the current one.
    for prob in (0.9, 0.1):  # 0.1: no confident outer line, so only the 2 s edge comparison can block it
      m = left_side(traj(-2.1, -6.1), traj(-1.8, -5.8), traj(-5.3, -6.1), outer_prob=prob)
      assert self.flick_left(m) == PRE, prob

  def test_closed_lane_is_not_free_from_history(self):
    # warm with 3.7 m to the outer line and 6.7 m to the edge, then both 0.3 m from the current line
    closed = model(left_room=0.3, edge_extra=0.0)
    d = Drive()
    d.warm(m=model(left_room=3.7, edge_extra=3.0))
    assert d.step(carstate=cs(left=True), m=closed) == PRE
    assert d.step(carstate=cs(left=True), m=closed) == PRE
    assert d.step(40, carstate=cs(left=True), m=closed, prob=0.5) == PRE  # prob 0.5: a start would stay STARTING

  def test_one_frame_without_room_restarts_the_wait(self):
    d = Drive()
    d.warm()
    d.step(carstate=cs(left=True), m=model(**NO_LEFT_LANE))
    assert d.step(6, carstate=cs(left=True), prob=0.5) == PRE   # room for 6 frames < 0.4 s
    d.step(carstate=cs(left=True), m=model(**NO_LEFT_LANE), prob=0.5)
    assert d.step(7, carstate=cs(left=True), prob=0.5) == PRE
    assert d.step(2, carstate=cs(left=True), prob=0.5) == STARTING

  def test_confident_outer_line_bounds_room(self):
    # a confident line 0.3 m beyond the current one (e.g. a double line) blocks even with the road edge far away
    m = left_side(traj(-2.1, -2.1), traj(-1.8, -1.8), traj(-9.0, -9.0))
    assert self.flick_left(m) == PRE
    m = left_side(traj(-2.1, -2.1), traj(-1.8, -1.8), traj(-9.0, -9.0), outer_prob=0.2)  # a weak line: edge decides
    assert self.flick_left(m) == STARTING

  def test_lane_read_narrow_between_two_sure_lines_is_a_lane(self):
    # 2026-12-24 23:40:37: an empty lane, both lines sure, read 2.2 to 2.5 m wide, refused for 3.45 s
    for width in (2.25, 2.45):
      m = left_side(traj(-1.8 - width, -1.8 - width), traj(-1.8, -1.8), traj(-6.0, -6.0))
      d = Drive()
      d.warm(m=m)
      assert d.step(2, carstate=cs(left=True), m=m) == STARTING, width

  def test_narrower_than_a_lane_between_two_sure_lines_blocks(self):
    for width_1s, width_2s in ((2.15, 2.15), (3.0, 2.0), (2.0, 3.0)):
      m = left_side(traj(-1.8 - width_1s, -1.8 - width_2s), traj(-1.8, -1.8), traj(-9.0, -9.0))
      assert self.flick_left(m) == PRE, (width_1s, width_2s)

  def test_road_edge_still_needs_the_full_room(self):
    for prob in (0.9, 0.1):  # a sure line 2.3 m off does not stand for an edge 2.4 m off
      m = left_side(traj(-4.1, -4.1), traj(-1.8, -1.8), traj(-4.2, -4.2), outer_prob=prob)
      assert self.flick_left(m) == PRE, prob

  def test_malformed_model_never_raises(self):
    def broken(kind):
      m = model()
      if kind == "empty_edge":
        m.roadEdges[1] = SimpleNamespace(y=[])
      elif kind == "short_line":
        m.laneLines[2] = SimpleNamespace(y=[1.8] * 5)
      elif kind == "nan":
        m.laneLines[0] = line(float("nan"))
      elif kind == "no_probs":
        m.laneLineProbs = []
      elif kind == "three_lines":
        m.laneLines = m.laneLines[:3]
      return m
    for kind in ("empty_edge", "short_line", "nan", "no_probs", "three_lines"):
      for need_torque in (1, 0):
        d = Drive(need_torque=need_torque)
        d.warm()
        d.step(carstate=cs(left=True), m=broken(kind))
        assert d.step(20, carstate=cs(left=True), m=broken(kind), prob=0.5) == PRE, (kind, need_torque)
        assert not d.dh.left.available_geom


class TestModeldWiring(OpenpilotTestCase):
  """modeld must build the lever helper and hand it the modelV2 it is filling this frame (review r1 B4)."""

  def test_modeld_passes_this_frames_modelv2(self):
    import openpilot.selfdrive.modeld.modeld as modeld
    tree = ast.parse(Path(modeld.__file__).read_text())
    main = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main")
    assigns = [n for n in ast.walk(main) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "DH" for t in n.targets)]
    assert len(assigns) == 1 and ast.unparse(assigns[0].value).startswith("LeverDesireHelper(")
    calls = [n for n in ast.walk(main) if isinstance(n, ast.Call) and ast.unparse(n.func) == "DH.update"]
    assert len(calls) == 1
    args = [ast.unparse(a) for a in calls[0].args]
    assert args == ["sm['carState']", "sm['carControl'].latActive", "lane_change_prob", "modelv2_send.modelV2"], args
    # the call sits after fill_model_msg(modelv2_send, ...) in the same block, and before laneChangeState is published
    block = next(n for n in ast.walk(main) if isinstance(n, ast.If) and any(s is calls[0] or calls[0] in ast.walk(s) for s in n.body))
    lines = [ast.unparse(s) for s in block.body]
    fill = next(i for i, x in enumerate(lines) if x.startswith("fill_model_msg(modelv2_send"))
    call = next(i for i, x in enumerate(lines) if x.startswith("DH.update("))
    publish = next(i for i, x in enumerate(lines) if x.startswith("modelv2_send.modelV2.meta.laneChangeState = DH.model_lane_change_state"))
    assert fill < call < publish
    # the screen learns from this frame's answer whether a push would count
    ignored = lines.index("gate_send.oniqLaneGate.pushIgnored = DH.push_ignored")
    assert call < ignored < lines.index("pm.send('oniqLaneGate', gate_send)")


class TestLeverMinSpeed(OpenpilotTestCase):
  def test_below_min_needs_torque(self):
    d = Drive()
    v = 38 / 3.6  # above stock's 20 mph, below the 40 km/h lever minimum
    d.step(int(1.0 / DT_MDL), carstate=cs(v=v))
    assert d.step(40, carstate=cs(left=True, v=v)) == PRE
    assert d.step(carstate=cs(left=True, v=v, pressed=True, torque=1.0)) == STARTING  # stock torque start unchanged

  def test_at_min_starts(self):
    d = Drive()
    v = 40.5 / 3.6
    d.step(int(1.0 / DT_MDL), carstate=cs(v=v))
    assert d.step(2, carstate=cs(left=True, v=v)) == STARTING

  def test_speeding_up_with_lamp_held_starts(self):
    d = Drive()
    d.step(int(1.0 / DT_MDL), carstate=cs(v=35 / 3.6))
    assert d.step(20, carstate=cs(left=True, v=35 / 3.6)) == PRE
    assert d.step(carstate=cs(left=True, v=45 / 3.6)) == STARTING

  def test_min_is_a_setting(self):
    d = Drive(lever_min_kph=30)
    v = 35 / 3.6
    d.step(int(1.0 / DT_MDL), carstate=cs(v=v))
    assert d.step(2, carstate=cs(left=True, v=v)) == STARTING

  def test_19_kph_refused_even_with_lower_setting_or_torque(self):
    for minimum in (20, 10):
      d = Drive(lever_min_kph=minimum)
      d.warm()
      assert d.step(10, carstate=cs(left=True, v=19 / 3.6, pressed=True, torque=1.0)) == OFF

  def test_torque_only_keeps_stock_minimum(self):
    d = Drive(need_torque=1, lever_min_kph=20)
    d.warm()
    assert d.step(10, carstate=cs(left=True, v=25 / 3.6, pressed=True, torque=1.0)) == OFF

  def test_below_stock_minimum_torque_cannot_bypass_room(self):
    d = Drive(lever_min_kph=20)
    narrow = model(**NO_LEFT_LANE)
    d.warm(m=narrow)
    assert d.step(10, carstate=cs(left=True, v=25 / 3.6, pressed=True, torque=1.0), m=narrow) == PRE
    assert d.dh.desire == log.Desire.none


class TestBlindspot(OpenpilotTestCase):
  def test_wait_at_25_kph(self):
    d = Drive(lever_min_kph=20)
    d.warm()
    assert d.step(25, carstate=cs(left=True, lbsd=True, v=25 / 3.6)) == PRE
    assert d.step(UNSEEN + 10, carstate=cs(left=True, v=25 / 3.6, pressed=True, torque=1.0)) == PRE
    assert d.dh.desire == log.Desire.none

  def test_held_request_waits_out_the_unseen_neighbour(self):
    d = Drive()
    d.warm()
    occupied = cs(left=True, lbsd=True)
    clear = cs(left=True, pressed=True, torque=1.0)
    assert d.step(20, carstate=occupied) == PRE
    assert d.dh.desire == log.Desire.none and d.dh.lever_armed
    assert d.step(UNSEEN // 2, carstate=clear) == PRE  # torque cannot bypass the hold
    assert d.step(carstate=occupied) == PRE
    clear = cs(left=True)
    assert d.step(UNSEEN + 10, carstate=clear) == PRE  # and time alone does not start it
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING

  def test_timeout_requires_a_fresh_lamp_edge(self):
    d = Drive()
    d.warm()
    occupied = cs(left=True, lbsd=True)
    assert d.step(200, carstate=occupied) == PRE
    assert d.step(carstate=occupied) == OFF
    assert d.step(UNSEEN, carstate=cs(left=True, pressed=True, torque=1.0)) == OFF
    assert d.step() == OFF
    assert d.step(2, carstate=cs(left=True)) == STARTING

  def test_wait_cancels_below_lever_minimum(self):
    d = Drive()
    d.warm()
    assert d.step(10, carstate=cs(left=True, lbsd=True)) == PRE
    assert d.step(carstate=cs(left=True, lbsd=True, v=39 / 3.6)) == OFF
    assert d.step(80, carstate=cs(left=True)) == OFF

  def test_occupied_below_lever_minimum_keeps_stock_torque_fallback(self):
    d = Drive()
    d.warm()
    v = 35 / 3.6
    assert d.step(10, carstate=cs(left=True, lbsd=True, v=v)) == PRE
    assert d.step(UNSEEN, carstate=cs(left=True, v=v)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0, v=v)) == STARTING

  def test_wait_needs_current_room_even_with_torque(self):
    d = Drive()
    d.warm()
    assert d.step(10, carstate=cs(left=True, lbsd=True)) == PRE
    assert d.step(UNSEEN + 10, carstate=cs(left=True, pressed=True, torque=1.0), m=model(**NO_LEFT_LANE)) == PRE
    assert d.step(8, carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING

  def test_first_desire_after_wait_requires_live_request(self):
    cases = ((40, cs()), (40, cs(left=True, v=39 / 3.6)), (40, cs(left=True, lbsd=True)),
             (30, cs(left=True, v=29 / 3.6)))
    for minimum, cancelled in cases:
      d = Drive(lever_min_kph=minimum)
      d.warm()
      assert d.step(carstate=cs(left=True, lbsd=True)) == PRE
      assert d.step(UNSEEN, carstate=cs(left=True)) == PRE
      assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING
      d.dh.before_inference(cs(left=True), None, 6_950_000_000)  # an inference frame is skipped
      d.dh.before_inference(cancelled, None, 7_000_000_000)
      assert d.dh.lane_change_state == OFF and d.dh.desire == log.Desire.none

  def test_wait_deadline_expires_before_first_inference(self):
    d = Drive()
    d.warm()
    assert d.step(199 - UNSEEN, carstate=cs(left=True, lbsd=True)) == PRE
    assert d.step(UNSEEN, carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING
    d.dh.before_inference(cs(left=True), None, 11_000_000_000)
    assert d.dh.lane_change_state == OFF and d.dh.desire == log.Desire.none

  def test_blinker_handover_starts_after_the_first_inference(self):
    d = Drive()
    d.warm()
    assert d.step(carstate=cs(left=True, lbsd=True)) == PRE
    assert d.step(UNSEEN, carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING
    assert d.dh.model_lane_change_state == PRE  # blinkerd still leaves the lamp with the driver
    d.dh.before_inference(cs(left=True), None, 6_950_000_000)
    assert d.dh.model_lane_change_state == PRE  # skipped inference still cannot grant ownership
    d.dh.before_inference(cs(left=True), None, 7_000_000_000)
    assert d.dh.desire == log.Desire.laneChangeLeft
    assert d.step(carstate=cs(left=True), prob=1.0) == STARTING  # model output after consuming the first desire
    assert d.dh.model_lane_change_state == STARTING
    d.dh.before_inference(cs(), None, 7_050_000_000)  # card masks the lamp after handover
    assert d.dh.desire == log.Desire.laneChangeLeft

  def test_carstate_invalid_cancels_wait(self):
    d = Drive()
    d.warm()
    occupied = cs(left=True, lbsd=True)
    assert d.step(carstate=occupied) == PRE
    d.dh.update(occupied, True, 0.0, model(), carstate_valid=False)
    assert d.dh.lane_change_state == OFF and d.dh.desire == log.Desire.none

  def test_other_side_blindspot_does_not_block(self):
    d = Drive()
    d.warm()
    assert d.step(2, carstate=cs(left=True, rbsd=True)) == STARTING

  def test_blindspot_blocks_torque_too(self):  # stock rule kept
    d = Drive()
    d.warm()
    assert d.step(10, carstate=cs(left=True, lbsd=True, pressed=True, torque=1.0)) == PRE


class TestCancel(OpenpilotTestCase):
  def test_lever_back_in_pre(self):
    d = Drive()
    d.warm()
    d.step(carstate=cs(left=True, lbsd=True))
    assert d.step(carstate=cs()) == OFF

  def test_opposite_torque_in_pre_cancels_until_lamp_off(self):
    d = Drive()
    d.warm()
    d.step(carstate=cs(left=True))
    assert d.step(COUNTER_PUSH_FRAMES, carstate=cs(left=True, pressed=True, torque=-300.)) == OFF
    assert d.step(40, carstate=cs(left=True)) == OFF  # lamp still on: ignored
    d.step(carstate=cs())
    assert d.step(2, carstate=cs(left=True)) == STARTING  # a new flick works

  def test_opposite_torque_in_starting_cancels(self):
    d = Drive()
    d.warm()
    assert d.step(2, carstate=cs(right=True)) == STARTING
    d.step(5, carstate=cs(right=True), prob=0.5)
    assert d.step(COUNTER_PUSH_FRAMES - 1, carstate=cs(right=True, pressed=True, torque=300.), prob=0.5) == STARTING
    assert d.step(carstate=cs(right=True, pressed=True, torque=300.), prob=0.5) == OFF
    assert d.dh.desire == log.Desire.none
    assert d.step(40, carstate=cs(right=True), prob=0.5) == OFF

  def test_opposite_press_held_since_before_engage_blocks_and_cancels(self):
    # stock ignores a press that began before engaging; the cancel must not
    d = Drive()
    d.step(30, carstate=cs(pressed=True, torque=-300.), lat=False)
    d.step(int(1.0 / DT_MDL), carstate=cs(pressed=True, torque=-300.))
    assert d.step(10, carstate=cs(left=True, pressed=True, torque=-300.)) == OFF
    assert d.dh.desire == log.Desire.none

  def test_setting_change_clears_arm(self):
    d = Drive()
    d.warm()
    d.step(5, carstate=cs(left=True, lbsd=True))  # lever start allowed, held by the blind spot
    assert d.dh.lever_armed
    d.dh.need_torque = 1
    d.step(carstate=cs(left=True))
    d.dh.need_torque = 0
    assert d.step(int(3.0 / DT_MDL), carstate=cs(left=True)) == PRE  # a request made under the torque setting stays one

  def test_same_side_torque_does_not_cancel(self):
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(left=True))
    assert d.step(5, carstate=cs(left=True, pressed=True, torque=1.0), prob=0.5) == STARTING

  def test_lever_back_in_starting_follows_stock(self):
    # stock v1.0: the change runs on until the model's lane-change probability falls, then off
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(left=True))
    assert d.step(20, carstate=cs(), prob=0.5) == STARTING
    assert d.step(carstate=cs(), prob=0.0) == OFF

  def test_timeout(self):
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(left=True))
    assert d.step(int(10.0 / DT_MDL), carstate=cs(left=True), prob=0.5) == STARTING
    assert d.step(2, carstate=cs(left=True), prob=0.5) == OFF
    assert d.step(40, carstate=cs(left=True), prob=0.5) == OFF  # no restart while the lamp stays on


class TestRearm(OpenpilotTestCase):
  def test_held_lever_needs_torque_for_next_lane(self):
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(left=True))
    d.step(20, carstate=cs(left=True), prob=0.5)
    assert d.step(carstate=cs(left=True), prob=0.0) == PRE  # change done, lever still held
    assert d.step(40, carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING

  def test_reflick_after_change_starts(self):
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(left=True))
    d.step(20, carstate=cs(), prob=0.5)
    assert d.step(carstate=cs(), prob=0.0) == OFF
    assert d.step(2, carstate=cs(left=True)) == STARTING

  def test_engage_with_lamp_on_needs_torque(self):
    d = Drive()
    d.step(30, carstate=cs(left=True), lat=False)
    assert d.step(carstate=cs(left=True)) == PRE  # stock: engaging with the lamp on enters preLaneChange
    assert d.step(40, carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING


class TestOneTouch(OpenpilotTestCase):
  """user 2026-12-19: a one-touch lamp (~4 s) that runs out keeps a started change going; one that runs out before the
  start (blocked) changes nothing"""

  def test_lamp_ending_after_the_start_keeps_the_change(self):
    d = Drive()
    d.warm()
    d.step(carstate=cs(left=True))
    assert d.step(carstate=cs(left=True), prob=0.3) == STARTING
    assert d.step(60, carstate=cs(left=True), prob=0.9) == STARTING
    # the one-touch ends (or our own lamp, masked, reads off) mid-change: the change goes on while the model holds it
    assert d.step(40, carstate=cs(), prob=0.9) == STARTING
    assert d.dh.desire == log.Desire.laneChangeLeft
    assert d.step(carstate=cs(), prob=0.01) == OFF  # done: off, not waiting for a next lane

  def test_lamp_ending_before_the_start_changes_nothing(self):
    d = Drive()
    d.warm()
    assert d.step(20, carstate=cs(left=True, lbsd=True)) == PRE  # held by the blind spot
    assert d.step(carstate=cs(lbsd=True)) == OFF  # the one-touch ran out first
    assert d.step(UNSEEN + 20, carstate=cs()) == OFF  # the side clears later: still nothing
    assert d.dh.desire == log.Desire.none


class TestSetting(OpenpilotTestCase):
  def test_off_never_changes_lanes(self):
    d = Drive(need_torque=-1)
    d.warm()
    assert d.step(40, carstate=cs(left=True, pressed=True, torque=1.0)) == OFF
    assert d.dh.desire == log.Desire.none

  @staticmethod
  def manager_defaults(lever_only=True):
    """the manager stores every key's default on the first boot (manager_init); then the driver chose the lever"""
    params = Params()
    for key in (PARAM, PARAM_LEVER_ONLY, PARAM_MIN_KPH, PARAM_BSM_TIMEOUT):
      params.put(key, params.get_default_value(key), block=True)
    params.put_bool(PARAM_LEVER_ONLY, lever_only, block=True)

  def test_defaults_start_at_20_kph(self):
    # user decision 2026-12-19: the lever starts the change without torque; 2026-12-25: for others only when they choose it
    assert Params().get(PARAM, return_default=True) == 1
    assert Params().get(PARAM_LEVER_ONLY, return_default=True) is False
    assert Params().get(PARAM_MIN_KPH, return_default=True) == 20
    self.manager_defaults()
    d = LeverDesireHelper()
    assert d.need_torque == 0 and d.lever_min_kph == 20
    m = model()
    for _ in range(20):
      d.update(cs(), True, 0.0, m)
    carstate = CarState(vEgo=20 / 3.6, leftBlinker=True)
    d.update(carstate, True, 0.0, m)
    assert d.lane_change_state == PRE
    d.update(carstate, True, 0.0, m)
    assert d.desire == log.Desire.laneChangeLeft

  def test_wait_timeout_param(self):
    self.manager_defaults()
    params = Params()
    assert params.get(PARAM_BSM_TIMEOUT, return_default=True) == 10
    params.put(PARAM_BSM_TIMEOUT, 3, block=True)
    d = LeverDesireHelper(params=params)
    assert d.bsm_wait_sec == 3 and d.need_torque == 0
    params.put(PARAM_BSM_TIMEOUT, 31, block=True)
    assert LeverDesireHelper(params=params).need_torque == 1

  def test_lever_only_starts_without_torque(self):
    self.manager_defaults()
    d = LeverDesireHelper()
    m = model()
    for _ in range(int(1.0 / DT_MDL)):
      d.update(cs(), True, 0.0, m)
    d.update(cs(left=True), True, 0.0, m)
    assert d.lane_change_state == PRE
    d.update(cs(left=True), True, 0.0, m)
    assert d.lane_change_state == STARTING  # the second frame: 0.1 s after the lamp, no torque

  def test_lever_only_off_needs_torque(self):
    self.manager_defaults()
    Params().put_bool(PARAM_LEVER_ONLY, False, block=True)
    d = LeverDesireHelper()
    assert d.need_torque == 1
    m = model()
    for _ in range(int(1.0 / DT_MDL)):
      d.update(cs(), True, 0.0, m)
    for _ in range(40):
      d.update(cs(left=True), True, 0.0, m)
    assert d.lane_change_state == PRE
    d.update(cs(left=True, pressed=True, torque=1.0), True, 0.0, m)
    assert d.lane_change_state == STARTING

  def test_stored_torque_value_does_not_block_lever_only(self):
    # the 12-17 build's manager stored LaneChangeNeedTorque=1 on the car: the new key still turns the lever start on
    self.manager_defaults()
    Params().put(PARAM, 1, block=True)
    assert LeverDesireHelper().need_torque == 0

  def test_negative_need_torque_still_turns_lane_changes_off(self):
    self.manager_defaults()
    Params().put(PARAM, -1, block=True)
    d = LeverDesireHelper()
    assert d.need_torque == -1
    m = model()
    for _ in range(int(1.0 / DT_MDL)):
      d.update(cs(), True, 0.0, m)
    for _ in range(10):
      d.update(cs(left=True, pressed=True, torque=1.0), True, 0.0, m)
    assert d.lane_change_state == OFF

  def test_read_failure_requires_torque_then_recovers_on_new_edge(self):
    self.manager_defaults()
    params = Params()
    get = params.get
    m = model()
    for key in (PARAM_LEVER_ONLY, PARAM, PARAM_MIN_KPH, PARAM_BSM_TIMEOUT):
      def fail(k, *args, failed=key, **kwargs):
        if k == failed:
          raise OSError("injected read error")
        return get(k, *args, **kwargs)

      with patch.object(params, "get", fail), patch("openpilot.common.swaglog.cloudlog.warning") as warning:
        d = LeverDesireHelper(params=params)
        for _ in range(20):
          d.update(cs(), True, 0.9, m)
        for _ in range(5):
          d.update(cs(left=True), True, 0.9, m)
        assert d.lane_change_state == PRE and d.need_torque == 1, key
        assert key in str(warning.call_args)
        d.update(cs(left=True, pressed=True, torque=1), True, 0.9, m)
        assert d.lane_change_state == STARTING
        d.update(cs(), False, 0.0, m)
        d.update(cs(), True, 0.0, m)
        d.update(cs(left=True), True, 0.0, m)
      for _ in range(PARAM_READ_FRAMES):
        d.update(cs(left=True), True, 0.9, m)
      assert d.need_torque == 0 and d.lane_change_state == PRE
      d.update(cs(), True, 0.0, m)
      for _ in range(2):
        d.update(cs(left=True), True, 0.9, m)
      assert d.lane_change_state == STARTING

  def test_invalid_or_missing_settings(self):
    params = Params()
    for key, raw in ((PARAM, b"bad"), (PARAM, b"2"), (PARAM_LEVER_ONLY, b"true"),
                     (PARAM_MIN_KPH, b"NaN"), (PARAM_MIN_KPH, b"0"), (PARAM_MIN_KPH, b"-1"), (PARAM_BSM_TIMEOUT, b"bad")):
      self.manager_defaults()
      if key == PARAM_LEVER_ONLY:
        params.put(PARAM, 0, block=True)
      Path(params.get_param_path(key)).write_bytes(raw)
      with patch("openpilot.common.swaglog.cloudlog.warning") as warning:
        assert LeverDesireHelper(params=params).need_torque == 1, key
        assert key in str(warning.call_args)
    for key in (PARAM, PARAM_LEVER_ONLY, PARAM_MIN_KPH, PARAM_BSM_TIMEOUT):
      self.manager_defaults()
      params.remove(key)
      assert LeverDesireHelper(params=params).need_torque == 1, key

  def test_disabled_survives_unavailable_other_settings(self):
    params = Params()
    params.put(PARAM, -1, block=True)
    params.remove(PARAM_LEVER_ONLY)
    params.remove(PARAM_MIN_KPH)
    d = LeverDesireHelper(params=params)
    assert d.need_torque == -1
    params.remove(PARAM)
    d.update(cs(), True, 0.0, model())
    assert d.need_torque == -1

  def test_refresh_error_drops_armed_start_and_recovers(self):
    self.manager_defaults()
    params = Params()
    d = LeverDesireHelper(params=params)
    m = model()
    for _ in range(PARAM_READ_FRAMES - 1):
      d.update(cs(), True, 0.9, m)
    d.update(cs(left=True), True, 0.9, m)
    assert d.lever_armed
    with patch.object(params, "get", side_effect=ValueError("invalid")):
      d.update(cs(left=True), True, 0.9, m)
    assert not d.lever_armed and d.need_torque == 1 and d.desire == log.Desire.none
    for _ in range(PARAM_READ_FRAMES):
      d.update(cs(left=True), True, 0.9, m)
    assert d.need_torque == 0 and d.desire == log.Desire.none

  def test_refresh_error_cancels_active_lever_request(self):
    self.manager_defaults()
    params = Params()
    d = LeverDesireHelper(params=params)
    m = model()
    for _ in range(PARAM_READ_FRAMES - 2):
      d.update(cs(), True, 0.9, m)
    for _ in range(2):
      d.update(cs(left=True), True, 0.9, m)
    assert d.lane_change_state == STARTING
    params.remove(PARAM_MIN_KPH)
    d.update(cs(left=True), True, 0.9, m)
    assert d.need_torque == 1 and d.lane_change_state == OFF and d.desire == log.Desire.none
    self.manager_defaults()
    for _ in range(PARAM_READ_FRAMES):
      d.update(cs(left=True), True, 0.9, m)
    assert d.need_torque == 0 and d.lane_change_state == OFF

  def test_param_is_read(self):
    self.manager_defaults()
    params = Params()
    params.put_bool(PARAM_LEVER_ONLY, False, block=True)
    params.put(PARAM, 1, block=True)
    d = LeverDesireHelper()
    assert d.need_torque == 1
    m = model()
    d.update(cs(), True, 0.0, m)  # frame 0 reads too; change the settings only after it
    params.put(PARAM, 0, block=True)
    params.put(PARAM_MIN_KPH, 60, block=True)
    for _ in range(PARAM_READ_FRAMES - 1):
      d.update(cs(), True, 0.0, m)
    assert d.need_torque == 1 and d.lever_min_kph == 20  # not yet: the next read is at frame PARAM_READ_FRAMES
    d.update(cs(), True, 0.0, m)
    assert d.need_torque == 0 and d.lever_min_kph == 60
    params.put(PARAM, 1, block=True)
    for _ in range(PARAM_READ_FRAMES):
      d.update(cs(), True, 0.0, m)
    assert d.need_torque == 1  # and the one after

  def test_torque_setting_is_stock_while_the_next_lane_is_clear(self):
    """A neighbour blocks longer than stock does (test_side.py); without one nothing changes."""
    rng = random.Random(7)
    stock, ours = DesireHelper(), LeverDesireHelper(need_torque=1, lever_min_kph=40)
    lamp, lat = 0, True
    for _ in range(20000):
      if rng.random() < 0.03:
        lamp = rng.choice((0, 1, 2, 3))
      if rng.random() < 0.01:
        lat = not lat
      c = cs(left=lamp in (1, 3), right=lamp in (2, 3), v=rng.choice((5.0, 20.0, 30.0)),
             pressed=rng.random() < 0.2, torque=rng.uniform(-2, 2))
      prob = rng.choice((0.0, 0.01, 0.5, 1.0))
      m = model(left_room=rng.choice((0.3, 3.7)), right_room=rng.choice((0.3, 3.7)))
      stock.update(c, lat, prob)
      ours.update(c, lat, prob, m)
      assert (ours.lane_change_state, ours.lane_change_direction, ours.desire, ours.lane_change_timer) == \
             (stock.lane_change_state, stock.lane_change_direction, stock.desire, stock.lane_change_timer)

  def test_lever_mode_only_adds_starts_and_cancels(self):
    """Lever mode never starts against a blind spot and never starts without a lamp."""
    rng = random.Random(11)
    d = LeverDesireHelper(need_torque=0, lever_min_kph=40)
    lamp = 0
    for _ in range(20000):
      if rng.random() < 0.03:
        lamp = rng.choice((0, 1, 2))
      c = cs(left=lamp == 1, right=lamp == 2, v=rng.choice((5.0, 20.0)), pressed=rng.random() < 0.05,
             torque=rng.uniform(-2, 2), lbsd=rng.random() < 0.05, rbsd=rng.random() < 0.05)
      prev = d.lane_change_state
      d.update(c, True, rng.choice((0.0, 0.5)), model(left_room=rng.choice((0.3, 3.7, 3.7)), right_room=3.7))
      if prev == PRE and d.lane_change_state == STARTING:
        assert lamp in (1, 2)
        left = d.lane_change_direction == LaneChangeDirection.left
        assert not (c.leftBlindspot if left else c.rightBlindspot)


class TestCapnpInputs(OpenpilotTestCase):
  def test_modelv2_builder_as_modeld_passes_it(self):
    """modeld hands over the modelV2 builder it is filling; geometry must read it like the plain objects above."""
    import openpilot.cereal.messaging as messaging
    msg = messaging.new_message('modelV2')
    m = msg.modelV2
    n = len(ModelConstants.T_IDXS)
    m.init('laneLines', 4)
    for i, y in enumerate((-5.5, -1.8, 1.8, 5.5)):
      m.laneLines[i].t = ModelConstants.T_IDXS
      m.laneLines[i].y = [y] * n
    m.init('roadEdges', 2)
    for i, y in enumerate((-8.5, 8.5)):
      m.roadEdges[i].t = ModelConstants.T_IDXS
      m.roadEdges[i].y = [y] * n
    m.laneLineProbs = [0.9] * 4
    c = messaging.new_message('carState').carState
    c.vEgo = V
    d = LeverDesireHelper(need_torque=0, lever_min_kph=40)
    for _ in range(int(1.0 / DT_MDL)):
      d.update(c, True, 0.0, m)
    c.leftBlinker = True
    d.update(c, True, 0.0, m)
    d.update(c, True, 0.0, m)
    assert d.lane_change_state == STARTING


class TestNavigationTurnIntent(OpenpilotTestCase):
  def test_turn_cancels_before_inference_and_requires_new_lamp_edge(self):
    d = Drive()
    d.warm()
    d.step(2, carstate=cs(left=True))
    assert d.dh.desire == log.Desire.laneChangeLeft
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=150.0))
    d.dh.before_inference(cs(left=True), None, 1_000_000_000, navi=navi)
    assert d.dh.desire == log.Desire.none
    assert d.step(2, carstate=cs(left=True)) == OFF
    d.step(carstate=cs())
    assert d.step(2, carstate=cs(left=True)) == STARTING

  def test_turn_gate_requires_fresh_matching_guided_cue(self):
    from openpilot.oniq.lanechange.lever import navigation_turn_intent
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=150.0))
    assert navigation_turn_intent(cs(left=True), navi, 2_000_000_000)
    assert not navigation_turn_intent(cs(right=True), navi, 2_000_000_000)
    assert not navigation_turn_intent(cs(left=True), navi, 2_000_000_001)
    navi.nextTurn.distance = float("nan")
    assert not navigation_turn_intent(cs(left=True), navi, 1_000_000_000)

  def test_deliberate_torque_keeps_stock_turn_confirmation(self):
    d = Drive()
    d.warm()
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    d.step(carstate=cs(left=True))
    d.dh.update(cs(left=True, pressed=True, torque=1.0), True, 1.0, model(), now_ns=1_050_000_000, navi=navi)
    assert d.dh.lane_change_state == STARTING
    d.dh.before_inference(cs(left=True), None, 1_100_000_000, navi=navi)
    assert d.dh.desire == log.Desire.laneChangeLeft

  def test_persistent_turn_veto_keeps_settings_and_clock_advancing(self):
    d = Drive()
    d.warm()
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    frame = d.dh._frame
    for ns in range(1_000_000_000, 1_600_000_000, 50_000_000):
      d.dh.update(cs(left=True), True, 0.0, model(), now_ns=ns, navi=navi)
    assert d.dh._frame == frame + 12
    assert d.dh._previous_update_ns == 1_550_000_000
    d.dh.update(cs(), True, 0.0, model(), now_ns=1_600_000_000)
    assert d.dh._previous_update_ns == 1_600_000_000

  def test_wait_requires_released_then_finite_permitted_torque(self):
    d = Drive()
    d.warm()
    assert d.step(10, carstate=cs(left=True, lbsd=True)) == PRE
    held = cs(left=True, pressed=True, torque=1.0)
    assert d.step(UNSEEN + 10, carstate=held) == PRE
    d.step(carstate=cs(left=True))
    for torque, allowed in ((float("inf"), True), (1.0, False)):
      d.dh.update(cs(left=True, pressed=True, torque=torque), True, 0.0, model(), allow_torque_start=allowed)
      assert d.dh.lane_change_state == PRE
      d.step(carstate=cs(left=True))
    assert d.step(carstate=held) == STARTING

  def test_torque_after_turn_inhibited_lamp_can_confirm(self):
    d = Drive()
    d.warm()
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    d.dh.update(cs(left=True), True, 0.0, model(), now_ns=1_000_000_000, navi=navi)
    assert d.dh.lane_change_state == PRE
    d.dh.update(cs(left=True, pressed=True, torque=1.0), True, 0.0, model(), now_ns=1_050_000_000, navi=navi)
    assert d.dh.lane_change_state == STARTING

  def test_new_turn_and_blue_preserve_consumed_maneuver(self):
    d = Drive()
    d.warm()
    d.step(3, carstate=cs(left=True), prob=1.0)
    assert d.dh._start_consumed
    navi = SimpleNamespace(enabled=True, error="", ts=1_200_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    lever = SimpleNamespace(sampleNs=1_200_000_000, cancelLeftNs=0, cancelRightNs=0,
                            paintSampleNs=1_200_000_000, leftPaintColor=3, rightPaintColor=1, leftDashed=False)
    d.dh.before_inference(cs(left=True), lever, 1_200_000_000, navi=navi)
    assert d.dh.desire == log.Desire.laneChangeLeft
    d.dh.update(cs(left=True), True, 1.0, model(), now_ns=1_200_000_000, navi=navi)
    assert d.dh.lane_change_state == STARTING

  def test_expired_turn_cue_requires_new_lamp_edge_for_automatic_start(self):
    d = Drive()
    d.warm()
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    d.dh.update(cs(left=True), True, 0.0, model(), now_ns=1_000_000_000, navi=navi)
    d.dh.update(cs(left=True), True, 0.0, model(), now_ns=1_050_000_000)
    assert d.dh.lane_change_state == PRE
    d.dh.update(cs(left=True, pressed=True, torque=1.0), True, 0.0, model(), now_ns=1_100_000_000)
    assert d.dh.lane_change_state == STARTING

  def test_masked_lamp_still_vetoes_first_turn_and_blue_pulse(self):
    for blue in (False, True):
      d = Drive()
      d.warm()
      d.step(2, carstate=cs(left=True))
      navi = SimpleNamespace(enabled=True, error="", ts=1_200_000_000,
                             guidance=SimpleNamespace(valid=True, state=1),
                             nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
      lever = SimpleNamespace(sampleNs=1_200_000_000, cancelLeftNs=0, cancelRightNs=0,
                              paintSampleNs=1_200_000_000, leftPaintColor=3 if blue else 1, rightPaintColor=1, leftDashed=False)
      d.dh.before_inference(cs(), lever, 1_200_000_000, navi=None if blue else navi)
      assert d.dh.desire == log.Desire.none

  def test_preengagement_held_torque_does_not_lift_turn_veto(self):
    d = Drive()
    held = cs(left=True, pressed=True, torque=1.0)
    d.step(carstate=held, lat=False)
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    for ns in range(1_000_000_000, 1_500_000_000, 50_000_000):
      d.dh.update(held, True, 0.0, model(), now_ns=ns, navi=navi)
      assert d.dh.lane_change_state != STARTING

  def test_blue_keeps_stock_torque_mode(self):
    d = Drive(need_torque=1)
    d.warm()
    lever = SimpleNamespace(sampleNs=1_200_000_000, cancelLeftNs=0, cancelRightNs=0,
                            paintSampleNs=1_200_000_000, leftPaintColor=3, rightPaintColor=1, leftDashed=False)
    d.dh.before_inference(cs(left=True), lever, 1_200_000_000)
    assert d.step(carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING

  def kerb(self, edge=3.1, std=0.4, dashed=True, left=3, right=2, side="left", edges=True):
    """Ask for a lane change with the given paint; the right road edge is `edge` m away. Whether it started, and whether the
    screen named the blue line."""
    m = model(right_room=5.0)
    m.roadEdges[1], m.roadEdgeStds = line(edge), [1.0, std] if edges else []
    d, ns, started, named = Drive(), 0, False, False
    lamp = cs(left=side == "left", right=side == "right")
    for k in range(40):
      ns += 50_000_000
      lever = SimpleNamespace(sampleNs=ns, cancelLeftNs=0, cancelRightNs=0, paintSampleNs=ns, leftPaintColor=left, rightPaintColor=right,
                              leftDashed=dashed)
      state = lamp if k >= 20 else cs()
      d.dh.before_inference(state, lever, ns)
      d.dh.update(state, True, 0.0, m, now_ns=ns)
      started, named = started or d.dh.lane_change_state == STARTING, named or d.dh.blue_line
    return started, named

  def test_dashed_blue_line_lets_us_out_of_the_kerb_side_bus_lane(self):
    # as measured on 2026-12-23: right edge 2.4 to 3.8 m, std up to 0.97
    for edge, std in ((2.4, 0.3), (3.1, 0.4), (3.8, 0.97)):
      assert self.kerb(edge, std) == (True, False)

  def test_every_other_blue_line_blocks_and_is_named(self):
    blocked = (False, True)
    assert self.kerb(dashed=False) == blocked  # solid, or the camera does not say
    assert self.kerb(edge=5.0) == blocked  # a lane fits on our right: the bus lane is the one on the left, in the median
    assert self.kerb(std=1.2) == blocked  # edge not seen
    assert self.kerb(edges=False) == blocked
    assert self.kerb(edge=-1.0) == blocked
    assert self.kerb(edge=float("nan")) == blocked
    assert self.kerb(left=1, right=3, side="right") == blocked  # into a bus lane at the kerb
    assert self.kerb(edge=5.0, left=1, right=3, side="right") == blocked

  def test_blue_line_is_not_named_for_another_reason(self):
    assert self.kerb(left=1) == (True, False)
    d = Drive()
    d.warm(m=model(**NO_LEFT_LANE))
    assert d.step(5, carstate=cs(left=True), m=model(**NO_LEFT_LANE)) == PRE and not d.dh.blue_line

  def test_no_lane_is_said_for_the_asked_side_after_a_while(self):
    narrow, d = model(**NO_LEFT_LANE), Drive()

    def said():
      return d.dh.no_lane(True, d.dh._previous_update_ns), d.dh.no_lane(False, d.dh._previous_update_ns)

    d.warm(m=narrow)
    assert said() == (False, False)  # nobody asks
    d.step(NO_LANE_FRAMES, carstate=cs(left=True), m=narrow)
    assert said() == (False, False)  # the lane may be just opening
    d.step(1, carstate=cs(left=True), m=narrow)
    assert said() == (True, False)
    d.step(carstate=cs(left=True))  # one frame with room
    assert said() == (False, False)
    d.step(NO_LANE_FRAMES - 1, carstate=cs(left=True), m=narrow)
    assert said() == (False, False)
    d.step(1, carstate=cs(left=True), m=narrow)
    assert said() == (True, False)
    d.step(3, carstate=cs(), m=narrow)
    assert said() == (False, False)

  def test_with_no_lane_on_either_side_only_the_asked_one_is_named(self):
    # Codex follow r4: asked to the right, it must not say "No Lane on the Left"
    narrow = model(left_room=0.5, right_room=0.5)
    for left in (True, False):
      d = Drive()
      d.warm(m=narrow)
      d.step(NO_LANE_FRAMES + 5, carstate=cs(left=left, right=not left), m=narrow)
      now = d.dh._previous_update_ns
      assert (d.dh.no_lane(True, now), d.dh.no_lane(False, now)) == (left, not left)

  def test_no_lane_needs_model_frames(self):
    d = Drive()
    d.warm()
    d.step(60, carstate=cs(left=True), m=SimpleNamespace(laneLines=[], laneLineProbs=[], roadEdges=[]))
    assert d.dh.lane_change_state == PRE and not d.dh.no_lane(True, d.dh._previous_update_ns)

  def test_blind_spot_still_blocks_out_of_the_bus_lane(self):
    m = model(right_room=5.0)
    m.roadEdges[1], m.roadEdgeStds = line(3.1), [1.0, 0.4]
    d, ns = Drive(), 0
    for k in range(60):
      ns += 50_000_000
      lever = SimpleNamespace(sampleNs=ns, cancelLeftNs=0, cancelRightNs=0, paintSampleNs=ns, leftPaintColor=3, rightPaintColor=2, leftDashed=True)
      state = cs(left=k >= 20, lbsd=True)
      d.dh.before_inference(state, lever, ns)
      d.dh.update(state, True, 0.0, m, now_ns=ns)
      assert d.dh.lane_change_state != STARTING and not d.dh.blue_line

  def test_bsm_torque_below_stock_floor_needs_new_press_above_floor(self):
    d = Drive(lever_min_kph=20)
    d.warm()
    d.step(10, carstate=cs(left=True, lbsd=True, v=25 / 3.6))
    assert d.step(UNSEEN, carstate=cs(left=True, v=25 / 3.6)) == PRE
    assert d.step(carstate=cs(left=True, v=25 / 3.6, pressed=True, torque=1.0)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == PRE
    assert d.step(carstate=cs(left=True)) == PRE
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING

  def test_turn_latch_preserves_deliberate_bsm_manual_confirmation(self):
    d = Drive()
    d.warm()
    navi = SimpleNamespace(enabled=True, error="", ts=1_000_000_000,
                           guidance=SimpleNamespace(valid=True, state=1),
                           nextTurn=SimpleNamespace(valid=True, direction="left", distance=100.0))
    d.dh.update(cs(left=True, lbsd=True), True, 0.0, model(), now_ns=1_000_000_000, navi=navi)
    d.step(10, carstate=cs(left=True, lbsd=True))
    assert d.step(UNSEEN, carstate=cs(left=True)) == PRE
    assert d.dh._start_veto_latched
    assert d.step(carstate=cs(left=True, pressed=True, torque=1.0)) == STARTING
