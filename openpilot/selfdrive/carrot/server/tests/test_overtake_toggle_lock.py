"""OvertakeAssistHighway can be switched on from the web only after OvertakeKickVerified (design §8)."""
import json
from pathlib import Path

import pytest

from openpilot.selfdrive.carrot.server.services import params as service


@pytest.fixture
def memory(monkeypatch):
  store = {}
  monkeypatch.setattr(service, "HAS_PARAMS", False)
  monkeypatch.setattr(service, "_mem_store", store)
  return store


@pytest.mark.parametrize("value", [1, "1", True, "on"])
def test_enable_is_refused_until_the_kick_test_passed(memory, value):
  with pytest.raises(ValueError):
    service.set_param_value("OvertakeAssistHighway", value)
  assert "OvertakeAssistHighway" not in memory


def test_enable_after_verification_and_disable_always(memory):
  service.set_param_value("OvertakeAssistHighway", 0)
  assert memory["OvertakeAssistHighway"] == "0"
  memory["OvertakeKickVerified"] = "1"
  service.set_param_value("OvertakeAssistHighway", 1)
  assert memory["OvertakeAssistHighway"] == "1"


def test_setting_is_a_default_off_high_risk_toggle_in_the_lane_change_menu():
  catalog = json.loads((Path(service.__file__).parents[3] / "carrot_settings.json").read_text(encoding="utf-8"))
  entry = next(p for p in catalog["params"] if p["name"] == "OvertakeAssistHighway")
  assert entry["default"] == 0 and entry["control"] == "toggle" and entry["risk"] == "high"
  assert "운전대를 반대로 돌려 취소" in entry["descr"]
  menus = json.dumps(catalog["menu"], ensure_ascii=False)
  assert "OvertakeAssistHighway" in menus
