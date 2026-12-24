"""The gate for the lane beside us (side.py), through the lane-change helper modeld runs."""
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import numpy as np
import pytest

from opendbc.car.structs import car
from openpilot.cereal import custom, log, messaging
from openpilot.oniq.lanechange.corner import FIRST, SLOTS, CornerReader, parse_corner
from openpilot.oniq.lanechange.lever import LeverDesireHelper
from openpilot.oniq.lanechange.side import (
  BLINDSPOT, DATA_FRESH_NS, MISSING, STANDING, VANISH_HOLD, VEHICLE, UNSEEN_MAX, SideGate, fresh_corner, fresh_radar, unsafe_gap,
)
from openpilot.oniq.lanechange.tests.test_lever import OFF, PRE, STARTING, UNSEEN, cs, model
from openpilot.selfdrive.selfdrived.events import Events
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

EventName = log.OnroadEvent.EventName
FRAME = 50_000_000
V = 12.


def lane_model(lead=None, probs=(0.9, 0.9, 0.9, 0.9), edge_std=2.):
  m = model(probs=probs)
  for line in (*m.laneLines, *m.roadEdges):
    line.x = [float(i) for i in range(len(line.y))]
  m.roadEdgeStds = [edge_std, edge_std]
  m.leadsV3 = [lead] if lead is not None else []
  return m


def radar(*points):
  return NS(points=[NS(dRel=d, yRel=y, vRel=v) for d, y, v in points],
            errors=NS(canError=False, radarFault=False, wrongConfig=False))


def corner(*objects):
  return NS(objects=[NS(x=x, y=y, vRel=v) for x, y, v in objects])


class Ioniq9:
  """modeld's two calls per frame, on a car whose side sensors are required"""

  def __init__(self, need_torque=0, **kw):
    self.dh = LeverDesireHelper(need_torque=need_torque, lever_min_kph=20., side_data_required=True, **kw)
    self.now = 1_000_000_000
    self.step(20)

  def step(self, n=1, *, radar=radar(), corner=corner(), m=None, prob=0., valid=True, v=V, **state):  # noqa: B008
    for _ in range(n):
      self.now += FRAME
      c = cs(v=v, **state)
      kw = {"carstate_valid": valid, "radar": radar, "corner": corner}
      self.dh.before_inference(c, None, self.now, **kw)
      self.dh.update(c, True, prob, lane_model() if m is None else m, now_ns=self.now, **kw)
    return self.dh.lane_change_state

  def waits(self, n=1, **kw):
    """every one of the frames, because a change that started can be back in PRE at the end"""
    return all(self.step(1, **kw) == PRE for _ in range(n))

  def why(self, left=True):
    return self.dh.gate[left].blocked(self.now)


def can_list(ns, objects=(), skip=()):
  frames = []
  for slot in range(SLOTS):
    word = 0
    if slot < len(objects):
      x, y, v = objects[slot]
      word = 50 << 24 | round(x / .05) << 64 | round((y + 102.4) / .05) << 78 | round((v + 100.) / .05) << 91
    if slot not in skip:
      frames.append((FIRST + slot, word.to_bytes(32, "little"), 1))
  return [(ns, frames)]


# the lever alone starts a change when both sensors report an empty lane: the ground every test below stands on
def test_clear_lane_starts():
  assert Ioniq9().step(2, left=True) == STARTING


class TestHole1CornerRadar:
  @pytest.mark.parametrize("need_torque", [0, 1])
  def test_car_only_the_corner_radar_sees(self, need_torque):
    # 2026-12-20 21:41:21: alongside (x = 0), blind-spot bit off, nothing on the front radar
    d = Ioniq9(need_torque)
    push = {"pressed": True, "torque": 1.} if need_torque else {}
    assert d.waits(left=True, corner=corner((0., 3.8, -1.)))
    assert d.waits(30, left=True, corner=corner((0., 3.8, -1.)), **push)
    assert d.why() == VEHICLE and d.why(left=False) is None

  def test_from_can_to_the_gate(self):
    reader = CornerReader()
    assert reader.observe(can_list(5_000, [(0., 3.8, -1.), (20., -3., 2.)]))
    msg = messaging.new_message("oniqSide", valid=True)
    msg.oniqSide = reader.state
    side = messaging.log_from_bytes(msg.to_bytes()).oniqSide
    assert side.sampleNs == 5_000
    assert [(round(o.x, 2), round(o.y, 2), round(o.vRel, 2)) for o in side.objects] == [(0., 3.8, -1.), (20., -3., 2.)]
    gate = SideGate(required=True)
    gate.update(1, cs(v=V), model=lane_model(), radar=radar(), corner=side)
    assert gate[True].blocked(1) == VEHICLE

  def test_empty_and_foreign_frames(self):
    assert parse_corner(bytes(32)) is None
    reader = CornerReader()
    assert reader.observe(can_list(5_000)) and len(reader.state.objects) == 0
    other_bus = [(ns, [(a, d, 129) for a, d, _ in f]) for ns, f in can_list(9_000)]
    assert not reader.observe(other_bus) and reader.state.sampleNs == 5_000

  def test_one_silent_slot_makes_the_list_old(self):
    reader = CornerReader()
    assert not reader.observe(can_list(1_000, skip=(3,)))  # never complete yet
    reader.observe(can_list(2_000))
    assert reader.observe(can_list(900_000_000, skip=(3,)))
    assert reader.state.sampleNs == 2_000 and fresh_corner(reader.state, True, 900_000_000) is None


