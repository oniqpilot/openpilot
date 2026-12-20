from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from openpilot.common.params import Params
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM, RoadSpeedLimit, read_offset_kph


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path))


IONIQ_9 = NS(carFingerprint="HYUNDAI_IONIQ_9", openpilotLongitudinalControl=True)


@pytest.mark.parametrize(("set_kph", "limit_kph", "offset_kph", "expected"), [
  (90, 50, 7, 57), (55, 50, 7, 55), (90, None, -30, 90), (90, 50, -5, 45),
  (90, 30, -30, 10), (8, 30, -30, 8),
  (90, 8, 0, 8), (90, 8, -30, 8), (90, 8, 5, 13),
])
def test_cap_respects_road_allowance_and_set_speed(set_kph, limit_kph, offset_kph, expected):
  cap = RoadSpeedLimit(Mock(update=lambda: limit_kph), offset_kph=offset_kph)
  assert cap.cap(set_kph) == expected


@pytest.mark.parametrize("raw", [None, b"", b"n/a", b"2.5", b"-31", b"31"])
def test_missing_or_invalid_offset_defaults_to_zero(params, raw):
  if raw is not None:
    Path(params.get_param_path(OFFSET_PARAM)).write_bytes(raw)
  assert read_offset_kph(params) == 0


@pytest.mark.parametrize("offset", [-30, -5, 0, 30])
def test_default_on_with_zero_offset_and_saved_integer(params, offset):
  assert RoadSpeedLimit.create(IONIQ_9, params).offset_kph == 0
  params.put(OFFSET_PARAM, offset, block=True)
  assert RoadSpeedLimit.create(IONIQ_9, params).offset_kph == offset


def test_off_bypasses_road_cap_and_retains_offset(params):
  params.put(OFFSET_PARAM, 7, block=True)
  params.put_bool(FOLLOW_PARAM, False, block=True)
  assert RoadSpeedLimit.create(IONIQ_9, params) is None
  params.put_bool(FOLLOW_PARAM, True, block=True)
  assert RoadSpeedLimit.create(IONIQ_9, params).offset_kph == 7


@pytest.mark.parametrize(("car", "openpilot_long"), [("other", True), ("HYUNDAI_IONIQ_9", False)])
def test_road_cap_is_only_for_ioniq_9_openpilot_longitudinal(params, car, openpilot_long):
  assert RoadSpeedLimit.create(NS(carFingerprint=car, openpilotLongitudinalControl=openpilot_long), params) is None
