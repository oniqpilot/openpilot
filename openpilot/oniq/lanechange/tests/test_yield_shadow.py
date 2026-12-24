from types import SimpleNamespace as NS

import pytest

from openpilot.oniq.lanechange.yield_shadow import YieldShadow


def step(shadow, *, now=1, left=True, right=False, bsm=True, speed=20., state="preLaneChange", direction="left",
         cancel=0, active=True, behind=None):
  cs = NS(leftBlinker=left, rightBlinker=right, leftBlindspot=bsm, rightBlindspot=False, vEgo=speed)
  model = NS(meta=NS(laneChangeState=state, laneChangeDirection=direction, desireState=[]))
  lever = NS(sampleNs=now, cancelLeftNs=cancel, cancelRightNs=0)
  return list(shadow.step(now, cs, NS(latActive=active), model, lever, behind, 20 / 3.6))


def test_occupied_alongside_projection_without_rear_range():
  shadow = YieldShadow()
  row, = step(shadow)
  assert row["would_yield"] and row["target_bsm"]
  assert row["target_accel_mps2"] == -0.5
  assert row["projection_s"] == 4
  assert row["projected_ego_travel_m"] == 76
  assert row["projected_dropback_m"] == 4
  assert not row["rear_range_present"]
  assert not step(shadow, now=2)


@pytest.mark.parametrize(("kwargs", "reason"), [
  ({"bsm": False}, "target_bsm_clear"),
  ({"speed": 5.}, "below_min_speed"),
  ({"state": "off"}, "not_target_pre"),
  ({"direction": "right"}, "not_target_pre"),
  ({"active": False}, "lateral_inactive"),
  ({"speed": 20 / 3.6}, "no_speed_headroom"),
])
def test_no_yield(kwargs, reason):
  row, = step(YieldShadow(), **kwargs)
  assert row["reason"] == reason
  assert not row["would_yield"] and row["target_accel_mps2"] is None


def test_stays_above_minimum_and_logs_range_as_evidence():
  behind = NS(left=NS(d=-2.5), right=None)
  row, = step(YieldShadow(), speed=6, behind=behind)
  assert row["rear_range_present"] and row["rear_zone_d_rel_m"] == -2.5
  assert 6 + row["target_accel_mps2"] * row["projection_s"] == pytest.approx(20 / 3.6)


@pytest.mark.parametrize(("kwargs", "reason"), [
  ({"left": False}, "lamp_cancel"),
  ({"cancel": 2}, "lever_cancel"),
  ({"state": "off"}, "left_pre_without_start"),
  ({"state": "laneChangeStarting"}, "lane_change_started"),
])
def test_close_and_do_not_rearm_held_lamp(kwargs, reason):
  shadow = YieldShadow()
  first, = step(shadow)
  end, = step(shadow, now=3, **kwargs)
  assert end["phase"] == "end" and end["request_ns"] == first["request_ns"]
  assert end["reason"] == reason and not end["would_yield"]
  if reason != "lamp_cancel":
    assert not step(shadow, now=4)
  assert not step(shadow, now=5, left=False)
  next_request, = step(shadow, now=6)
  assert next_request["request_ns"] == 6


def test_clear_after_occupied_is_same_request():
  shadow = YieldShadow()
  start, = step(shadow)
  update, = step(shadow, now=2, bsm=False)
  assert update["phase"] == "update" and start["request_ns"] == update["request_ns"]
  assert not update["would_yield"]


def test_cancel_on_first_observed_lamp_frame():
  shadow = YieldShadow()
  row, = step(shadow, now=20, cancel=19)
  assert row["reason"] == "lever_cancel" and not row["would_yield"]
  assert not step(shadow, now=21, cancel=19)


def test_prior_cancel_does_not_block_a_new_request():
  row, = step(YieldShadow(), now=1_000_000_000, cancel=1)
  assert row["would_yield"]


def test_late_rear_range_updates_occupied_judgment():
  shadow = YieldShadow()
  row, = step(shadow)
  assert row["would_yield"] and not row["rear_range_present"]
  row, = step(shadow, now=2, behind=NS(left=NS(d=-4.), right=None))
  assert row["phase"] == "update"
  assert row["would_yield"] and row["rear_range_present"] and row["rear_zone_d_rel_m"] == -4.
  assert not step(shadow, now=3, behind=NS(left=NS(d=-5.), right=None))