class TestHole2MissingData:
  @pytest.mark.parametrize("lost", [{"corner": None}, {"radar": None}, {"valid": False}])
  def test_silence_is_not_an_empty_lane(self, lost):
    d = Ioniq9()
    d.step(5, **lost)
    assert d.why() == MISSING and d.why(left=False) == MISSING
    assert d.step(10, left=True, **lost) != STARTING

  def test_goes_once_the_data_is_back(self):
    d = Ioniq9()
    assert d.waits(10, left=True, corner=None)
    assert d.waits(10, left=True)
    assert d.step(15, left=True) == STARTING

  def test_no_blindspot_sensor_in_the_fingerprint(self):
    d = Ioniq9(has_blindspot=False)
    assert d.waits(40, left=True) and d.why() == MISSING

  def test_other_cars_keep_working_without_them(self):
    dh = LeverDesireHelper(need_torque=0, lever_min_kph=20.)
    for i in range(20):
      dh.update(cs(v=V, left=i > 15), True, 0., lane_model())
    assert dh.lane_change_state == STARTING

  def test_freshness(self):
    r = radar((3., 3., 0.))
    assert fresh_radar(r, True, DATA_FRESH_NS) is r
    assert fresh_radar(r, True, DATA_FRESH_NS + 1) is None and fresh_radar(r, True, -1) is None and fresh_radar(r, False, 0) is None
    r.errors.radarFault = True
    assert fresh_radar(r, True, 0) is None
    side = custom.OniqSide.new_message()
    assert fresh_corner(side, True, 10) is None  # never received
    side.sampleNs = 1_000
    assert fresh_corner(side, True, 1_000 + DATA_FRESH_NS) is side
    assert fresh_corner(side, True, 1_001 + DATA_FRESH_NS) is None and fresh_corner(side, True, 999) is None

  def test_unreadable_corner_message_is_missing_data(self):
    good = {"x": 20., "y": 3., "vRel": 0.}
    message = lambda *objects: custom.OniqSide.new_message(sampleNs=1_000, objects=list(objects))  # noqa: E731
    assert fresh_corner(message(*[good] * SLOTS), True, 1_000) is not None
    assert fresh_corner(message(), False, 1_000) is None
    assert fresh_corner(message(*[good] * (SLOTS + 1)), True, 1_000) is None
    for field in good:
      for value in (float("nan"), float("inf")):
        assert fresh_corner(message(good, good | {field: value}), True, 1_000) is None


