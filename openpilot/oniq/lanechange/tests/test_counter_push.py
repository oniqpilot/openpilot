"""Torque the other way ends a change only when it is held, and a change the model still finishes keeps its side checks."""
from types import SimpleNamespace

from openpilot.cereal import log
from openpilot.oniq.lanechange.lever import COUNTER_PUSH_FRAMES
from openpilot.oniq.lanechange.tests.test_lever import OFF, PRE, STARTING, cs
from openpilot.oniq.lanechange.tests.test_side import FRAME, V, Ioniq9, corner, lane_model, radar

import pytest

SIDES = pytest.mark.parametrize("left", [True, False], ids=["left", "right"])


class Change:
  """A lane change to one side. Torque is given toward the change (+) or against it (-)."""

  def __init__(self, left):
    self.left, self.car = left, Ioniq9()

  def step(self, n=1, torque=0., pressed=None, lamp=True, bit=False, other_bit=False, y=3., objects=None, **kw):
    left = self.left
    state = {"left": lamp and left, "right": lamp and not left, "torque": torque if left else -torque,
             "pressed": abs(torque) > 250 if pressed is None else pressed, "lbsd": bit if left else other_bit, "rbsd": other_bit if left else bit}
    if objects is not None:
      kw["corner"] = corner(*((x, y if left else -y, v) for x, v in objects))
    return self.car.step(n, **state, **kw)

  def running(self, frames=12):
    assert self.step(2) == STARTING
    assert self.step(frames, prob=.9) == STARTING
    return self

  def cancelled(self):
    assert self.step(COUNTER_PUSH_FRAMES, torque=-400., prob=.9) == OFF
    return self

  @property
  def told(self):
    return self.car.dh.hold_lane(self.car.now)


@SIDES
@pytest.mark.parametrize("push", [900., 0.], ids=["after a push", "alone"])
def test_a_rebound_does_not_end_a_running_change(left, push):
  c = Change(left).running()
  c.step(2, torque=push, prob=.9)
  assert c.step(COUNTER_PUSH_FRAMES - 1, torque=-880., prob=.9) == STARTING
  assert c.step(20, prob=.9) == STARTING


@SIDES
def test_nor_do_several_with_a_moment_between(left):
  c = Change(left).running()
  for _ in range(5):
    assert c.step(COUNTER_PUSH_FRAMES - 1, torque=-600., prob=.9) == STARTING
    assert c.step(1, torque=90., pressed=True, prob=.9) == STARTING


@SIDES
def test_a_held_push_ends_it_on_the_third_sample(left):
  c = Change(left).running()
  assert c.step(COUNTER_PUSH_FRAMES - 1, torque=-300., prob=.9) == STARTING
  assert c.step(1, torque=-300., prob=.9) == OFF and c.car.dh.desire == log.Desire.none
  assert c.step(40, prob=.9) == OFF  # the lamp is ignored until it goes off


@SIDES
def test_a_push_that_eases_off_while_held_still_counts(left):
  c = Change(left).running()
  c.step(1, torque=-1100., prob=.9)
  c.step(1, torque=-500., prob=.9)
  assert c.step(1, torque=-150., pressed=False, prob=.9) == OFF


@SIDES
def test_a_light_touch_does_not(left):
  c = Change(left).running()
  assert c.step(20, torque=-200., pressed=False, prob=.9) == STARTING
  assert c.step(20, torque=-90., pressed=True, prob=.9) == STARTING


@SIDES
def test_a_rebound_does_not_end_a_request(left):
  c = Change(left)
  assert c.step(3, bit=True) == PRE
  assert c.step(COUNTER_PUSH_FRAMES - 1, torque=-700., bit=True) == PRE
  assert c.step(5, bit=True) == PRE
  assert c.step(COUNTER_PUSH_FRAMES, torque=-300., bit=True) == OFF


@SIDES
def test_nothing_starts_during_a_counter_push(left):
  c = Change(left)
  assert c.step(1) == PRE
  assert c.step(1, torque=-300.) == PRE
  assert c.step(1) == STARTING


@pytest.mark.parametrize("gap_ms, ends", [(100, True), (10, False)])
def test_model_frames_at_another_pace(gap_ms, ends):
  c = Change(True).running()
  dh, now = c.car.dh, c.car.now
  for _ in range(COUNTER_PUSH_FRAMES):
    now += gap_ms * 1_000_000
    state = cs(v=V, left=True, pressed=True, torque=-300.)
    dh.before_inference(state, None, now, radar=radar(), corner=corner())
    dh.update(state, True, .9, lane_model(), now_ns=now, radar=radar(), corner=corner())
  assert (dh.lane_change_state == OFF) == ends


def test_two_samples_around_a_skipped_frame_are_not_enough():
  c = Change(True).running()
  c.step(1, torque=-600., prob=.9)
  c.car.now += FRAME
  assert c.step(1, torque=-600., prob=.9) == STARTING


@SIDES
def test_after_a_cancel_the_side_is_checked_until_the_model_is_done(left):
  c = Change(left).running().cancelled()
  c.step(30, prob=.9)
  assert not c.told
  c.step(1, prob=.9, bit=True)
  assert c.told
  c.step(45, prob=.9, bit=True)
  assert not c.told  # said once, as for a change withdrawn while it runs


