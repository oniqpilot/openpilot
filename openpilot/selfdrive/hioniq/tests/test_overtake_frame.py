"""The overtake state reaches the phone through the vendored bridge, read from this repo's real cereal."""
import json

import pytest

from openpilot.cereal import car, log, messaging
from openpilot.selfdrive.hioniq.hioniq_bridge.frame import LatestMessages, build_frame


def _frame(state, reason="none", direction="none"):
  model = messaging.new_message("modelV2")
  meta = model.modelV2.meta
  meta.overtakeState = state
  meta.overtakeReason = reason
  meta.laneChangeDirection = direction
  latest = LatestMessages(carState=car.CarState.new_message().as_reader(), modelV2=model.modelV2.as_reader())
  return json.loads(build_frame(0.0, latest).to_json())


@pytest.mark.parametrize(("state", "reason", "direction", "expected"), [
  ("off", "none", "none", None),
  ("watch", "none", "none", None),
  ("armed", "none", "none", None),
  ("signal", "none", "left", {"state": "signal", "direction": "left"}),
  ("changing", "none", "left", {"state": "changing", "direction": "left"}),
  ("passing", "none", "none", {"state": "passing"}),
  ("passing", "none", "right", {"state": "passing", "direction": "right"}),
  ("cancelled", "torqueSignal", "left", {"state": "cancelled", "reason": "torqueSignal", "direction": "left"}),
  ("aborted", "timeout", "none", {"state": "aborted", "reason": "timeout"}),
])
def test_overtake_state_reaches_the_frame(state, reason, direction, expected):
  assert _frame(state, reason, direction).get("overtake") == expected


def test_every_shown_state_name_exists_in_cereal():
  # The bridge reads by name: a renamed enumerant would silently drop the field, so pin the names here.
  from openpilot.selfdrive.hioniq.hioniq_bridge.frame import OVERTAKE_SHOWN_STATES
  assert OVERTAKE_SHOWN_STATES <= set(log.OvertakeState.schema.enumerants)
