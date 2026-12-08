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


def test_disable_always_and_no_unlock_without_a_car(memory):
  service.set_param_value("OvertakeAssistHighway", 0)
  assert memory["OvertakeAssistHighway"] == "0"
  memory["OvertakeKickVerified"] = "1"  # the raw flag alone never unlocks: the grant must name the current car
  with pytest.raises(ValueError):
    service.set_param_value("OvertakeAssistHighway", 1)
  # The positive path through ticket 1's real grant writer is in test_overtake_kick_grant.py.


def test_setting_is_a_default_off_high_risk_toggle_in_the_lane_change_menu():
  catalog = json.loads((Path(service.__file__).parents[3] / "carrot_settings.json").read_text(encoding="utf-8"))
  entry = next(p for p in catalog["params"] if p["name"] == "OvertakeAssistHighway")
  assert entry["default"] == 0 and entry["control"] == "toggle" and entry["risk"] == "high"
  assert "운전대를 반대로 돌려 취소" in entry["descr"]
  menus = json.dumps(catalog["menu"], ensure_ascii=False)
  assert "OvertakeAssistHighway" in menus


# --- OvertakeKickVerified is written only by the Kick lamp test result, never by a web/backup path.

LOCK = "OvertakeKickVerified"
PACKAGE = "openpilot.selfdrive.carrot.server.features"
FEATURES = Path(__file__).resolve().parents[1] / "features"


def _param_routes():
  import importlib
  import sys
  import types
  namespace = types.ModuleType(PACKAGE)
  namespace.__path__ = [str(FEATURES)]
  before = set(sys.modules)
  with pytest.MonkeyPatch.context() as patch:
    patch.setitem(sys.modules, PACKAGE, namespace)
    module = importlib.import_module(f"{PACKAGE}.params")
  for name in set(sys.modules) - before:
    if name.startswith(PACKAGE + "."):
      del sys.modules[name]
  return module


@pytest.fixture
def real_params():
  from openpilot.common.params import Params
  params = Params()
  params.put_bool(LOCK, False)
  params.put_bool("OvertakeAssistHighway", False)
  yield params
  params.put_bool(LOCK, False)
  params.put_bool("OvertakeAssistHighway", False)


@pytest.mark.asyncio
async def test_no_web_endpoint_can_set_the_kick_verification(real_params, monkeypatch):
  from aiohttp import FormData, web
  from aiohttp.test_utils import TestClient, TestServer
  routes = _param_routes()
  monkeypatch.setattr(routes, "append_param_change", lambda *a, **k: None)
  monkeypatch.setattr(routes, "is_drive_engaged", lambda request: False)
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    resp = await client.post("/api/param_set", json={"name": LOCK, "value": 1})
    assert resp.status == 403
    await client.post("/api/params_restore_json", json={"values": {LOCK: "1", "OvertakeAssistHighway": "1"}})
    form = FormData()
    form.add_field("file", json.dumps({LOCK: "1", "OvertakeAssistHighway": "1"}).encode(), filename="b.json")
    await client.post("/api/params_restore", data=form)
    resp = await client.post("/api/param_set", json={"name": "OvertakeAssistHighway", "value": 1})
    assert resp.status != 200 or (await resp.json())["ok"] is False
  assert real_params.get_bool(LOCK) is False
  assert real_params.get_bool("OvertakeAssistHighway") is False


def test_no_service_path_can_set_the_kick_verification(real_params):
  with pytest.raises(ValueError):
    service.set_param_value(LOCK, 1)
  service.restore_param_values_from_backup({LOCK: "1"})
  service.restore_param_values_validated({LOCK: "1"})
  assert real_params.get_bool(LOCK) is False
  assert all(not e["apply"] for e in service.preview_param_restore_values({LOCK: "1"})["entries"] if e["key"] == LOCK)
  assert LOCK not in service.filter_param_backup_values({LOCK: "1"})
  real_params.put_bool(LOCK, True)
  assert LOCK not in service.get_all_param_values_for_backup()