class TestHole3Vanished:
  def test_held_blinker_does_not_start_when_the_neighbour_drops_out_of_view(self):
    # 2026-12-23 14:30:39 and 12-22 15:22:31: blind-spot bit off, nothing else sees it
    d = Ioniq9()
    assert d.waits(10, left=True, lbsd=True)
    assert d.waits(UNSEEN + 60, left=True)  # never by itself, however long the lane looks empty

  def test_neighbour_lost_while_carstate_was_invalid(self):
    d = Ioniq9()
    d.step(5, lbsd=True)
    assert d.waits(UNSEEN + 5, left=True, valid=False)  # the wait only starts once the data is back
    assert d.waits(60, left=True)

  def test_wheel_nudge_does_not_skip_the_hold_but_asks_again_after_it(self):
    d = Ioniq9()
    push = {"left": True, "pressed": True, "torque": 1.}
    d.step(5, left=True, lbsd=True)
    d.step(5, left=True)
    assert d.waits(60, **push)
    d.step(20, left=True)
    assert d.step(**push) == STARTING

  def test_new_flick_during_the_hold_waits_too(self):
    d = Ioniq9()
    d.step(5, left=True, lbsd=True)
    d.step(20)
    assert d.waits(30, left=True)
    d.step(UNSEEN)
    assert d.step(2, left=True) == STARTING

  def drives_off(self, d):
    for x in (0., 1., 2.5, 4., 5.5):
      assert d.waits(3, left=True, corner=corner((x, 3., 4.)))
    assert d.waits(4, left=True, corner=corner((6.5, 3., 4.)))  # LEFT_HOLD

  def test_goes_by_itself_once_seen_driving_off_ahead(self):
    d = Ioniq9()
    self.drives_off(d)
    assert d.step(5, left=True, corner=corner((8., 3., 4.))) == STARTING

  def test_after_the_blind_spot_bit_only_a_new_request_goes(self):
    # the bit does not say which car it was, so the one seen driving off proves nothing
    d = Ioniq9()
    d.step(10, left=True, lbsd=True)
    self.drives_off(d)
    assert d.waits(UNSEEN + 40, left=True)
    d.step()
    assert d.step(2, left=True) == STARTING

  @pytest.mark.parametrize("both", [True, False])
  @pytest.mark.parametrize("lamp", [82, 400])
  @pytest.mark.parametrize("bit", [20, 40, 100])
  def test_another_car_driving_off_does_not_stand_for_the_one_beside_us(self, bit, lamp, both):
    # Codex wait r1: the bit goes off with its car still beside us, and at that moment a second car appears 3.5 m ahead
    # and leaves at 3 m/s. 1.0.27 started 0.9 s later by itself, 1.0.26 did not.
    d = Ioniq9()
    states = [d.step(v=43 / 3.6, left=i < lamp, lbsd=i < bit, corner=corner(*car), radar=radar(*car if both else ()))
              for i in range(300) for car in [((3.5 + .15 * (i - bit), 3., 3.),) if i >= bit else ()]]
    assert STARTING not in states

  @pytest.mark.parametrize("x", [0., 1.5])
  @pytest.mark.parametrize("y", [1.85, 1.9, 1.95])
  @pytest.mark.parametrize("front", [False, True])
  def test_a_car_level_with_us_on_the_line_is_beside_us(self, x, y, front):
    # Codex wait r1: our line at 1.8 m, one car drives off, another stays level with us at 1.9 m
    d, level = Ioniq9(), (x, y, 0.)
    for i in range(160):
      leaving = (4. + .15 * max(0, i - 20), 3., 3. if i >= 20 else 0.)
      by_corner, by_front = ((leaving,), (leaving, level)) if front else ((leaving, level), (leaving,))
      assert d.waits(1, left=True, corner=corner(*by_corner), radar=radar(*by_front)), i

  @pytest.mark.parametrize("y", [1.5, 1.9, 1.95])
  def test_a_car_on_the_line_does_not_stand_for_the_one_in_the_lane(self, y):
    # Codex bit r1: the first one is not seen again, the second falls back along the line
    d = Ioniq9()
    assert d.waits(5, left=True, corner=corner((1.5, 2.6, 0.)))
    assert d.waits(4, left=True, corner=corner((0., y, -8.)))
    assert d.waits(180, left=True)

  def test_a_line_close_to_us_does_not_open_the_lane(self):
    # Codex bit r1: our line only 0.7 m out
    m = lane_model()
    m.laneLines[1].y = [-.7] * len(m.laneLines[1].y)
    for y in (.75, .95, 1.5):
      d = Ioniq9()
      d.step(3, m=m, corner=corner((1.5, y, 0.)))
      assert d.why() == VEHICLE, y

  @pytest.mark.parametrize("side", [
    {"radar": radar((1.5, 1.4, 0.))},
    {"corner": corner((0., 1.4, 0.))},  # behind us: the corner radar says x=0 for that too
    {"m": lane_model(lead=NS(prob=.9, x=[1. + 1.52], y=[-1.9], v=[0.]))},  # a stopped lead of the model
  ])
  def test_our_own_lane_is_not_beside_us(self, side):
    d = Ioniq9()
    d.step(3, **side)
    assert d.why() is None and d.step(2, left=True, **side) == STARTING

  def test_goes_by_itself_once_it_fell_far_enough_behind(self):
    # 2026-12-19 10:48:21: overtaken at 8 m/s; 12 m behind us after 1.5 s, 1.8 s with the error of the reckoning
    d = Ioniq9()
    assert d.waits(3, left=True, corner=corner((2., 3., -8.)))
    assert d.waits(3, left=True, corner=corner((0., 3., -8.)))
    assert d.waits(28, left=True)
    assert d.step(10, left=True) == STARTING

  def test_slow_drop_back_is_not_a_way_out(self):
    d = Ioniq9()
    d.step(5, left=True, corner=corner((0., 3., -1.)))
    assert d.waits(UNSEEN + 10, left=True)

  def drive_beside(self, tap=None):
    # 2026-12-24 11:16:47.5 to 11:16:53.1: last seen 1.9 m ahead, slower than us; we slow from 55 to 50 km/h and it comes out
    # again. The black car 10 to 16 m ahead is seen all the time.
    d = Ioniq9()
    d.step(5, v=15.3, corner=corner((9.5, 2.8, -.4)), radar=radar((1.9, 2.6, -.6)))
    states = []
    for i in range(112):
      asked = tap is not None and tap <= i < tap + 80
      ahead = corner((9.5 + 7. * (i / 112) ** 2, 3.2, -.4 + 2.8 * i / 112))
      states.append(d.step(v=15.3 - 1.4 * i / 112, left=asked, corner=ahead))
    return d, states

  @pytest.mark.parametrize("tap", range(0, 112, 2))
  def test_car_level_with_us_that_no_sensor_sees(self, tap):
    d, states = self.drive_beside(tap)
    assert STARTING not in states and d.why() == VEHICLE

  @staticmethod
  def line_at(near, lead=None, probs=(.9, .9, .9, .9)):
    """our left line, and the middle of the car ahead as the model has it: m ahead of our radar, m to the left"""
    m = lane_model(lead=NS(prob=.9, x=[lead[0] + 1.52], y=[-lead[1]], v=[V]) if lead else None, probs=probs)
    m.laneLines[1].y = [-near] * len(m.laneLines[1].y)
    m.laneLines[0].y = [-near - 3.7] * len(m.laneLines[0].y)
    return m

  def comes_over(self, *ys, stays=0, near=1.8, lead=True, probs=(.9, .9, .9, .9)):
    """a car 7 m ahead moves from the next lane into ours, on both radars"""
    d = Ioniq9()
    d.step(5, m=self.line_at(near), corner=corner((7., near + 1.2, .2)))
    for y in (*ys, *[ys[-1]] * stays):
      d.step(m=self.line_at(near, (7.5, y) if lead else None, probs), corner=corner((7., y, .2)), radar=radar((8.3, y - .2, .2)))
    return d

  def test_a_car_now_straight_ahead_of_us_is_not_beside_us(self):
    # 2026-12-24 12:11:08: we moved in 7 m behind a car, saw it all the time, and could not go on to the next lane for 10 s
    over = np.arange(2.8, .2, -.1)
    assert self.comes_over(*over, stays=10).why() == VEHICLE  # it may still be at an angle
    d = self.comes_over(*over, stays=25)
    assert d.why() is None and d.step(2, left=True, corner=corner((7., .3, .2))) == STARTING

  @pytest.mark.parametrize("how", [{"lead": False}, {"probs": (.1, .1, .1, .1)}], ids=["no lead of the model", "no line"])
  def test_without_the_model_nothing_is_forgotten(self, how):
    assert self.comes_over(*np.arange(2.8, .2, -.1), stays=60, **how).why() == VEHICLE

  def test_a_return_from_its_side_does_not_say_where_the_car_is(self):
    d = Ioniq9()
    for y in (*np.arange(2.8, .4, -.1), *[.4] * 60):  # its right side; the model has its middle 1 m further out
      d.step(m=self.line_at(1.8, (7.5, y + 1.)), corner=corner((7., y, .2)))
    assert d.why() == VEHICLE

  def test_a_car_lost_between_the_lanes_still_blocks(self):
    d = self.comes_over(*np.arange(2.8, 1., -.1))
    assert d.why() == VEHICLE
    assert d.waits(UNSEEN + 10, left=True)

  def test_a_car_at_an_angle_still_reaches_over_the_line(self):
    # Codex follow r2: line at 2.2 m, 4 m ahead, y from 2.5 to 0.9 m in 0.2 m steps
    d = Ioniq9()
    for y in np.arange(2.5, .8, -.2):
      assert d.waits(1, left=True, m=self.line_at(2.2, (4., y)), corner=corner((4., y, 0.)))
    assert d.why() == VEHICLE
    assert d.waits(UNSEEN, left=True, m=self.line_at(2.2))

  @pytest.mark.parametrize("gone", [False, True])
  def test_an_old_line_does_not_forget_a_car(self, gone):
    # Codex follow r2: at 0.9 m the last model still has the line at 2.2 m, the new one at 1.65 m, or there is no new one
    d = Ioniq9()
    for y in np.arange(2.5, 1., -.2):
      d.step(left=True, m=self.line_at(2.2, (4., y)), corner=corner((4., y, 0.)))
    m = self.line_at(1.65, (4., .9))
    for _ in range(60):
      d.now += FRAME
      c, kw = cs(v=V, left=True), {"radar": radar(), "corner": corner((4., .9, 0.))}
      d.dh.before_inference(c, None, d.now, **kw)
      d.dh.update(c, True, 0., None if gone else m, now_ns=d.now, **kw)
      assert d.why() == VEHICLE and d.dh.lane_change_state != STARTING

  def test_a_car_on_the_line_is_not_let_go_because_it_pulls_away(self):
    # Codex follow r2: line at 2.2 m; from 3.65 m ahead and 2.55 m out at +1 m/s to 2.25 m out, and on along the line
    d, x, y = Ioniq9(), 3.65, 2.55
    for _ in range(100):
      assert d.waits(1, left=True, m=self.line_at(2.2, (x, y)), corner=corner((x, y, 1.)))
      x, y = x + .05, max(2.25, y - .05)

  def test_a_car_straddling_the_line_is_still_in_that_lane(self):
    # Codex follow r1: the line is 0.85 m from our centre there, a car centred at 0.65 m reaches well over it
    d = Ioniq9()
    for y in (1.10, .90, .75, *[.65] * 100):
      assert d.waits(1, left=True, m=self.line_at(.85, (7., y)), corner=corner((7., y, .2)))

  def test_another_faster_car_does_not_explain_a_lost_neighbour(self):
    # Codex follow r1
    d, m = Ioniq9(), self.line_at(.85)
    for seen in ((7., 1.10, -1.), (7., .93, -1.)):
      assert d.waits(1, left=True, m=m, corner=corner(seen))
    assert d.waits(1, left=True, m=m)
    for i in range(40):
      assert d.waits(1, left=True, m=m, corner=corner((9. + .2 * i, .65, 4.)))
    assert d.waits(UNSEEN, left=True, m=m)

  def test_the_same_with_the_other_car_all_on_our_side(self):
    d, m = Ioniq9(), self.line_at(2.2)
    d.step(3, m=m, corner=corner((7., 2.5, -1.)))
    d.step(m=m, corner=corner((7., 2.2, -1.)))
    d.step(m=m)
    assert d.waits(UNSEEN, left=True, m=m, corner=corner((7.5, .9, 4.)))

  def test_a_car_well_ahead_and_leaving_does_not_keep_the_lane_blocked(self):
    # Codex follow r1: 1.8 m to the line, it stays at 0.8 m and pulls away at 2 m/s
    d, x = Ioniq9(), 4.
    for y in (2.1, 1.85, 1.5, 1.2, .9):
      d.step(corner=corner((x, y, 2.)))
      x += .1
    while x < 27.9:
      d.step(corner=corner((x, .8, 2.)))
      x += .1
    assert d.step(2, left=True, corner=corner((x, .8, 2.))) == STARTING

  @pytest.mark.parametrize("lead", [(7., .4, .2), (5., .9, .2), (0., 1.2, .2)])
  def test_the_car_ahead_of_us_does_not_explain_a_neighbour(self, lead):
    d = Ioniq9()
    d.step(5, corner=corner((7., 2.2, .2), lead))
    assert d.waits(UNSEEN + 10, left=True, corner=corner(lead))

  def test_a_car_that_comes_out_later_does_not_explain_the_unseen_one(self):
    # Codex r4: 5 s after the neighbour was lost another car merges in 4 m ahead and leaves; the first is 3.5 m behind us
    d = Ioniq9()
    d.step(5, left=True, corner=corner((0., 3., -.6)))
    assert d.waits(100, left=True)
    for i in range(90):
      assert d.waits(1, left=True, corner=corner((4. + .1 * i, 3., 2.)))
    assert all(d.step(left=True) != STARTING for _ in range(200))
    d.step(5)
    assert d.step(2, left=True) == STARTING  # the driver asks again, past UNSEEN_MAX

  @pytest.mark.parametrize("v, why", [(V, None), (V - 5., VEHICLE)])
  def test_our_braking_brings_a_slower_car_back(self, v, why):
    d = Ioniq9()
    d.step(5, corner=corner((0., 3., -4.)))
    d.step(20)
    assert d.why() == VEHICLE
    d.step(80, v=v)
    assert d.why() == why

  def test_unseen_ends_by_itself(self):
    d = Ioniq9()
    d.step(5, corner=corner((1., 3., 0.)))
    d.step(round(UNSEEN_MAX * 20) - 1)
    assert d.why() == VEHICLE
    assert d.waits(40, left=True)  # ended under a waiting request: the driver asks again
    d.step(5)
    assert d.step(2, left=True) == STARTING

  def test_another_car_leaving_ahead_does_not_clear_the_one_beside_us(self):
    # 2026-12-20 21:44:08: one car 11 m ahead and leaving, another beside us
    d = Ioniq9()
    d.step(10, left=True, lbsd=True, corner=corner((11.4, 3., 2.)))
    assert d.waits(40, left=True, corner=corner((12., 3., 2.)))

  def test_only_the_same_car_seen_leaving_frees_the_lane(self):
    # behind the blind-spot bit: a car 6 m ahead and leaving is another one
    d = Ioniq9()
    d.step(10, left=True, lbsd=True)
    assert d.waits(UNSEEN + 20, left=True, corner=corner((6., 3., 4.)))
    # a corner object that drops out, while another car leaves from 5 m further ahead
    d = Ioniq9()
    d.step(10, left=True, corner=corner((2., 3., 0.), (7., 3., 4.)))
    assert d.waits(UNSEEN + 20, left=True, corner=corner((7.5, 3., 4.)))

  def test_every_neighbour_has_to_be_seen_leaving(self):
    d = Ioniq9()
    d.step(10, left=True, lbsd=True, corner=corner((5.5, 3., 0.)))
    for x in (6., 7., 8., 9., 10.):  # this one leaves; the bit was about something else
      assert d.waits(5, left=True, corner=corner((x, 3., 4.)))
    assert d.waits(UNSEEN + 20, left=True)

  @pytest.mark.parametrize("v_rel", [0., 0.4])
  def test_a_farther_reading_is_not_seen_leaving(self, v_rel):
    # the two radars differ by up to 2.4 m on one car: 5 m on the corner radar, then only 7.5 m on the front one, no nearer to leaving
    d = Ioniq9()
    d.step(10, left=True, corner=corner((5., 3., 0.)))
    assert d.waits(60, left=True, radar=radar((7.5, 3., v_rel)))
    assert d.waits(UNSEEN + 20, left=True)  # and gone from there it is still unexplained
    d = Ioniq9()
    d.step(10, left=True, corner=corner((5., 3., 0.)))
    d.step(5, left=True, radar=radar((7.5, 3., v_rel)))
    assert d.step(12, left=True, radar=radar((8., 3., 1.))) == STARTING  # now it does leave

  def test_a_slow_drift_ahead_frees_the_lane_once_safe_for_either_radar(self):
    # 0.4 m/s from 5 m on: the least gap at 12 m/s is 7.2 m, and the radars may differ by 3 m
    d = Ioniq9()
    x = 5.
    while x < 10.1:
      d.step(corner=corner((x, 3., 0.4)))
      assert d.why() == VEHICLE, x
      x += 0.4 * 0.05
    for _ in range(20):
      d.step(corner=corner((x, 3., 0.4)))
      x += 0.4 * 0.05
    assert d.why() is None
    assert d.step(2, left=True, corner=corner((x, 3., 0.4))) == STARTING

  def test_two_radars_on_one_car_are_one_car(self):
    # 2026-12-20 13:49:11: its speed jumps as it comes out from alongside; the front radar sees it further ahead, then loses it
    d = Ioniq9()
    d.step(3, left=True, corner=corner((1.1, 3.3, 1.4)))
    assert d.waits(3, left=True, corner=corner((2.8, 3.5, 6.2)), radar=radar((5., 3., 6.), (7.5, 3.2, 6.)))
    assert d.waits(3, left=True, corner=corner((4., 3.3, 6.2)))
    assert d.waits(5, left=True, corner=corner((5.5, 3.3, 6.2)))
    assert d.step(8, left=True, corner=corner((7., 3.3, 6.2))) == STARTING

  @pytest.mark.parametrize("need_torque", [0, 1])
  def test_torque_held_through_it_is_no_new_request(self, need_torque):
    d = Ioniq9(need_torque=need_torque)
    push = {"left": True, "pressed": True, "torque": 1.}
    d.step(5, lbsd=True)
    d.step(5, left=True, lbsd=True)
    d.step(5, lbsd=True, **push)
    assert d.waits(UNSEEN + 40, **push)
    d.step(5, left=True)
    assert d.step(2, **push) == STARTING

  @pytest.mark.parametrize("beside", [{"corner": corner((0., 3., 0.))}, {"corner": None}, {"radar": None}])
  def test_no_second_change_after_a_finished_one(self, beside):
    d = Ioniq9()
    push = {"left": True, "pressed": True, "torque": 1.}
    d.step(2, left=True)
    d.step(20, left=True, prob=.5)
    assert d.step(left=True, prob=0.) == PRE  # done, lamp still on
    d.step(5, left=True, **beside)
    for _ in range(40):
      assert d.step(**push, **beside) == PRE and d.dh.desire == log.Desire.none


