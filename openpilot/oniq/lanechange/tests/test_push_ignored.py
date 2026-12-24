"""The screen asks the driver to steer only while that would start the change (oniqLaneGate.pushIgnored)."""
from copy import deepcopy

from openpilot.oniq.lanechange.tests.test_counter_push import SIDES, Change, no_lane_beside
from openpilot.oniq.lanechange.tests.test_lever import PRE, STARTING
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_SPEED_MIN

import pytest

SLOW, FAST = LANE_CHANGE_SPEED_MIN - .3, LANE_CHANGE_SPEED_MIN + .3


def push_starts(c, **kw):
  c = deepcopy(c)
  return any(c.step(1, torque=300., **kw) == STARTING for _ in range(4))


@SIDES
@pytest.mark.parametrize("v", [SLOW, FAST], ids=["slow", "fast"])
@pytest.mark.parametrize("lane", [True, False], ids=["lane", "no lane"])
@pytest.mark.parametrize("waited", [True, False], ids=["waited", "clear"])
def test_says_what_a_push_does(left, v, lane, waited):
  c, kw = Change(left), {"v": v}
  if not lane:
    kw["m"] = no_lane_beside(left)
  c.step(12, bit=waited, **kw)
  c.step(100 if waited else 1, **kw)
  if c.car.dh.lane_change_state != PRE:
    assert lane and not waited  # it went by itself
    return
  assert c.car.why(left) is None
  assert c.car.dh.push_ignored != push_starts(c, **kw)


@SIDES
def test_says_nothing_after_the_request(left):
  c = Change(left)
  c.step(3, v=SLOW, m=no_lane_beside(left))
  assert c.car.dh.push_ignored
  c.step(1, v=SLOW, lamp=False)
  assert not c.car.dh.push_ignored
