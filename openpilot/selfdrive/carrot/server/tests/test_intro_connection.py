import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from opendbc.car import selected_car

from openpilot.selfdrive.hioniq_setup import cars

# Import only the relevant HTTP routes on hosts without native messaging.
package = "openpilot.selfdrive.carrot.server.features"
namespace = ModuleType(package)
namespace.__path__ = [str(Path(__file__).resolve().parents[1] / "features")]
with pytest.MonkeyPatch.context() as patch:
  patch.setitem(sys.modules, package, namespace)
  routes = importlib.import_module(package + ".intro.routes")
  state = importlib.import_module(package + ".intro.state")
  params_api = importlib.import_module(package + ".params")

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


@pytest.fixture
def store(monkeypatch, definitions, tmp_path):
  class Store:
    def __init__(self):
      self.values = {}
      self.writes = []
      self.failure = lambda *_: False

    def get(self, key):
      value = self.values.get(key)
      return None if value == "" else value

    def get_param_path(self, key):
      return str(tmp_path / key)

    def remove(self, key):
      self.values.pop(key, None)
      (tmp_path / key).unlink(missing_ok=True)

    def write(self, params, key, value, p):
      assert params is self
      assert p is definitions.get(key)
      self.writes.append(key)
      if not self.failure(key, value):
        self.values[key] = value

  fake = Store()
  monkeypatch.setattr(state, "CARROT_STATE_DIR", str(tmp_path / "intro-state"))
  monkeypatch.setattr(state, "CARROT_INTRO_STATE_PATH", str(tmp_path / "intro-state" / "intro.json"))
  monkeypatch.setattr(routes, "HAS_PARAMS", True)
  monkeypatch.setattr(routes, "Params", lambda: fake)
  monkeypatch.setattr(selected_car, "get_selected_car_platform", lambda car: cars.IONIQ9_PLATFORM if car == cars.IONIQ9 else None)
  monkeypatch.setattr(routes, "get_settings_cached", lambda: ({}, {}, definitions, []))
  monkeypatch.setattr(routes, "put_typed", fake.write)
  monkeypatch.setattr(routes, "append_param_change", lambda *args, **kwargs: None)
  return fake


async def apply(**payload):
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/intro/apply_preset", json=payload)
    return response.status, await response.json()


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
async def test_apply_preset_uses_stored_car_and_validates_catalog(store, car, name, resolved, expected):
  store.values = {"CarSelected3": car}
  status, result = await apply(preset=name)
  assert status == (200 if resolved else 400)
  if resolved:
    offer = {"offerLinkCheck": True} if resolved == "ioniq9_adas" else {}
    assert result == {"ok": True, "preset": resolved, "applied": expected, "failed": {}, **offer}
  else:
    assert result["ok"] is False
  method = {cars.CONNECTION_METHOD_PARAM: cars.connection_method_for_preset(resolved)} if resolved and car == cars.IONIQ9 else {}
  assert store.values == {"CarSelected3": car, **expected, **method}


@pytest.mark.asyncio
async def test_selection_writes_requested_car_after_preset(store):
  store.values = {"CarSelected3": "MOCK"}
  status, result = await apply(car="Hyundai Ioniq 9", preset="radar_long", hda=0)
  assert status == 200
  assert result["applied"] == IONIQ9_ADAS
  assert store.values == {"CarSelected3": "Hyundai Ioniq 9", **IONIQ9_ADAS, cars.CONNECTION_METHOD_PARAM: "adas"}
  assert store.writes == [*IONIQ9_ADAS, cars.CONNECTION_METHOD_PARAM, "CarSelected3"]


@pytest.fixture
def empty_car_file(store):
  path = Path(store.get_param_path("CarSelected3"))
  path.touch()
  store.values["CarSelected3"] = ""
  assert store.get("CarSelected3") is None
  return path


@pytest.mark.asyncio
async def test_selection_replaces_empty_native_car_value_when_parked(store, empty_car_file):
  status, result = await apply(car=cars.IONIQ9, preset="radar_long")
  assert status == 200
  assert result["applied"] == IONIQ9_ADAS
  assert store.values == {"CarSelected3": cars.IONIQ9, **IONIQ9_ADAS, cars.CONNECTION_METHOD_PARAM: "adas"}


@pytest.mark.asyncio
async def test_failed_car_write_rolls_back_empty_native_car_value_as_absent(store, empty_car_file):
  def fail_after_car_write(key, value):
    if key == "CarSelected3":
      store.values[key] = value
      raise OSError("injected post-write failure")
    return False

  store.failure = fail_after_car_write
  status, _ = await apply(car=cars.IONIQ9, preset="radar_long")
  assert status == 500
  assert store.values == {}
  assert not empty_car_file.exists()


