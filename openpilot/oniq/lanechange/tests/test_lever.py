"""Lever-only lane change (LeverDesireHelper): starts, gates, cancels, timeout and the setting.

Inputs are plain objects with the stock field names; the model has four lane lines and two road edges as modelV2.
"""
import random
from types import SimpleNamespace

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper, LaneChangeDirection, LaneChangeState
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.oniq.lanechange.lever import BSD_HOLD_SEC, PARAM, PARAM_MIN_KPH, PARAM_READ_FRAMES, LeverDesireHelper

OFF, PRE, STARTING = LaneChangeState.off, LaneChangeState.preLaneChange, LaneChangeState.laneChangeStarting
V = 20.0  # m/s, above the stock 20 mph minimum


def line(y):
  return SimpleNamespace(y=[y] * len(ModelConstants.T_IDXS))


def model(left_room=3.7, right_room=3.7, edge_extra=3.0):
  """Ego lane +-1.8 m. `*_room` is the room to the next line on that side; the road edge is `edge_extra` further."""
  return SimpleNamespace(
    laneLines=[line(-1.8 - left_room), line(-1.8), line(1.8), line(1.8 + right_room)],
    roadEdges=[line(-1.8 - left_room - edge_extra), line(1.8 + right_room + edge_extra)],
  )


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
    d = LeverDesireHelper(need_torque=0)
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

  def test_stock_minimum_still_applies_below_it(self):
    d = Drive(lever_min_kph=0)
    d.step(int(1.0 / DT_MDL), carstate=cs(v=25 / 3.6))
    assert d.step(10, carstate=cs(left=True, v=25 / 3.6)) == OFF  # 20 mph floor is stock's


class TestBlindspot(OpenpilotTestCase):
  def test_blindspot_blocks_and_holds_2s(self):
    d = Drive()
    d.warm()
    assert d.step(20, carstate=cs(left=True, lbsd=True)) == PRE
    hold = int(BSD_HOLD_SEC / DT_MDL)
    assert d.step(hold - 1, carstate=cs(left=True)) == PRE
    assert d.step(2, carstate=cs(left=True)) == STARTING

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
    assert d.step(carstate=cs(left=True, pressed=True, torque=-1.0)) == OFF
    assert d.step(40, carstate=cs(left=True)) == OFF  # lamp still on: ignored
    d.step(carstate=cs())
    assert d.step(2, carstate=cs(left=True)) == STARTING  # a new flick works

  def test_opposite_torque_in_starting_cancels(self):
    d = Drive()
    d.warm()
    assert d.step(2, carstate=cs(right=True)) == STARTING
    d.step(5, carstate=cs(right=True), prob=0.5)
    assert d.step(carstate=cs(right=True, pressed=True, torque=1.0), prob=0.5) == OFF
    assert d.dh.desire == log.Desire.none
    assert d.step(40, carstate=cs(right=True), prob=0.5) == OFF

  def test_opposite_press_held_since_before_engage_blocks_and_cancels(self):
    # stock ignores a press that began before engaging; the cancel must not
    d = Drive()
    d.step(30, carstate=cs(pressed=True, torque=-1.0), lat=False)
    d.step(int(1.0 / DT_MDL), carstate=cs(pressed=True, torque=-1.0))
    assert d.step(10, carstate=cs(left=True, pressed=True, torque=-1.0)) == OFF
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


class TestSetting(OpenpilotTestCase):
  def test_off_never_changes_lanes(self):
    d = Drive(need_torque=-1)
    d.warm()
    assert d.step(40, carstate=cs(left=True, pressed=True, torque=1.0)) == OFF
    assert d.dh.desire == log.Desire.none

  def test_defaults_are_stock_torque_and_40kph(self):
    # PM decision 2026-12-17: lever-only is opt-in until a yellow-line check exists
    assert Params().get(PARAM, return_default=True) == 1
    assert Params().get(PARAM_MIN_KPH, return_default=True) == 40
    d = LeverDesireHelper()
    assert d.need_torque == 1 and d.lever_min_kph == 40

  def test_default_install_needs_torque(self):
    d = LeverDesireHelper()
    m = model()
    for _ in range(int(1.0 / DT_MDL)):
      d.update(cs(), True, 0.0, m)
    for _ in range(40):
      d.update(cs(left=True), True, 0.0, m)
    assert d.lane_change_state == PRE
    d.update(cs(left=True, pressed=True, torque=1.0), True, 0.0, m)
    assert d.lane_change_state == STARTING

  def test_param_is_read(self):
    params = Params()
    params.put(PARAM, 1, block=True)
    d = LeverDesireHelper()
    assert d.need_torque == 1
    params.put(PARAM, 0, block=True)
    params.put(PARAM_MIN_KPH, 60, block=True)
    m = model()
    for _ in range(PARAM_READ_FRAMES):
      d.update(cs(), True, 0.0, m)
    assert d.need_torque == 0 and d.lever_min_kph == 60

  def test_torque_setting_is_stock(self):
    """need_torque=1 reproduces stock DesireHelper frame by frame on random inputs."""
    rng = random.Random(7)
    stock, ours = DesireHelper(), LeverDesireHelper(need_torque=1)
    lamp, lat = 0, True
    for _ in range(20000):
      if rng.random() < 0.03:
        lamp = rng.choice((0, 1, 2, 3))
      if rng.random() < 0.01:
        lat = not lat
      c = cs(left=lamp in (1, 3), right=lamp in (2, 3), v=rng.choice((5.0, 20.0, 30.0)),
             pressed=rng.random() < 0.2, torque=rng.uniform(-2, 2), lbsd=rng.random() < 0.1, rbsd=rng.random() < 0.1)
      prob = rng.choice((0.0, 0.01, 0.5, 1.0))
      m = model(left_room=rng.choice((0.3, 3.7)), right_room=rng.choice((0.3, 3.7)))
      stock.update(c, lat, prob)
      ours.update(c, lat, prob, m)
      assert (ours.lane_change_state, ours.lane_change_direction, ours.desire, ours.lane_change_timer) == \
             (stock.lane_change_state, stock.lane_change_direction, stock.desire, stock.lane_change_timer)

  def test_lever_mode_only_adds_starts_and_cancels(self):
    """Lever mode never starts against a blind spot and never starts without a lamp."""
    rng = random.Random(11)
    d = LeverDesireHelper(need_torque=0)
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
    c = messaging.new_message('carState').carState
    c.vEgo = V
    d = LeverDesireHelper(need_torque=0)
    for _ in range(int(1.0 / DT_MDL)):
      d.update(c, True, 0.0, m)
    c.leftBlinker = True
    d.update(c, True, 0.0, m)
    d.update(c, True, 0.0, m)
    assert d.lane_change_state == STARTING
