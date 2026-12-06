import asyncio
import json
from types import SimpleNamespace, ModuleType
from pathlib import Path
import importlib
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.cereal import car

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
  monkeypatch.setattr(state, '_read_raw', lambda: {'completed': completed})
  monkeypatch.setattr(state, '_web_state_files', lambda: '')
  monkeypatch.setattr(state, 'get_settings_cached', lambda: ({}, {}, {'SteerRatio': {}}, []))
  writes = []
  monkeypatch.setattr(state, '_write_raw', writes.append)
  result = state.intro_bootstrap()
  assert result['shouldShow'] is False
  assert result['shouldSelectCar'] is expected
  reason = 'setting_changed:SteerRatio' if expected else 'car_already_selected'
  assert result['reason'] == ('already_completed' if completed else reason)
  assert len(writes) == (0 if completed else 1)


class VehicleState:
  def __init__(self):
    self.now = time.monotonic_ns()
    boot_now = time.clock_gettime_ns(getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC))
    self.logMonoTime = dict.fromkeys(('carState', 'selfdriveState', 'controlsState'), self.now)
    self.logMonoTime['pandaStates'] = boot_now
    self.valid = dict.fromkeys(self.logMonoTime, True)
    self.values = {
      'pandaStates': [SimpleNamespace(pandaType='tres', ignitionLine=False, ignitionCan=False)],
      'carState': SimpleNamespace(vEgo=0, gearShifter='park'),
      'selfdriveState': SimpleNamespace(enabled=False),
      'controlsState': SimpleNamespace(enabled=False),
    }
    self.pending_pandas = None
    self.params = {'IsOffroad': True, 'CarParams': car.CarParams.new_message(brand='hyundai').to_bytes()}

  def __getitem__(self, name):
    return self.values[name]

  def update(self, timeout):
    if self.pending_pandas is not None:
      self.values['pandaStates'] = self.pending_pandas
      self.logMonoTime['pandaStates'] = time.clock_gettime_ns(getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC))
      self.pending_pandas = None


@pytest.fixture
def vehicle(monkeypatch):
  # Only native I/O is replaced. The shared production ignition predicate runs intact.
  native_params = ModuleType('openpilot.common.params')
  native_params.Params = object
  monkeypatch.setitem(sys.modules, 'openpilot.common.params', native_params)
  logger = ModuleType('openpilot.common.swaglog')
  logger.cloudlog = SimpleNamespace(warning=lambda *args: None)
  monkeypatch.setitem(sys.modules, 'openpilot.common.swaglog', logger)
  helper_name = 'openpilot.selfdrive.hioniq.parked_update'
  helper_path = Path(__file__).resolve().parents[3] / 'hioniq' / 'parked_update.py'
  spec = importlib.util.spec_from_file_location(helper_name, helper_path)
  helper = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(helper)
  monkeypatch.setitem(sys.modules, helper_name, helper)
  sm = VehicleState()
  cereal = importlib.import_module('openpilot.cereal')
  monkeypatch.setattr(cereal, 'messaging', SimpleNamespace(SubMaster=lambda names: sm), raising=False)
  monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(
    get_bool=lambda key: sm.params.get(key, False),
    get=sm.params.get,
  ))
  return sm


WAITING = '차량 상태를 확인 중입니다. 잠시 후 다시 시도하세요.'
IGNITION_ON = '시동이 켜져 있습니다. 시동을 끈 후 다시 시도하세요.'
MOVING = '차량이 이동 중으로 인식됩니다. 정차 후 다시 시도하세요.'
NOT_PARKED = '기어를 주차(P)에 놓은 후 다시 시도하세요.'
ONROAD = '주행 모드가 끝난 후 다시 시도하세요.'
ENGAGED = '주행 보조가 활성화되어 있습니다. 주행 보조를 끈 후 다시 시도하세요.'