class TestHole4Screen:
  def events(self, gate, direction=log.LaneChangeDirection.left, alive=True, valid=True, **state):
    """selfdrived's own lane-change lines, on a gate message from modeld"""
    import ast
    import inspect
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(SelfdriveD.update_events)))
    lines = next(n for n in ast.walk(tree) if isinstance(n, ast.If) and "preLaneChange" in ast.unparse(n.test))
    events = Events()
    sm = MagicMock(alive={"oniqLaneGate": alive}, valid={"oniqLaneGate": valid})
    sm.__getitem__.side_effect = {
      "modelV2": NS(meta=NS(laneChangeState=log.LaneChangeState.preLaneChange, laneChangeDirection=direction)), "oniqLaneGate": gate}.get
    CS = car.CarState.new_message(**state)
    exec(compile(ast.Module([lines], []), "selfdrived", "exec"),
         {"self": NS(sm=sm, events=events), "CS": CS, "LaneChangeState": log.LaneChangeState, "LaneChangeDirection": log.LaneChangeDirection,
          "EventName": EventName})
    return events.names

  @pytest.mark.parametrize("why", [MISSING, BLINDSPOT, VEHICLE, STANDING])
  def test_any_reason_shows_blocked(self, why):
    gate = custom.OniqLaneGate.new_message(leftBlocked=why)
    assert self.events(gate) == [EventName.laneChangeBlocked]
    assert self.events(gate, log.LaneChangeDirection.right) == [EventName.preLaneChangeRight]

  def test_clear_lane_and_blindspot_bit_as_before(self):
    gate = custom.OniqLaneGate.new_message()
    assert self.events(gate) == [EventName.preLaneChangeLeft]
    assert self.events(gate, leftBlindspot=True) == [EventName.laneChangeBlocked]

  @pytest.mark.parametrize("old", [{"alive": False}, {"valid": False}])
  def test_the_banner_does_not_outlive_its_data(self, old):
    gate = custom.OniqLaneGate.new_message(leftBlocked=VEHICLE)
    assert self.events(gate, **old) == [EventName.preLaneChangeLeft]
    assert self.events(gate, leftBlindspot=True, **old) == [EventName.laneChangeBlocked]


