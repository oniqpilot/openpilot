import asyncio
import json
from types import SimpleNamespace, ModuleType
from pathlib import Path
import importlib
import sys

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

# Follow the HTTP tests' isolated import pattern for hosts without native msgq.
package = 'openpilot.selfdrive.carrot.server.features'
namespace = ModuleType(package)
namespace.__path__ = [str(Path(__file__).resolve().parents[1] / 'features')]
with pytest.MonkeyPatch.context() as patch:
  patch.setitem(sys.modules, package, namespace)
  state = importlib.import_module(package + '.intro.state')
  params = importlib.import_module(package + '.params')
  cars = importlib.import_module(package + '.cars')


@pytest.mark.parametrize('selected,expected', [('', True), ('MOCK', True), ('-', True), ('Hyundai Ioniq 9', False)])
@pytest.mark.parametrize('completed', [False, True])
def test_car_prompt_survives_existing_install(monkeypatch, selected, expected, completed):
  monkeypatch.setattr(state, 'HAS_PARAMS', True)
  values = {'CarSelected3': selected, 'SteerRatio': 15}
  monkeypatch.setattr(state, 'Params', lambda: SimpleNamespace(get=values.get, get_default_value=lambda key: 14))
  monkeypatch.setattr(state, '_web_state_files', lambda: '')
  monkeypatch.setattr(state, 'get_settings_cached', lambda: ({}, {}, {'SteerRatio': {}}, []))
  writes = []
  monkeypatch.setattr(state, '_read_raw', lambda: writes[-1] if writes else {'completed': completed})
  monkeypatch.setattr(state, '_write_raw', writes.append)
  result = state.intro_bootstrap()
  assert result['shouldShow'] is False
  assert result['shouldSelectCar'] is expected
  reason = 'setting_changed:SteerRatio' if expected else 'car_already_selected'
  assert result['reason'] == ('already_completed' if completed else reason)
  assert len(writes) == (0 if completed else 1)


@pytest.mark.asyncio
@pytest.mark.filterwarnings('ignore::aiohttp.web.NotAppKeyWarning')
@pytest.mark.parametrize('services,engaged', [
  pytest.param(None, False, id='no-vehicle-state'),
  pytest.param({}, False, id='empty-vehicle-state'),
  pytest.param({'deviceState': {'started': False}, 'carState': {'gearShifter': 'park', 'vEgo': 0}}, False, id='parked'),
  pytest.param({'deviceState': {'started': True}, 'pandaStates': [{'ignitionLine': True}]}, False, id='ignition-line'),
  pytest.param({'deviceState': {'started': True}, 'pandaStates': [{'ignitionCan': True}]}, False, id='ignition-can'),
  pytest.param({'carState': {'gearShifter': 'drive', 'vEgo': 3}}, False, id='recognized-moving'),
  pytest.param({'carState': {'gearShifter': 'unknown', 'vEgo': 3}}, False, id='unrecognized-moving'),
  pytest.param({'selfdriveState': {'enabled': True}, 'carState': {'vEgo': 20}}, True, id='selfdrive-enabled'),
  pytest.param({'controlsState': {'enabled': True}, 'carState': {'vEgo': 20}}, True, id='controls-enabled'),
])
@pytest.mark.parametrize('selected', ['Hyundai Ioniq 9', 'Obsolete Unsupported Car'])
async def test_car_write_validates_model_at_any_vehicle_state(monkeypatch, services, engaged, selected):
  from openpilot.selfdrive.carrot.server.features.intro import routes

  defaults = {"CanfdHDA2": 1, "SpeedFromPCM": 0}
  settings = {key: {"min": 0, "max": 3} for key in defaults}
  stored = {"CarSelected3": "Hyundai Ioniq 9", "CanfdHDA2": 0, "SpeedFromPCM": 2, "HyundaiCameraSCC": 3}
  monkeypatch.setattr(routes, 'get_settings_cached', lambda: ({}, {}, settings, []))
  monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(get=stored.get))
  monkeypatch.setattr(state, '_read_raw', lambda: {'completed': True})
  monkeypatch.setattr(params, 'resolves', lambda name: name == 'Hyundai Ioniq 9')
  writes = []
  changes = []

  def write(_store, key, value, p):
    writes.append(key)
    stored[key] = value

  monkeypatch.setattr(routes, 'put_typed', write)
  monkeypatch.setattr(routes, 'append_param_change', lambda *args, **kwargs: changes.append((args, kwargs)))

  app = web.Application()
  if services is not None:
    app['realtime_broker'] = SimpleNamespace(last_snapshot={'services': services})
  params.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post('/api/param_set', json={'name': 'CarSelected3', 'value': selected, 'source': 'web_ui'})
    body = await response.json()
    if selected == 'Hyundai Ioniq 9':
      assert response.status == 200
      assert body['ok'] and body['value'] == selected
      assert body['applied'] == defaults
      assert writes == [*defaults, "CarSelected3"]
      assert stored == {"CarSelected3": selected, **defaults, "HyundaiCameraSCC": 3}
      assert changes == [
        (("CanfdHDA2", 0, 1), {"source": "web_ui", "engaged": engaged}),
        (("SpeedFromPCM", 2, 0), {"source": "web_ui", "engaged": engaged}),
      ]
    else:
      assert response.status == 400
      assert body == {'ok': False, 'error': '지원하는 차량 목록에서 차량을 선택하세요.'}
      assert not writes
      assert not changes