@pytest.mark.asyncio
@pytest.mark.filterwarnings('ignore::aiohttp.web.NotAppKeyWarning')
@pytest.mark.parametrize('brand,condition,error', [
  pytest.param('hyundai', 'off', None, id='recognized-parked'),
  pytest.param('hyundai', 'ignition_line', IGNITION_ON, id='ignition-line'),
  pytest.param('hyundai', 'ignition_can', IGNITION_ON, id='ignition-can'),
  pytest.param('hyundai', 'mixed_panda_ignition', IGNITION_ON, id='mixed-panda-ignition'),
  pytest.param('hyundai', 'cloudlog_failure', IGNITION_ON, id='cloudlog-fallback'),
  pytest.param('hyundai', 'unknown', WAITING, id='unknown-panda'),
  pytest.param('hyundai', 'empty', WAITING, id='empty-panda'),
  pytest.param('hyundai', 'invalid', WAITING, id='invalid-panda'),
  pytest.param('hyundai', 'stale', WAITING, id='stale-panda'),
  pytest.param('hyundai', 'missing', WAITING, id='missing-panda'),
  pytest.param('hyundai', 'moving', MOVING, id='recognized-moving'),
  pytest.param('hyundai', 'nonpark', NOT_PARKED, id='recognized-drive'),
  pytest.param('hyundai', 'nonpark_nan', WAITING, id='recognized-drive-nan'),
  pytest.param('hyundai', 'invalid_car', WAITING, id='recognized-invalid-car'),
  pytest.param('hyundai', 'engaged', ENGAGED, id='selfdrive-enabled'),
  pytest.param('hyundai', 'onroad', ONROAD, id='onroad'),
  pytest.param('hyundai', 'stale_car', None, id='recognized-stale-car'),
  pytest.param('hyundai', 'stale_engaged', None, id='stale-engagement'),
  pytest.param('', 'nonpark', NOT_PARKED, id='missing-fingerprint'),
  pytest.param('mock', 'off', None, id='mock-stationary'),
  pytest.param('mock', 'speed_limit', None, id='mock-at-speed-limit'),
  pytest.param('mock', 'above_speed_limit', MOVING, id='mock-above-speed-limit'),
  pytest.param('mock', 'moving', MOVING, id='mock-moving'),
  pytest.param('mock', 'ignition_line', IGNITION_ON, id='mock-ignition-on'),
  pytest.param('mock', 'missing', WAITING, id='mock-missing-panda'),
  pytest.param('mock', 'stale_car', None, id='mock-stale-car'),
  pytest.param('mock', 'invalid_car', None, id='mock-invalid-car'),
  pytest.param('mock', 'nonfinite_speed', None, id='mock-nonfinite-speed'),
  pytest.param('mock', 'controls_enabled', ENGAGED, id='mock-controls-enabled'),
  pytest.param('mock', 'not_offroad', ONROAD, id='mock-not-offroad'),
])
async def test_car_write_checks_vehicle_state(monkeypatch, caplog, vehicle, brand, condition, error):
  sm = vehicle
  sm.params['CarParams'] = car.CarParams.new_message(brand=brand).to_bytes() if brand else None
  if brand == 'mock':
    sm['carState'].gearShifter = 'unknown'

  panda = sm['pandaStates'][0]
  if condition in ('ignition_line', 'cloudlog_failure'):
    panda.ignitionLine = True
  elif condition == 'mixed_panda_ignition':
    sm.pending_pandas = [panda, SimpleNamespace(pandaType='tres', ignitionLine=False, ignitionCan=True)]
  elif condition == 'ignition_can':
    panda.ignitionCan = True
  elif condition == 'unknown':
    panda.pandaType = 'unknown'
  elif condition == 'empty':
    sm.values['pandaStates'] = []
  elif condition == 'invalid':
    sm.valid['pandaStates'] = False
  elif condition == 'stale':
    sm.logMonoTime['pandaStates'] -= 20_000_000_000
  elif condition == 'missing':
    sm.logMonoTime['pandaStates'] = 0
  elif condition == 'moving':
    sm['carState'].vEgo = 3
  elif condition in ('nonpark', 'nonpark_nan'):
    sm['carState'].gearShifter = 'drive'
    if condition == 'nonpark_nan':
      sm['carState'].vEgo = float('nan')
  elif condition == 'speed_limit':
    sm['carState'].vEgo = 0.5
  elif condition == 'above_speed_limit':
    sm['carState'].vEgo = 0.51
  elif condition == 'nonfinite_speed':
    sm['carState'].vEgo = float('nan')
  elif condition == 'invalid_car':
    sm['carState'].vEgo = 3
    sm.valid['carState'] = False
  elif condition in ('engaged', 'stale_engaged'):
    sm['selfdriveState'].enabled = True
    if condition == 'stale_engaged':
      sm.logMonoTime['selfdriveState'] -= 2_000_000_000
  elif condition == 'controls_enabled':
    sm['controlsState'].enabled = True
  elif condition == 'stale_car':
    sm['carState'].vEgo = 20
    sm.logMonoTime['carState'] -= 2_000_000_000
  elif condition == 'onroad':
    sm.params['IsOnroad'] = True
  elif condition == 'not_offroad':
    sm.params['IsOffroad'] = False
  monkeypatch.setattr(params, 'get_settings_cached', lambda: ({}, {}, {}, []))
  monkeypatch.setattr(params, 'get_param_values', lambda *args: {})
  monkeypatch.setattr(params, 'append_param_change', lambda *args, **kwargs: None)
  monkeypatch.setattr(params, 'secret_param_names', lambda: set())
  monkeypatch.setattr(params, 'resolves', lambda name: True)
  writes = []
  warnings = []
  monkeypatch.setattr(params, 'set_param_value', lambda *args: writes.append(args))

  def cloudlog_warning(fmt, *args):
    if condition == 'cloudlog_failure':
      raise RuntimeError('cloudlog unavailable')
    warnings.append(fmt % args)

  monkeypatch.setattr(sys.modules['openpilot.common.swaglog'].cloudlog, 'warning', cloudlog_warning)

  app = web.Application()
  params.init_car_selection_vehicle_state(app)
  params.register(app)
  assert app['car_selection_vehicle_state'] is sm
  async with TestClient(TestServer(app)) as client:
    response = await client.post('/api/param_set', json={'name': 'CarSelected3', 'value': 'Hyundai Ioniq 9'})
    if error is None:
      assert response.status == 200
      assert (await response.json())['ok'] is True
    else:
      assert response.status == 409
      assert await response.json() == {'ok': False, 'error': error}
  assert writes == ([('CarSelected3', 'Hyundai Ioniq 9', None)] if error is None else [])
  expected_warnings = [f'CarSelected3 write refused: {error}'] if error else []
  if condition == 'cloudlog_failure':
    assert [record.getMessage() for record in caplog.records if record.name == params.__name__] == expected_warnings
  else:
    assert warnings == expected_warnings