class TestWithdrawn:
  """A start the model already took cannot be recalled: the driver is told."""

  def started(self):
    d = Ioniq9()
    assert d.step(2, left=True) == STARTING
    return d

  def test_before_the_model_took_it_nothing_is_said(self):
    d = self.started()
    d.now += FRAME
    d.dh.before_inference(cs(v=V, left=True), None, d.now, radar=radar(), corner=corner((0., 3., 0.)))
    assert d.dh.lane_change_state == OFF and d.dh.desire == log.Desire.none and not d.dh.hold_lane(d.now)

  @pytest.mark.parametrize("seen", [{"corner": corner((0., 3., 0.))}, {"lbsd": True}])
  def test_after_it_the_driver_is_told_for_two_seconds(self, seen):
    d = self.started()
    d.step(3, left=True, prob=.9)
    assert d.step(left=True, prob=.9, **seen) == OFF and d.dh.hold_lane(d.now)
    d.step(38)
    assert d.dh.hold_lane(d.now)
    d.step(5)
    assert not d.dh.hold_lane(d.now)

  def test_the_drivers_own_cancel_says_nothing(self):
    d = self.started()
    d.step(3, left=True, prob=.9)
    assert d.step(right=True, prob=.9) == OFF and not d.dh.hold_lane(d.now)

  def test_later_objects_do_not_stop_a_running_change(self):
    d = self.started()
    d.step(15, left=True, prob=.9)
    assert d.step(3, left=True, prob=.9, corner=corner((0., 3., 0.))) == STARTING