def test_supported_cars_omits_unresolvable_names(monkeypatch, tmp_path):
  source = tmp_path / 'SupportedCars'
  source.write_text('Hyundai Ioniq 9\nTesla Unsupported Car\n')
  monkeypatch.setattr(cars, 'SUPPORTED_CAR_GLOB', str(source))
  monkeypatch.setattr(cars, 'SUPPORTED_CAR_BRANDS', ())
  monkeypatch.setattr(cars, 'resolves', lambda name: name == 'Hyundai Ioniq 9')
  assert cars.load_supported_cars()[1] == {'Hyundai': ['Hyundai Ioniq 9']}


def test_unresolvable_car_is_rejected_without_writes(monkeypatch):
  monkeypatch.setattr(params, 'resolves', lambda name: False)
  writes = []
  monkeypatch.setattr(params, 'set_param_value', lambda *args: writes.append(args))

  async def body():
    return {'name': 'CarSelected3', 'value': 'Hyundai Ioniq 9'}

  response = asyncio.run(params.api_param_set(SimpleNamespace(json=body)))
  assert response.status == 400
  assert not writes


def test_picker_policy_keeps_ioniq9_and_resolver_keeps_existing_models():
  from openpilot.selfdrive.hioniq_setup.cars import IONIQ9, SELECTABLE_CARS, CONNECTION_PRESETS, selectable, resolves
  from opendbc.car.hyundai.values import CAR
  from opendbc.car.selected_car import get_selected_car_platform
  assert SELECTABLE_CARS == {IONIQ9}
  assert CONNECTION_PRESETS == {"radar_long"}
  assert get_selected_car_platform(IONIQ9) == CAR.HYUNDAI_IONIQ_9
  assert selectable(IONIQ9)
  other = "Hyundai Ioniq 5 (with HDA II) 2022-24"
  assert resolves(other)
  assert not selectable(other)


@pytest.mark.asyncio
async def test_cars_endpoint_exposes_only_ioniq9(monkeypatch, tmp_path):
  source = tmp_path / "SupportedCars"
  source.write_text("Hyundai Ioniq 9\nHyundai Ioniq 5 (with HDA II) 2022-24\n")
  monkeypatch.setattr(cars, "SUPPORTED_CAR_GLOB", str(source))
  app = web.Application()
  cars.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.get("/api/cars")
    body = await response.json()
    assert response.status == 200
    assert body["makers"] == {"Hyundai": ["Hyundai Ioniq 9"]}
    assert body["connectionPresets"] == {"radar_long": True, "camera_long": False}
    assert body["ioniq9AdasDefaults"] == cars.get_preset(cars.IONIQ9_ADAS_PRESET)


def test_non_allowlisted_write_preserves_existing_selection(monkeypatch):
  stored = {"CarSelected3": "Hyundai Ioniq 5 (with HDA II) 2022-24"}
  before = stored.copy()
  monkeypatch.setattr(params, "resolves", lambda name: True)
  monkeypatch.setattr(params, "set_param_value", lambda name, value, *args: stored.update({name: value}))

  async def body():
    return {"name": "CarSelected3", "value": stored["CarSelected3"]}

  response = asyncio.run(params.api_param_set(SimpleNamespace(json=body)))
  assert response.status == 400
  assert "지원하는 차량" in json.loads(response.body)["error"]
  assert stored == before