@SIDES
def test_the_lever_the_other_way_is_a_cancel_too(left):
  c = Change(left).running()
  assert c.car.step(1, left=not left, right=left, prob=.9) == OFF
  c.step(5, lamp=False, prob=.9)
  assert not c.told
  c.step(1, lamp=False, prob=.9, bit=True)
  assert c.told


@SIDES
@pytest.mark.parametrize("over", ["model done", "other side", "steering off", "not finite"])
def test_when_nothing_is_said(left, over):
  c = Change(left).running().cancelled()
  if over == "steering off":
    c.car.now += FRAME
    c.car.dh.update(cs(v=V), False, .9, lane_model(), now_ns=c.car.now, radar=radar(), corner=corner())
  elif over != "other side":
    c.step(1, lamp=False, prob=.01 if over == "model done" else float("nan"))
  c.step(20, lamp=False, prob=.9, bit=over != "other side", other_bit=over == "other side")
  assert not c.told


@SIDES
def test_objects_count_in_the_first_half_second_only(left):
  # as in laneChangeStarting: later the radar also has cars that the crossing itself brings near
  early = Change(left).running(2).cancelled()
  early.step(1, prob=.9, objects=[(0., 0.)])
  assert early.told
  late = Change(left).running(12).cancelled()
  late.step(5, prob=.9, objects=[(0., 0.)])
  assert not late.told


@SIDES
def test_a_change_that_ended_by_itself_is_over(left):
  c = Change(left).running(20)
  c.step(1, lamp=False, prob=0.)
  assert c.car.dh.lane_change_state == OFF
  c.step(5, lamp=False, prob=.9, bit=True)
  assert not c.told


def no_lane_beside(left):
  model = lane_model()
  k = 0 if left else 3
  line = model.laneLines[1 if left else 2].y[0] + (-.5 if left else .5)
  model.laneLines[k].y = [line] * len(model.laneLines[k].y)
  model.roadEdges[0 if left else 1].y = [line] * len(model.roadEdges[0].y)
  return model


REBOUNDS = pytest.mark.parametrize("torques", [(-600.,), (-600., -400.), (-40.,)], ids=["one sample", "two samples", "only its end seen"])


@SIDES
@REBOUNDS
def test_a_rebound_from_a_push_against_the_next_change_is_no_consent(left, torques):
  c = Change(left).running(20)
  assert c.step(31) == PRE  # done, the lamp still on: the next lane needs torque
  for t in torques:
    assert c.step(1, torque=t, pressed=True) == PRE
  for t in (180., 600., 180.):
    assert c.step(1, torque=t, pressed=True) == PRE
  assert c.step(1) == PRE and c.step(1, torque=600.) == PRE  # one sample below the limit is not letting go
  assert c.step(10) == PRE
  assert c.step(1, torque=300.) == STARTING  # a new push after the hands let go


@SIDES
def test_nor_is_the_same_press_however_long(left):
  c = Change(left).running(20)
  assert c.step(31) == PRE
  c.step(1, torque=-600.)
  assert c.step(30, torque=300., pressed=True) == PRE


@SIDES
@REBOUNDS
def test_nor_where_there_is_no_lane(left, torques):
  c, model = Change(left), no_lane_beside(left)
  assert c.step(12, m=model) == PRE
  for t in (*torques, 180., 600., 180.):
    assert c.step(1, torque=t, pressed=True, m=model) == PRE
  assert c.step(20, m=model) == PRE


@SIDES
def test_nor_from_a_push_before_the_request(left):
  c, model = Change(left), no_lane_beside(left)
  c.step(3, torque=-600., lamp=False, m=model)
  assert c.step(1, torque=180., pressed=True, m=model) == PRE
  assert c.step(3, torque=180., pressed=True, m=model) == PRE


@SIDES
def test_nor_after_a_blind_spot_wait(left):
  c = Change(left)
  c.step(12, bit=True)
  assert c.step(100) == PRE  # the neighbour only stopped being seen, so the driver has to push
  for t in (-600., 180., 600.):
    assert c.step(1, torque=t, pressed=True) == PRE
  assert c.step(1) == PRE and c.step(1, torque=600.) == PRE  # one sample below the limit is not letting go
  assert c.step(10) == PRE
  assert c.step(1, torque=300.) == STARTING


@SIDES
def test_nor_if_the_model_skipped_the_frame_of_the_push(left):
  c = Change(left)
  car = c.car
  c.step(12, bit=True)
  assert c.step(100) == PRE
  car.now += FRAME
  car.dh.before_inference(cs(v=V, left=left, right=not left, torque=-600. if left else 600., pressed=True), None, car.now, radar=radar(), corner=corner())
  assert c.step(1, torque=600.) == PRE


@SIDES
def test_nor_does_it_take_the_lane_before_a_guided_turn(left):
  c = Change(left)
  car = c.car
  assert c.step(1) == PRE
  assert c.step(1, torque=-600.) == PRE
  assert c.step(1, torque=180., pressed=True) == STARTING  # by the lever, the model has not taken it yet
  car.now += FRAME
  state = cs(v=V, left=left, right=not left, torque=180. if left else -180., pressed=True)
  navi = SimpleNamespace(enabled=True, error="", guidance=SimpleNamespace(valid=True, state=1), ts=car.now,
                         nextTurn=SimpleNamespace(valid=True, direction="left" if left else "right", distance=100.))
  car.dh.before_inference(state, None, car.now, radar=radar(), corner=corner(), navi=navi)
  assert car.dh.lane_change_state == OFF and car.dh.desire == log.Desire.none
