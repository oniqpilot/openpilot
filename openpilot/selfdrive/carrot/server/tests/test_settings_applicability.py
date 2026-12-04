"""Vehicle-specific rows are absent from the web catalog without touching saved values."""
import copy
import json
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.carrot.server.services.settings import (
  build_menu_categories,
  current_settings_applicability,
  filter_settings_catalog_for_brand,
  group_index,
)

CATALOG = Path(__file__).resolve().parents[3] / "carrot_settings.json"
TESLA_ROWS = {"TeslaAutoSpeedLimit", "TeslaAutoTurnSignals", "TeslaCanTrafficStop",
              "TeslaManualLaneSignals", "TeslaModelDesireSignals", "TeslaModelPathSignals"}


def filtered_catalog(context):
  source = json.loads(CATALOG.read_text())
  original = copy.deepcopy(source)
  groups, by_name, group_list = group_index(source)
  menu = build_menu_categories(source, by_name)
  filtered, counts, categories, hidden = filter_settings_catalog_for_brand(
    groups, group_list, menu, context.get("brand", ""), applicability=context,
  )
  assert source == original
  names = {item["name"] for items in filtered.values() for item in items}
  menu_names = {name for category in categories for group in category["groups"]
                for section in group["sections"] for name in section["items"]}
  assert not names & hidden and not menu_names & hidden
  assert all(group["count"] for group in counts)
  assert all(category["groups"] for category in categories)
  return names, categories


@pytest.mark.parametrize(("selected", "powertrain", "hybrid_visible"), [
  ("Hyundai Ioniq 9", "ev", False),
  ("Hyundai Ioniq Hybrid 2020-22", "hybrid", True),
])
def test_selected_hyundai_platform_filters_tesla_and_hybrid_rows(selected, powertrain, hybrid_visible):
  params = Params()
  params.put("CarSelected3", selected)
  params.put_bool("TeslaAutoTurnSignals", True)
  context = current_settings_applicability(params, device_type="mici")
  assert context["brand"] == "hyundai" and context["powertrain"] == powertrain
  names, categories = filtered_catalog(context)
  assert not names & TESLA_ROWS
  assert ("CruiseEcoControl" in names) is hybrid_visible
  assert "ShowTpms" not in names
  assert not any(group["id"] == "TESLA" for category in categories for group in category["groups"])
  assert params.get_bool("TeslaAutoTurnSignals"), "catalog visibility must preserve a stored non-default value"


def test_selected_tesla_keeps_tesla_rows_and_excludes_hybrid_control():
  names, _ = filtered_catalog({"brand": "tesla", "powertrain": "ev", "device": "tici"})
  assert TESLA_ROWS <= names
  assert "CruiseEcoControl" not in names
  assert "ShowTpms" in names


def test_unidentified_vehicle_keeps_vehicle_rows_until_facts_are_known():
  names, _ = filtered_catalog({})
  assert TESLA_ROWS <= names
  assert "CruiseEcoControl" in names and "ShowTpms" in names


def test_fingerprinted_flags_provide_context_when_no_car_is_selected():
  from openpilot.cereal import car
  from opendbc.car.hyundai.values import HyundaiFlags

  params = Params()
  cp = car.CarParams.new_message(brand="hyundai", carFingerprint="HYUNDAI_IONIQ_9", flags=int(HyundaiFlags.EV))
  params.put("CarParamsPersistent", cp.to_bytes())
  context = current_settings_applicability(params)
  assert context["brand"] == "hyundai" and context["powertrain"] == "ev"


def test_empty_vehicle_groups_and_categories_are_omitted():
  item = {"name": "TeslaOnly", "applicability": {"brands": ["tesla"]}}
  groups = {"tesla": [item]}
  group_list = [{"group": "tesla", "count": 1}]
  menu = [{"id": "driving", "groups": [{"id": "tesla", "count": 1,
                                      "sections": [{"items": ["TeslaOnly"]}]}]}]
  filtered, counts, categories, hidden = filter_settings_catalog_for_brand(
    groups, group_list, menu, "hyundai", applicability={"brand": "hyundai"},
  )
  assert filtered == {"tesla": []} and counts == [] and categories == []
  assert hidden == {"TeslaOnly"}


def test_web_snapshot_excludes_nonapplicable_search_and_favorite_rows(monkeypatch):
  from openpilot.selfdrive.carrot.server.features import settings as feature

  params = Params()
  params.put("CarSelected3", "Hyundai Ioniq 9")
  monkeypatch.setattr(feature, "current_settings_applicability",
                      lambda: current_settings_applicability(params, device_type="mici"))
  monkeypatch.setattr(feature, "current_vehicle_settings_context", lambda: ("hyundai", False))
  monkeypatch.setattr(feature, "get_ssh_key_status", dict)
  monkeypatch.setattr(feature, "get_device_setting_values", lambda _: {})
  monkeypatch.setattr(feature, "get_device_setting_group_names", list)
  monkeypatch.setattr(feature, "get_device_network_snapshot", dict)
  monkeypatch.setattr(feature, "observe_param_values", lambda _: None)
  monkeypatch.setattr(feature, "read_setting_favorites", lambda: {"favorites": ["TeslaAutoTurnSignals", "CruiseEcoControl", "AlwaysLateral"]})
  monkeypatch.setattr(feature, "read_setting_profiles", lambda: {"profiles": []})
  monkeypatch.setattr(feature, "read_popular_values_memory", dict)
  monkeypatch.setattr(feature, "read_setting_unit_index", dict)
  snapshot = feature._settings_snapshot_payload()
  names = {item["name"] for items in snapshot["settings"]["items_by_group"].values() for item in items}
  assert not names & TESLA_ROWS
  assert "CruiseEcoControl" not in names and "ShowTpms" not in names
  assert not snapshot["values"].keys() & TESLA_ROWS
  assert snapshot["favorites"] == ["AlwaysLateral"]