class TestZone:
  def blocked(self, v=V, m=None, **kw):
    gate = SideGate(required=False)
    gate.update(1, cs(v=v), model=lane_model() if m is None else m, **kw)
    return gate[True].blocked(1), gate[False].blocked(1)

  def test_sides_and_signs(self):
    assert self.blocked(radar=radar((3.2, 2.1, -.4))) == (VEHICLE, None)
    assert self.blocked(radar=radar((0., -3.1, .4))) == (None, VEHICLE)
    assert self.blocked(radar=radar((3., .8, 0.), (4., -7., 0.))) == (None, None)  # our own lane, two lanes over

  def test_fading_line_does_not_lose_a_close_car(self):
    # 2026-12-20 10:45:35: 2.0 m to the side; the zone jumped outside it when the line faded
    m = lane_model()
    m.laneLines[2].y = [1.27] * len(m.laneLines[2].y)
    gate = SideGate(required=False)
    faded = lane_model(probs=(.9, .9, .3, .3))
    faded.laneLines[2].y = m.laneLines[2].y
    for i in range(30):
      gate.update(1 + i * FRAME, cs(v=V), model=m if i < 5 else faded, radar=radar((4.1, -2.0, 1.5)))
      gate.sides[1]._until_ns = min(gate.sides[1]._until_ns, 1 + i * FRAME)  # no help from the hold
      assert gate[False].blocked(1 + i * FRAME) == VEHICLE

  def test_standing_vehicle_counts_and_guard_rail_does_not(self):
    # 2026-12-20 10:48:15: a standing bus 2.8 m to the side, only our near line seen
    m = lane_model(probs=(.1, .9, .9, .1))
    assert self.blocked(m=m, radar=radar((3., 3., -V))) == (STANDING, None)
    rail = lane_model(edge_std=.4)
    rail.roadEdges[0].y = [-3.] * len(rail.roadEdges[0].y)
    assert self.blocked(m=rail, radar=radar(*((x, 2.9, -V) for x in range(1, 12)))) == (None, None)
    assert self.blocked(m=rail, radar=radar((3., 2.9, 0.))) == (VEHICLE, None)  # something that moves is no rail

  def test_far_standing_return_needs_both_lines(self):
    assert self.blocked(m=lane_model(), radar=radar((18., 3.6, -V))) == (STANDING, None)
    assert self.blocked(m=lane_model(probs=(.1, .9, .9, .1)), radar=radar((18., 3.6, -V))) == (None, None)

  def test_zone_follows_a_bend(self):
    m = lane_model()
    m.laneLines[1].y = [-1.8 - .2 * x for x in m.laneLines[1].x]
    assert self.blocked(m=m, v=25., radar=radar((7., 2.6, 0.))) == (None, None)

  def test_vision_alone_can_block(self):
    lead = NS(prob=.9, x=[5.], y=[-3.], v=[0.])
    assert self.blocked(m=lane_model(lead))[0] == VEHICLE
    lead.y = [3.]
    assert self.blocked(m=lane_model(lead))[1] == VEHICLE
    lead.prob = .3
    assert self.blocked(m=lane_model(lead)) == (None, None)

  def test_a_stopped_car_the_model_sees_is_no_rail(self):
    # 0.3 m past the line and on the road edge: a rail for a radar, but the model reports cars only
    m = lane_model(NS(prob=.9, x=[5.5], y=[-2.1], v=[0.]), edge_std=.1)
    assert self.blocked(m=m)[0] == VEHICLE
    assert self.blocked(m=lane_model(edge_std=.1), radar=radar((4., 2.1, -V)))[0] is None

  def test_gap(self):
    assert unsafe_gap(0., 0., 15.) and unsafe_gap(5., 3., 15.) and unsafe_gap(10., -4., 15.)
    assert unsafe_gap(6.2, 0., 13.6) and not unsafe_gap(8.5, 0., 13.6)
    assert not unsafe_gap(10., 2., 15.) and not unsafe_gap(float("nan"), 0., 15.)

  def test_hold_length(self):
    gate = SideGate(required=False)
    gate.update(0, cs(v=V, lbsd=True))
    assert gate[True].blocked(round(VANISH_HOLD * 1e9)) == BLINDSPOT and gate[True].blocked(round(VANISH_HOLD * 1e9) + 1) is None
