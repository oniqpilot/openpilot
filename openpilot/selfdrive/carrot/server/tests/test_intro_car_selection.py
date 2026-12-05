import asyncio
import json
from types import SimpleNamespace, ModuleType
from pathlib import Path
import importlib
import sys
import time

import pytest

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
  logger.cloudlog = SimpleNamespace(exception=lambda *args: None)
  monkeypatch.setitem(sys.modules, 'openpilot.common.swaglog', logger)
  helper_name = 'openpilot.selfdrive.ionview.parked_update'
  helper_path = Path(__file__).resolve().parents[3] / 'ionview' / 'parked_update.py'
  spec = importlib.util.spec_from_file_location(helper_name, helper_path)
  helper = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(helper)
  monkeypatch.setitem(sys.modules, helper_name, helper)
  sm = VehicleState()
  cereal = importlib.import_module('openpilot.cereal')
  monkeypatch.setattr(cereal, 'messaging', SimpleNamespace(SubMaster=lambda names: sm), raising=False)
  monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(get_bool=lambda key: key == 'IsOffroad'))
  return sm


@pytest.mark.parametrize('condition,allowed', [
  ('off', True), ('ignition_line', False), ('ignition_can', False), ('unknown', False),
  ('empty', False), ('invalid', False), ('stale', False), ('missing', False),
  ('moving', False), ('nonpark', False), ('engaged', False), ('onroad', False),
  ('stale_car', True), ('stale_engaged', True),
])
def test_car_write_requires_current_ignition_off(monkeypatch, vehicle, condition, allowed):
  sm = vehicle
  panda = sm['pandaStates'][0]
  if condition == 'ignition_line':
    panda.ignitionLine = True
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
    sm['carState'].vEgo = 1
  elif condition == 'nonpark':
    sm['carState'].gearShifter = 'drive'
  elif condition in ('engaged', 'stale_engaged'):
    sm['selfdriveState'].enabled = True
    if condition == 'stale_engaged':
      sm.logMonoTime['selfdriveState'] -= 2_000_000_000
  elif condition == 'stale_car':
    sm['carState'].vEgo = 20
    sm.logMonoTime['carState'] -= 2_000_000_000
  elif condition == 'onroad':
    monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(get_bool=lambda key: True))
  monkeypatch.setattr(params, 'get_settings_cached', lambda: ({}, {}, {}, []))
  monkeypatch.setattr(params, 'get_param_values', lambda *args: {})
  monkeypatch.setattr(params, 'append_param_change', lambda *args, **kwargs: None)
  monkeypatch.setattr(params, 'secret_param_names', lambda: set())
  monkeypatch.setattr(params, 'resolves', lambda name: True)
  writes = []
  monkeypatch.setattr(params, 'set_param_value', lambda *args: writes.append(args))

  async def body():
    return {'name': 'CarSelected3', 'value': 'Hyundai Ioniq 9'}

  app = {}
  params.init_car_selection_vehicle_state(app)
  assert app['car_selection_vehicle_state'] is sm
  response = asyncio.run(params.api_param_set(SimpleNamespace(json=body, app=app)))
  assert response.status == (200 if allowed else 409)
  assert json.loads(response.body)['ok'] is allowed
  assert len(writes) == int(allowed)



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
  assert not json.loads(response.body)['ok']
  assert not writes


def test_supported_cars_omits_unresolvable_names(monkeypatch, tmp_path):
  source = tmp_path / 'SupportedCars'
  source.write_text('Hyundai Real Car\nTesla Unsupported Car\n')
  monkeypatch.setattr(cars, 'SUPPORTED_CAR_GLOB', str(source))
  monkeypatch.setattr(cars, 'SUPPORTED_CAR_BRANDS', ())
  monkeypatch.setattr(cars, 'resolves', lambda name: name == 'Hyundai Real Car')
  assert cars.load_supported_cars()[1] == {'Hyundai': ['Hyundai Real Car']}


def test_unresolvable_car_is_rejected_without_writes(monkeypatch):
  monkeypatch.setattr(params, '_car_selection_allowed', lambda request: True)
  monkeypatch.setattr(params, 'resolves', lambda name: False)
  writes = []
  monkeypatch.setattr(params, 'set_param_value', lambda *args: writes.append(args))

  async def body():
    return {'name': 'CarSelected3', 'value': 'Obsolete Unsupported Car'}

  response = asyncio.run(params.api_param_set(SimpleNamespace(json=body)))
  assert response.status == 400
  assert not writes


def test_missing_vehicle_subscriber_fails_closed(monkeypatch, vehicle):
  assert not params._car_selection_allowed(SimpleNamespace(app={}))


def test_subscriber_failure_isolated_from_startup(monkeypatch, vehicle):
  from openpilot.cereal import messaging

  def unavailable(names):
    raise RuntimeError('publisher unavailable')

  monkeypatch.setattr(messaging, 'SubMaster', unavailable)
  app = {}
  params.init_car_selection_vehicle_state(app)
  assert app['car_selection_vehicle_state'] is None
  assert not params._car_selection_allowed(SimpleNamespace(app=app))