@pytest.mark.asyncio
async def test_ioniq9_selection_requires_resolvable_platform(monkeypatch, store):
  checked = []
  store.values = {"CarSelected3": "MOCK"}

  def unresolvable(car):
    checked.append(car)
    return None

  monkeypatch.setattr(selected_car, "get_selected_car_platform", unresolvable)
  status, _ = await apply(car=cars.IONIQ9, preset="radar_long")
  assert status == 400
  assert checked == [cars.IONIQ9]
  assert not store.writes
  assert store.values == {"CarSelected3": "MOCK"}


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_key", ["SpeedFromPCM", cars.CONNECTION_METHOD_PARAM, "CarSelected3"])
@pytest.mark.parametrize("silent", [False, True])
async def test_selection_rolls_back_existing_and_missing_values_on_write_failure(store, fail_key, silent):
  before = {"CarSelected3": "MOCK", "HyundaiCameraSCC": 0}
  store.values = dict(before)

  def failure(key, value):
    if key != fail_key:
      return False
    if silent:
      return True
    raise OSError("injected write failure")

  store.failure = failure
  status, result = await apply(car="Hyundai Ioniq 9", preset="radar_long")
  assert status == 500
  assert result["ok"] is False
  assert store.values == before


@pytest.mark.asyncio
async def test_preset_only_rolls_back_on_write_failure(store):
  before = {"CarSelected3": "Hyundai Ioniq 9", "HyundaiCameraSCC": 0, "CanfdHDA2": 0}
  store.values = dict(before)
  store.failure = lambda key, value: key == "CanfdHDA2"
  status, _ = await apply(preset="radar_long")
  assert status == 500
  assert store.values == before


@pytest.mark.asyncio
async def test_invalid_preset_value_writes_nothing(monkeypatch, store):
  monkeypatch.setattr(routes, "resolve_connection_preset", lambda *args, **kwargs: (
    "ioniq9_adas", {"HyundaiCameraSCC": 1, "CanfdHDA2": 4},
  ))
  status, _ = await apply(car="Hyundai Ioniq 9", preset="radar_long")
  assert status == 500
  assert not store.writes


@pytest.mark.asyncio
@pytest.mark.parametrize(("car", "preset"), [
  ("Hyundai Ioniq 5", "radar_long"),
  ("Hyundai Ioniq 9", "camera_long"),
  ("Hyundai Ioniq 9", "stock"),
])
async def test_rejected_selection_writes_nothing(store, car, preset):
  status, _ = await apply(car=car, preset=preset)
  assert status == 400
  assert not store.writes


@pytest.mark.asyncio
async def test_valid_selection_saves_with_ignition_on(store):
  store.values["IsOnroad"] = True
  status, _ = await apply(car="Hyundai Ioniq 9", preset="radar_long")
  assert status == 200
  assert store.values["CarSelected3"] == "Hyundai Ioniq 9"
  assert store.values["IsOnroad"] is True


@pytest.mark.asyncio
async def test_adas_link_check_only_offered_after_first_successful_save(store):
  store.values["CarSelected3"] = cars.IONIQ9
  store.failure = lambda key, value: key == "CanfdHDA2"
  status, failed = await apply(preset="radar_long")
  assert status == 500 and "offerLinkCheck" not in failed

  store.failure = lambda *_: False
  status, first = await apply(preset="radar_long")
  assert status == 200 and first["offerLinkCheck"] is True
  status, repeated = await apply(preset="radar_long")
  assert status == 200 and repeated["offerLinkCheck"] is False


@pytest.mark.asyncio
async def test_vehicle_only_selection_rolls_back_and_can_retry(store, monkeypatch):
  monkeypatch.setattr(params_api, "Params", lambda: store)
  before = {"CarSelected3": "MOCK", "CanfdHDA2": 0, "SpeedFromPCM": 2, "HyundaiCameraSCC": 3}
  store.values = before.copy()
  history = []
  monkeypatch.setattr(routes, "append_param_change", lambda *args, **kwargs: history.append((args, kwargs)))
  store.failure = lambda key, value: key == "CarSelected3" and value == cars.IONIQ9
  app = web.Application()
  params_api.register(app)
  selection = {"name": "CarSelected3", "value": cars.IONIQ9, "source": "intro"}
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/param_set", json=selection)
    assert response.status == 500
    assert store.values == before
    assert not history

    store.failure = lambda *_: False
    response = await client.post("/api/param_set", json=selection)
    assert response.status == 200
    assert store.values == {**before, "CarSelected3": cars.IONIQ9, "CanfdHDA2": 1, "SpeedFromPCM": 0}
    assert history == [
      (("CanfdHDA2", 0, 1), {"source": "intro", "engaged": False}),
      (("SpeedFromPCM", 2, 0), {"source": "intro", "engaged": False}),
      (("CarSelected3", "MOCK", cars.IONIQ9), {"source": "intro", "engaged": False}),
    ]

    monkeypatch.setattr(params_api, "get_settings_cached", routes.get_settings_cached)
    monkeypatch.setattr(params_api, "get_param_values", lambda *args: store.values)
    monkeypatch.setattr(params_api, "set_param_value", lambda key, value, p: store.write(store, key, value, p))
    monkeypatch.setattr(params_api, "secret_param_names", lambda: set())
    monkeypatch.setattr(params_api, "append_param_change", routes.append_param_change)
    for (key, previous, _), _ in history[:2]:
      response = await client.post("/api/param_set", json={"name": key, "value": previous, "source": "undo"})
      assert response.status == 200
    assert store.values == {**before, "CarSelected3": cars.IONIQ9}
    assert [kwargs["source"] for _, kwargs in history[-2:]] == ["undo", "undo"]


