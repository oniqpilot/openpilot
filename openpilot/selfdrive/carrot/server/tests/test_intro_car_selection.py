import asyncio
import json
from types import SimpleNamespace, ModuleType
from pathlib import Path
import importlib
import sys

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


@pytest.mark.parametrize('offroad,onroad,car,allowed', [
  (True, False, {}, True),
  (False, False, {}, False),
  (True, True, {}, False),
  (True, False, {'vEgo': 1, 'gearShifter': 'park'}, False),
  (True, False, {'vEgo': 0, 'gearShifter': 'drive'}, False),
  (True, False, {'vEgo': 0, 'gearShifter': 'park'}, True),
])
def test_car_write_requires_offroad_and_park(monkeypatch, offroad, onroad, car, allowed):
  monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(get_bool=lambda key: {'IsOffroad': offroad, 'IsOnroad': onroad}[key]))
  monkeypatch.setattr(params, 'get_settings_cached', lambda: ({}, {}, {}, []))
  monkeypatch.setattr(params, 'get_param_values', lambda *args: {})
  monkeypatch.setattr(params, 'append_param_change', lambda *args, **kwargs: None)
  monkeypatch.setattr(params, 'secret_param_names', lambda: set())
  monkeypatch.setattr(params, 'resolves', lambda name: True)
  writes = []
  monkeypatch.setattr(params, 'set_param_value', lambda *args: writes.append(args))

  async def body():
    return {'name': 'CarSelected3', 'value': 'Hyundai Ioniq 9'}

  broker = SimpleNamespace(
    last_snapshot={'services': {'carState': car}, 'runtime': {'serviceAlive': {'carState': True}}},
    snapshot_age_ms=lambda: 0,
  )
  request = SimpleNamespace(json=body, app={'realtime_broker': broker})
  response = asyncio.run(params.api_param_set(request))
  assert response.status == (200 if allowed else 409)
  assert json.loads(response.body)['ok'] is allowed
  assert len(writes) == int(allowed)


@pytest.mark.parametrize('alive,age', [(False, 0), (True, 2000)])
def test_offroad_ignores_retained_last_drive(monkeypatch, alive, age):
  monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(get_bool=lambda key: key == 'IsOffroad'))
  broker = SimpleNamespace(last_snapshot={
    'services': {'carState': {'vEgo': 20, 'gearShifter': 'drive'}},
    'runtime': {'serviceAlive': {'carState': alive}},
  }, snapshot_age_ms=lambda: age)
  assert params._car_selection_allowed(SimpleNamespace(app={'realtime_broker': broker}))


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


@pytest.mark.parametrize('age,allowed', [(0, False), (2000, True)])
def test_engaged_veto_uses_fresh_observations(monkeypatch, age, allowed):
  monkeypatch.setattr(params, 'Params', lambda: SimpleNamespace(get_bool=lambda key: key == 'IsOffroad'))
  broker = SimpleNamespace(last_snapshot={
    'services': {'selfdriveState': {'enabled': True}},
    'runtime': {'serviceAlive': {'selfdriveState': True}},
  }, snapshot_age_ms=lambda: age)
  assert params._car_selection_allowed(SimpleNamespace(app={'realtime_broker': broker})) is allowed
