"""The update params: two persistent settings, the adopted and checked pick, and the per-boot release, request and pass."""
from openpilot.common.params import Params, ParamKeyFlag, ParamKeyType


def test_the_update_mode_is_a_persistent_int_defaulting_to_auto():
  params = Params()
  assert params.get_type("IonpilotUpdateMode") == ParamKeyType.INT
  assert params.get_key_flag("IonpilotUpdateMode") == ParamKeyFlag.PERSISTENT
  assert params.get_default_value("IonpilotUpdateMode") == 0
  assert params.get("IonpilotUpdateMode", return_default=True) == 0


def test_the_metered_toggle_is_a_persistent_bool_defaulting_on():
  params = Params()
  assert params.get_type("IonpilotNoAutoOnMetered") == ParamKeyType.BOOL
  assert params.get_key_flag("IonpilotNoAutoOnMetered") == ParamKeyFlag.PERSISTENT
  assert params.get_default_value("IonpilotNoAutoOnMetered") is True


def test_the_pending_release_is_a_single_json_record_cleared_on_every_boot():
  params = Params()
  assert params.get_type("IonpilotNewRelease") == ParamKeyType.JSON
  assert params.get_key_flag("IonpilotNewRelease") == ParamKeyFlag.CLEAR_ON_MANAGER_START
  params.put("IonpilotNewRelease", {"branch": "ionpilot", "commit": "a" * 40, "version": "2026.12.1", "notes": ["첫째"]})
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert params.get("IonpilotNewRelease") is None


def test_adopted_and_checked_pick_are_persistent_without_default():
  params = Params()
  for key in ("IonpilotTargetBranch", "IonpilotCheckedPick"):
    assert params.get_type(key) == ParamKeyType.STRING
    assert params.get_key_flag(key) == ParamKeyFlag.PERSISTENT
    assert params.get_default_value(key) is None, "unset: the checked-out branch, and stock behaviour"
  params.put("IonpilotTargetBranch", "ionpilot-beta")
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert params.get("IonpilotTargetBranch") == "ionpilot-beta"


def test_request_and_pass_cleared_each_boot():
  params = Params()
  for key in ("IonpilotUpdateRequest", "IonpilotUpdaterPass"):
    assert params.get_type(key) == ParamKeyType.JSON
    assert params.get_key_flag(key) == ParamKeyFlag.CLEAR_ON_MANAGER_START
    assert params.get_default_value(key) is None
  params.put("IonpilotUpdateRequest", {"id": 1, "kind": "check", "pick": "ionpilot"})
  params.put("IonpilotUpdaterPass", {"done": 1, "pick": "ionpilot", "ok": True, "remote": "a" * 40})
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert params.get("IonpilotUpdateRequest") is None and params.get("IonpilotUpdaterPass") is None


def test_the_old_channel_key_is_gone():
  assert "IonpilotChannel" not in [k.decode() if isinstance(k, bytes) else k for k in Params().all_keys()]


def test_the_taken_request_id_is_an_int_cleared_each_boot():
  params = Params()
  assert params.get_type("IonpilotUpdateTaken") == ParamKeyType.INT
  assert params.get_key_flag("IonpilotUpdateTaken") == ParamKeyFlag.CLEAR_ON_MANAGER_START
  params.put("IonpilotUpdateTaken", 3)
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert params.get("IonpilotUpdateTaken") is None


def test_the_automatic_download_flag_is_a_bool_cleared_each_boot():
  params = Params()
  assert params.get_type("IonpilotAutoFetch") == ParamKeyType.BOOL
  assert params.get_key_flag("IonpilotAutoFetch") == ParamKeyFlag.CLEAR_ON_MANAGER_START
  params.put_bool("IonpilotAutoFetch", True)
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert not params.get_bool("IonpilotAutoFetch")