@pytest.mark.asyncio
async def test_explicit_stock_preset_changes_runtime_connection_and_keeps_guidance_read_only(store, monkeypatch):
  from openpilot.selfdrive.ioniq9_link_check.daemon import RuntimeContext
  from openpilot.selfdrive.ioniq9_link_check.rules import evaluate
  from openpilot.selfdrive.ioniq9_link_check import daemon

  store.values = {"CarSelected3": cars.IONIQ9, "CanfdHDA2": 1}
  monkeypatch.setattr(store, "get_bool", lambda key: bool(store.values.get(key)), raising=False)
  monkeypatch.setattr(store, "get_int", lambda key: store.values.get(key, 0), raising=False)
  monkeypatch.setattr(daemon, "publisher_epoch", lambda service: 0)
  runtime = RuntimeContext(store)
  assert runtime()["selectedConnection"] == "adas"
  status, _ = await apply(preset="stock")
  assert status == 200
  context = runtime()
  assert context["selectedConnection"] == "stock"
  assert context["settings"]["HyundaiCameraSCC"] == 0
  result = evaluate({}, context, 1, "stock")
  assert not any(row["code"] == "adas_setting_mismatch" for row in result["findings"])
  assert [(row["param"], row["current"]) for row in result["findings"]
          if row["code"] == "vehicle_default_mismatch"] == [("SpeedFromPCM", 2)]
  status, _ = await apply(preset="radar_long")
  assert status == 200
  assert runtime()["selectedConnection"] == "adas"


@pytest.mark.asyncio
async def test_failed_preset_restores_saved_connection_method(store):
  store.values = {"CarSelected3": cars.IONIQ9, cars.CONNECTION_METHOD_PARAM: "stock"}
  before = store.values.copy()
  store.failure = lambda key, value: key == cars.CONNECTION_METHOD_PARAM and value == "adas"
  status, _ = await apply(preset="radar_long")
  assert status == 500
  assert store.values == before


@pytest.mark.asyncio
async def test_old_native_registry_keeps_legacy_guidance_and_applies_preset(store, monkeypatch):
  from openpilot.common.params import UnknownKeyName
  from openpilot.selfdrive.ioniq9_link_check import daemon
  from openpilot.selfdrive.ioniq9_link_check.daemon import RuntimeContext

  store.values = {"CarSelected3": cars.IONIQ9, "CanfdHDA2": 0, "SpeedFromPCM": 2, "HyundaiCameraSCC": 0}
  original_get = store.get

  def old_check_key(key):
    if key == cars.CONNECTION_METHOD_PARAM:
      raise UnknownKeyName(key)
    return key

  def old_get(key):
    old_check_key(key)
    return original_get(key)

  monkeypatch.setattr(store, "check_key", old_check_key, raising=False)
  monkeypatch.setattr(store, "get", old_get)
  monkeypatch.setattr(store, "get_bool", lambda key: bool(store.values.get(key)), raising=False)
  monkeypatch.setattr(store, "get_int", lambda key: store.values.get(key, 0), raising=False)
  monkeypatch.setattr(daemon, "publisher_epoch", lambda service: 0)
  assert RuntimeContext(store)()["selectedConnection"] == "adas"

  status, result = await apply(preset="radar_long")
  assert status == 200, result
  assert store.values == {"CarSelected3": cars.IONIQ9, **IONIQ9_ADAS}
  assert cars.CONNECTION_METHOD_PARAM not in store.writes


def test_connection_method_does_not_hide_native_read_failures():
  class FailedParams:
    def check_key(self, key):
      raise OSError("registry unavailable")

    def get(self, key):
      return cars.IONIQ9

  with pytest.raises(OSError, match="registry unavailable"):
    cars.connection_method(FailedParams())


def test_phone_setup_applies_with_an_old_native_registry():
  from openpilot.common.params import UnknownKeyName
  from openpilot.selfdrive.hioniq_setup.stub import MemoryParams, seeded_params
  from openpilot.selfdrive.hioniq_setup.tests.rig import GOOD, Rig

  class OldRegistry(MemoryParams):
    def check_key(self, key):
      if key == cars.CONNECTION_METHOD_PARAM:
        raise UnknownKeyName(key)
      return key

    def get(self, key):
      self.check_key(key)
      return super().get(key)

    def put(self, key, value):
      self.check_key(key)
      super().put(key, value)

  memory = OldRegistry(seeded_params([cars.IONIQ9]).values)
  rig = Rig(params=memory)
  status, result = rig.apply({**GOOD, "car": cars.IONIQ9})
  assert status == 200, result
  assert {key: memory.get(key) for key in IONIQ9_ADAS} == IONIQ9_ADAS
  assert memory.get("CarSelected3") == cars.IONIQ9
  assert cars.CONNECTION_METHOD_PARAM not in memory.values
