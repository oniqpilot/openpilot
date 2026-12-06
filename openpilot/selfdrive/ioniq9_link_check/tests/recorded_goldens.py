"""Raw stock-route goldens. Set IONIQ9_GOLDEN_DIR to the local rlog fixture directory.

These files are deliberately external to the repository. Missing inputs are errors
when this explicitly selected suite runs, so recorded evidence cannot silently skip.
"""
import os
from pathlib import Path

import pytest

from openpilot.selfdrive.ioniq9_link_check.tests.replay import replay_window
from openpilot.selfdrive.ioniq9_link_check.rules import evaluate


@pytest.fixture(scope="module", params=[10, 20, 30, 40, 50])
def stock(request):
  folder = Path(os.environ["IONIQ9_GOLDEN_DIR"])
  return request.param, replay_window(folder / f"seg{request.param}.rlog.zst")


def test_stock_scc_is_exclusively_on_bus_one(stock):
  _, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["evidence"]["sccControlBuses"] == [1]


def test_stock_corner_family_distinguishes_first_address_from_complete_group(stock):
  _, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["evidence"]["corner235ByBus"] == {"0": 0, "1": 1, "2": 20}


def test_stock_front_family_has_all_32_addresses_on_bus_zero(stock):
  _, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["evidence"]["front3a5ByBus"] == {"0": 32, "1": 0, "2": 0}


def test_stock_ccnc_inputs_are_on_bus_one(stock):
  _, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["evidence"]["ccnc161Buses"] == result["evidence"]["ccnc162Buses"] == [1]


def test_stock_park_is_reported_only_in_segment_50(stock):
  segment, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["capture"]["motion"] == ("parked" if segment == 50 else "moving")


def test_stock_adas_selection_never_proposes_setting_actions(stock):
  _, observations = stock
  result = evaluate(observations, {"selectedConnection": "adas"}, 0, "golden")
  assert all(finding.get("recommended") is None for finding in result["findings"])


def test_stock_legacy_address_overlap_does_not_establish_legacy_scc(stock):
  _, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["evidence"]["legacySccBuses"] == {"0x420": [], "0x421": [1], "0x50a": [], "0x389": []}


def test_stock_full_health_retains_warning_hidden_by_busoff_only_check(stock):
  _, observations = stock
  result = evaluate(observations, {}, 0, "golden")
  assert result["health"]["status"] == "incomplete"
  assert observations["replayHealthFacts"] == {"busOff": False, "heartbeatLost": False,
                                              "warningBuses": {1}, "faults": {"interruptRateCan2"}}


def test_stock_health_warning_takes_priority_over_connection_mismatch(stock):
  _, observations = stock
  result = evaluate(observations, {"selectedConnection": "adas", "recognition": "recognized"}, 0, "golden")
  assert result["status"] == "incomplete"
  assert "insufficient_capture" in [finding["code"] for finding in result["findings"]]
