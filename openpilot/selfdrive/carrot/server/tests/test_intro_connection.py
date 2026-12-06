import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

# Import only the relevant HTTP routes on hosts without native messaging.
package = "openpilot.selfdrive.carrot.server.features"
namespace = ModuleType(package)
namespace.__path__ = [str(Path(__file__).resolve().parents[1] / "features")]
with pytest.MonkeyPatch.context() as patch:
  patch.setitem(sys.modules, package, namespace)
  routes = importlib.import_module(package + ".intro.routes")

IONIQ9_ADAS = {
  "HyundaiCameraSCC": 1,
  "CanfdHDA2": 1,
  "SpeedFromPCM": 0,
  "EnableRadarTracks": 0,
}
GENERIC_ADAS = {
  "HyundaiCameraSCC": 1,
  "SpeedFromPCM": 0,
  "DriverMonitoringMode": 0,
  "EnableRadarTracks": 0,
  "EnableCornerRadar": 1,
  "AutoCruiseControl": 1,
  "AutoEngage": 2,
}


@pytest.fixture(scope="module")
def definitions():
  path = Path(__file__).resolve().parents[3] / "carrot_settings.json"
  return {item["name"]: item for item in json.loads(path.read_text())["params"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(("car", "name", "resolved", "expected"), [
  ("Hyundai Ioniq 9", "radar_long", "ioniq9_adas", IONIQ9_ADAS),
  ("Hyundai Ioniq 5 (with HDA II) 2022-24", "radar_long", "radar_long", GENERIC_ADAS),
  ("Hyundai Ioniq 9", "stock", "stock", {
    **GENERIC_ADAS, "HyundaiCameraSCC": 0, "SpeedFromPCM": 2, "EnableCornerRadar": 0, "AutoCruiseControl": 0,
  }),
  ("Hyundai Ioniq 9", "camera_long", None, {}),
  ("Hyundai Ioniq 5 (with HDA II) 2022-24", "ioniq9_adas", None, {}),
])
async def test_apply_preset_uses_stored_car_and_clamps_to_catalog(monkeypatch, definitions, car, name, resolved, expected):
  writes = {}

  def write(param, value, definition):
    assert definition is definitions[param]
    assert definition["min"] <= value <= definition["max"]
    writes[param] = value

  monkeypatch.setattr(routes, "HAS_PARAMS", True)
  monkeypatch.setattr(routes, "get_param_value", lambda *args: car)
  monkeypatch.setattr(routes, "get_settings_cached", lambda: ({}, {}, definitions, []))
  monkeypatch.setattr(routes, "set_param_value", write)

  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/intro/apply_preset", json={"preset": name})
    result = await response.json()
    assert response.status == (200 if resolved else 400)
  if resolved:
    assert result == {"ok": True, "preset": resolved, "applied": expected, "failed": {}}
  else:
    assert result["ok"] is False
  assert writes == expected
