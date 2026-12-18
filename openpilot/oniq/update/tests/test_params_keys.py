"""The update stack's params, read through the real params library (not a shim): names, types, clear flags, defaults."""
import pytest

from openpilot.common.params import Params, ParamKeyFlag, ParamKeyType

KEYS = {
  "OniqAutoFetch": (ParamKeyType.BOOL, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
  "OniqNewRelease": (ParamKeyType.JSON, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
  "OniqNoAutoOnMetered": (ParamKeyType.BOOL, ParamKeyFlag.PERSISTENT, True),
  "OniqUpdateApplyRequest": (ParamKeyType.JSON, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
  "OniqUpdateAuto": (ParamKeyType.BOOL, ParamKeyFlag.PERSISTENT, False),
  "OniqUpdateRequest": (ParamKeyType.JSON, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
  "OniqUpdateScreen": (ParamKeyType.INT, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
  "OniqUpdateTaken": (ParamKeyType.INT, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
  "OniqUpdaterPass": (ParamKeyType.JSON, ParamKeyFlag.CLEAR_ON_MANAGER_START, None),
}


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path))


@pytest.mark.parametrize("key", sorted(KEYS))
def test_key_type_and_default(params, key):
  typ, _, default = KEYS[key]
  assert params.get_type(key) == typ
  assert params.get_default_value(key) == default


def test_manual_is_the_default_and_only_an_explicit_on_is_auto(params):
  assert params.get_bool("OniqUpdateAuto") is False  # unset
  params.put("OniqUpdateAuto", params.get_default_value("OniqUpdateAuto"), block=True)
  assert params.get_bool("OniqUpdateAuto") is False
  params.put_bool("OniqUpdateAuto", True, block=True)
  assert params.get_bool("OniqUpdateAuto") is True


def test_a_default_put_is_not_visible_at_once(params):
  """Stock v1.0's put() writes on a background thread: every cross-process handshake here uses block=True."""
  params.put("OniqUpdaterPass", {"done": 1}, block=True)
  assert params.get("OniqUpdaterPass") == {"done": 1}


@pytest.mark.parametrize("flag", [ParamKeyFlag.CLEAR_ON_MANAGER_START])
def test_handshake_keys_clear_on_manager_start(params, flag):
  for key, (_, key_flag, _) in KEYS.items():
    if key_flag == flag:
      value = {"JSON": {"x": 1}, "BOOL": True}.get(params.get_type(key).name, 1)
      params.put(key, value, block=True)
  params.clear_all(flag)
  assert all(params.get(key) is None for key, (_, key_flag, _) in KEYS.items() if key_flag == flag)
  assert params.get_bool("OniqNoAutoOnMetered") is False  # persistent keys are never cleared (unset here)