def test_allowed_car_with_unresolved_platform_is_hidden(monkeypatch, tmp_path):
  source = tmp_path / "SupportedCars"
  source.write_text("Hyundai Ioniq 9\n")
  monkeypatch.setattr(cars, "SUPPORTED_CAR_GLOB", str(source))
  monkeypatch.setattr(cars, "SUPPORTED_CAR_BRANDS", ())
  monkeypatch.setattr(cars, "resolves", lambda name: False)
  assert cars.load_supported_cars()[1] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["web_ui", "intro"])
async def test_reload_after_saving_car_keeps_fresh_setup_open(monkeypatch, tmp_path, source):
  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.features.intro import routes

  store = Params(str(tmp_path / "params"))
  store.put("CarSelected3", "MOCK")
  store.put_int("CanfdHDA2", 0)
  store.put_int("SpeedFromPCM", 2)
  store.put_int("HyundaiCameraSCC", 0)
  store.put_int("EnableRadarTracks", 1)
  monkeypatch.setattr(params, "Params", lambda: store)
  monkeypatch.setattr(state, "Params", lambda: store)
  monkeypatch.setattr(state, "HAS_PARAMS", True)
  monkeypatch.setattr(state, "CARROT_STATE_DIR", str(tmp_path))
  monkeypatch.setattr(state, "CARROT_INTRO_STATE_PATH", str(tmp_path / "intro.json"))
  monkeypatch.setattr(state, "_settings_touched", lambda _: "CanfdHDA2" if store.get("CanfdHDA2") else "")
  monkeypatch.setattr(state, "_web_state_files", lambda: "")
  monkeypatch.setattr(routes, "append_param_change", lambda *args, **kwargs: None)
  monkeypatch.setattr(routes, "Params", lambda: store)

  assert state.intro_bootstrap() == {"shouldShow": True, "shouldSelectCar": True, "reason": "fresh_install"}
  if source == "intro":
    monkeypatch.setattr(state, "_web_state_files", lambda: "web_settings_exists")

  app = web.Application()
  params.register(app)
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/param_set", json={"name": "CarSelected3", "value": "Hyundai Ioniq 9", "source": source})
    assert response.status == 200, await response.text()
    # A fresh HTTP state request reads the persisted marker after the CarSelected3 write.
    response = await client.get("/api/intro/state")
    bootstrap = await response.json()
    assert bootstrap["shouldShow"] and not bootstrap["shouldSelectCar"]
    assert bootstrap["reason"] == "setup_in_progress" and not bootstrap["state"]["completed"]
    assert (store.get("HyundaiCameraSCC"), store.get("EnableRadarTracks")) == (0, 1)

    response = await client.post("/api/intro/apply_preset", json={"car": "Hyundai Ioniq 9", "preset": "radar_long"})
    assert response.status == 200, await response.text()
    if source == "intro":
      assert not state.read_intro_state()["completed"]
      response = await client.post("/api/intro/complete", json={})
      assert response.status == 200
    assert state.intro_bootstrap() == {"shouldShow": False, "shouldSelectCar": False, "reason": "user_finished"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("previous_record", "fail_write"), [
  (None, True),
  (b'{"version": 1, "inProgress": "standalone"}\n', True),
  (b'{"version": 1, "completed": true, "reason": "hioniq_setup"}\n', True),
  (b'{"version": 1, "completed": true, "reason": "hioniq_setup"}\n', False),
])
async def test_intro_car_save_preserves_the_previous_setup_record(monkeypatch, tmp_path, previous_record, fail_write):
  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.features.intro import routes
  from openpilot.selfdrive.hioniq_setup.intro import IntroRecord

  record_path = tmp_path / "intro.json"
  if previous_record is not None:
    record_path.write_bytes(previous_record)
  store = Params(str(tmp_path / "params"))
  store.put("CarSelected3", "MOCK")
  store.put_int("CanfdHDA2", 0)
  store.put_int("SpeedFromPCM", 2)
  monkeypatch.setattr(params, "Params", lambda: store)
  monkeypatch.setattr(state, "CARROT_STATE_DIR", str(tmp_path))
  monkeypatch.setattr(state, "CARROT_INTRO_STATE_PATH", str(record_path))
  monkeypatch.setattr(routes, "append_param_change", lambda *args, **kwargs: None)

  real_put = routes.put_typed

  def put_checked(params, key, value, p):
    real_put(params, key, value, p)
    if fail_write and key == "CarSelected3" and value == "Hyundai Ioniq 9":
      raise OSError("injected car write failure")

  monkeypatch.setattr(routes, "put_typed", put_checked)
  app = web.Application()
  params.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/param_set", json={"name": "CarSelected3", "value": "Hyundai Ioniq 9", "source": "intro"})
    if fail_write:
      assert response.status == 500
      assert "injected car write failure" in (await response.json())["error"]
      assert (store.get("CarSelected3"), store.get("CanfdHDA2"), store.get("SpeedFromPCM")) == ("MOCK", 0, 2)
    else:
      assert response.status == 200, await response.text()
  assert (record_path.read_bytes() if record_path.exists() else None) == previous_record
  assert IntroRecord(str(record_path)).done() == bool(previous_record and b'"completed": true' in previous_record)