def test_car_write_polls_ignition_after_catalog_read(monkeypatch, vehicle):
  name = 'Hyundai Ioniq 9'
  writes = []

  def read_catalog():
    # A report arriving during the catalog read stays invisible until the poll.
    vehicle.pending_pandas = [SimpleNamespace(pandaType='tres', ignitionLine=True, ignitionCan=False)]
    return {}, {}, {}, []

  monkeypatch.setattr(params, 'resolves', lambda value: value == name)
  monkeypatch.setattr(params, 'get_settings_cached', read_catalog)
  monkeypatch.setattr(params, 'get_param_values', lambda *args: {})
  monkeypatch.setattr(params, 'append_param_change', lambda *args, **kwargs: None)
  monkeypatch.setattr(params, 'secret_param_names', lambda: set())
  monkeypatch.setattr(params, 'set_param_value', lambda *args: writes.append(args))

  async def body():
    return {'name': 'CarSelected3', 'value': name}

  app = {}
  params.init_car_selection_vehicle_state(app)
  response = asyncio.run(params.api_param_set(SimpleNamespace(json=body, app=app)))
  assert response.status == 409
  assert json.loads(response.body) == {'ok': False, 'error': IGNITION_ON}
  assert not writes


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


def test_missing_vehicle_subscriber_fails_closed(vehicle):
  assert params._car_selection_error(SimpleNamespace(app={})) == WAITING


def test_subscriber_failure_isolated_from_startup(monkeypatch, vehicle):
  from openpilot.cereal import messaging

  def unavailable(names):
    raise RuntimeError('publisher unavailable')

  monkeypatch.setattr(messaging, 'SubMaster', unavailable)
  app = {}
  params.init_car_selection_vehicle_state(app)
  assert app['car_selection_vehicle_state'] is None
  assert params._car_selection_error(SimpleNamespace(app=app)) == WAITING


def test_picker_policy_keeps_ioniq9_and_resolver_keeps_existing_models(vehicle):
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
async def test_cars_endpoint_exposes_only_ioniq9(monkeypatch, tmp_path, vehicle):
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