@pytest.mark.asyncio
@pytest.mark.parametrize(("record", "selected_car", "blocked_write", "expected", "expected_attempts"), [
  pytest.param({"completed": True, "reason": "hioniq_setup"}, "Hyundai Ioniq 9", ".connection_settings.lock",
               {"shouldShow": False, "shouldSelectCar": False, "reason": "hioniq_setup"}, [], id="complete"),
  pytest.param({"completed": True, "reason": "hioniq_setup"}, "MOCK", ".connection_settings.lock",
               {"shouldShow": False, "shouldSelectCar": True, "reason": "hioniq_setup"}, [], id="complete-without-selected-car"),
  pytest.param(None, "Hyundai Ioniq 9", ".connection_settings.lock",
               {"shouldShow": False, "reason": "bootstrap_error"}, [".connection_settings.lock"], id="selected-lock-denied"),
  pytest.param(None, None, ".connection_settings.lock",
               {"shouldShow": False, "reason": "bootstrap_error"}, [".connection_settings.lock"], id="unreadable-lock-denied"),
  pytest.param(None, "Hyundai Ioniq 9", "intro.json.tmp",
               {"shouldShow": False, "shouldSelectCar": False, "reason": "car_already_selected"}, ["intro.json.tmp"],
               id="selected-marker-denied"),
  pytest.param({"inProgress": "wizard"}, "Hyundai Ioniq 9", ".connection_settings.lock",
               {"shouldShow": True, "shouldSelectCar": False, "reason": "setup_in_progress"}, [".connection_settings.lock"],
               id="in-progress-with-selected-car"),
  pytest.param({"inProgress": "wizard"}, "MOCK", ".connection_settings.lock",
               {"shouldShow": True, "shouldSelectCar": True, "reason": "setup_in_progress"}, [".connection_settings.lock"],
               id="in-progress-without-selected-car"),
  pytest.param({"inProgress": "wizard"}, None, ".connection_settings.lock",
               {"shouldShow": True, "shouldSelectCar": False, "reason": "setup_in_progress"}, [".connection_settings.lock"],
               id="in-progress-unreadable-params"),
])
async def test_intro_state_with_an_unwritable_state_directory(
  monkeypatch, tmp_path, record, selected_car, blocked_write, expected, expected_attempts,
):
  from openpilot.selfdrive.carrot.server.features.intro import routes
  from openpilot.selfdrive.carrot.server.services import link_check
  from openpilot.common.params import Params

  path = tmp_path / "intro.json"
  original = json.dumps(record) if record is not None else None
  if original is not None:
    path.write_text(original)
  monkeypatch.setattr(state, "CARROT_STATE_DIR", str(tmp_path))
  monkeypatch.setattr(state, "CARROT_INTRO_STATE_PATH", str(path))
  monkeypatch.setattr(link_check, "CARROT_STATE_DIR", str(tmp_path))
  monkeypatch.setattr(state, "HAS_PARAMS", True)
  store = Params(str(tmp_path / "params"))
  if selected_car is not None:
    store.put("CarSelected3", selected_car)

  def params_for_bootstrap():
    if selected_car is None:
      raise OSError("Params unavailable")
    return store

  monkeypatch.setattr(state, "Params", params_for_bootstrap)
  monkeypatch.setattr(state, "_web_state_files", lambda: "")
  real_open = Path.open
  attempts = []

  def read_only_open(file, mode="r", *args, **kwargs):
    if file == tmp_path / blocked_write and ("a" in mode or "w" in mode):
      attempts.append(file.name)
      raise PermissionError(f"read-only state: {file.name}")
    return real_open(file, mode, *args, **kwargs)

  monkeypatch.setattr(Path, "open", read_only_open)
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.get("/api/intro/state")
    assert response.status == 200, await response.text()
    body = await response.json()
  assert body.pop("state")["completed"] is bool(record and record.get("completed"))
  assert body == {"ok": True, **expected}
  assert attempts == expected_attempts
  assert (path.read_text() if path.exists() else None) == original
