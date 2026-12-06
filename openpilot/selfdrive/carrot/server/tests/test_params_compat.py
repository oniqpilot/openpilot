import json
from pathlib import Path

import pytest

from openpilot.selfdrive.carrot import carrot_navi
from openpilot.selfdrive.carrot.server.services import params as params_service


class FakeUnknownKeyName(Exception):
  pass


class StaleParams:
  def __init__(self, root: Path) -> None:
    self.root = root

  def get_type(self, key: str):
    raise FakeUnknownKeyName(key)

  def get(self, key: str):
    raise FakeUnknownKeyName(key)

  def get_int(self, key: str):
    raise FakeUnknownKeyName(key)

  def put(self, key: str, value):
    raise FakeUnknownKeyName(key)

  def put_int(self, key: str, value: int):
    raise FakeUnknownKeyName(key)

  def get_param_path(self, key: str = "") -> str:
    return str(self.root / key) if key else str(self.root)


def int_setting(default: int = 0) -> dict:
  return {"min": 0, "max": 60, "default": default}


def test_unregistered_json_setting_uses_atomic_file_fallback(tmp_path, monkeypatch):
  stale_params = StaleParams(tmp_path)
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "Params", lambda: stale_params)
  monkeypatch.setattr(params_service, "UnknownKeyName", FakeUnknownKeyName)

  params_service.set_param_value("FutureIntSetting", 42, int_setting())

  assert (tmp_path / "FutureIntSetting").read_text(encoding="utf-8") == "42"
  assert params_service._read_param_value(stale_params, "FutureIntSetting", 0) == 42


def test_unregistered_fallback_rejects_names_outside_settings(tmp_path, monkeypatch):
  stale_params = StaleParams(tmp_path)
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "Params", lambda: stale_params)
  monkeypatch.setattr(params_service, "UnknownKeyName", FakeUnknownKeyName)

  with pytest.raises(FakeUnknownKeyName):
    params_service.set_param_value("NotInCarrotSettings", 1)


def test_unregistered_read_fallback_rejects_path_traversal(tmp_path):
  stale_params = StaleParams(tmp_path)
  outside = tmp_path.parent / f"{tmp_path.name}_outside"
  outside.write_text("123", encoding="utf-8")

  try:
    assert params_service._read_param_value(stale_params, f"../{outside.name}", 0) == 0
  finally:
    outside.unlink(missing_ok=True)


def test_unregistered_fallback_does_not_hide_other_write_failures(tmp_path, monkeypatch):
  class BrokenParams(StaleParams):
    def put_int(self, key: str, value: int):
      raise OSError("disk full")

  broken_params = BrokenParams(tmp_path)
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "Params", lambda: broken_params)
  monkeypatch.setattr(params_service, "UnknownKeyName", FakeUnknownKeyName)

  with pytest.raises(OSError, match="disk full"):
    params_service.set_param_value("FutureIntSetting", 1, int_setting())


def test_web_params_cannot_write_internal_driver_monitoring_session_state():
  with pytest.raises(ValueError, match="controlled internally"):
    params_service.set_param_value("DriverMonitoringSessionDisabled", True, {"min": 0, "max": 1, "default": 0})


@pytest.mark.parametrize(
  ("enabled", "is_onroad", "clears_alert"),
  ((False, False, True), (False, True, False), (True, False, False)),
)
def test_driver_monitoring_disable_clears_uncertain_alert_only_offroad(monkeypatch, enabled, is_onroad, clears_alert):
  class FakeParams:
    def __init__(self):
      self.removed = []

    def get_bool(self, key: str) -> bool:
      assert key == "IsOnroad"
      return is_onroad

    def put_bool(self, key: str, value: bool) -> None:
      assert (key, value) == ("DriverMonitoringEnabled", enabled)

    def remove(self, key: str) -> None:
      self.removed.append(key)

  fake_params = FakeParams()
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "Params", lambda: fake_params)
  monkeypatch.setattr(params_service, "ParamKeyType", None)

  params_service.set_param_value(
    "DriverMonitoringEnabled",
    enabled,
    {"min": 0, "max": 1, "default": 1},
  )

  assert fake_params.removed == (["Offroad_DriverMonitoringUncertain"] if clears_alert else [])


def test_failed_driver_monitoring_disable_does_not_clear_uncertain_alert(monkeypatch):
  class BrokenParams:
    removed = []

    def put_bool(self, key: str, value: bool) -> None:
      raise OSError("disk full")

    def remove(self, key: str) -> None:
      self.removed.append(key)

  broken_params = BrokenParams()
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "Params", lambda: broken_params)
  monkeypatch.setattr(params_service, "ParamKeyType", None)

  with pytest.raises(OSError, match="disk full"):
    params_service.set_param_value(
      "DriverMonitoringEnabled",
      False,
      {"min": 0, "max": 1, "default": 1},
    )

  assert broken_params.removed == []


def test_restore_rejects_internal_driver_monitoring_session_state(monkeypatch):
  # The internal-key branch does not need a native Params registry, but the
  # preview API performs its environment check before iterating entries.
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "ParamKeyType", object())
  monkeypatch.setattr(params_service, "Params", object)
  monkeypatch.setattr(params_service, "get_param_values", lambda names, defaults: {})

  preview = params_service.preview_param_restore_values({"DriverMonitoringSessionDisabled": True})
  assert preview["summary"] == {"changed": 0, "same": 0, "skipped": 0, "invalid": 1, "selected": 0}
  assert preview["entries"][0]["reason"] == "controlled internally"
  assert not preview["entries"][0]["apply"]

  restored = params_service.restore_param_values_validated({"DriverMonitoringSessionDisabled": True})
  assert restored["result"] == {"ok_cnt": 0, "fail_cnt": 0, "fails": []}


def test_driver_monitoring_enabled_is_excluded_from_file_and_qr_backups(monkeypatch):
  class FakeParamKeyType:
    BOOL = "bool"
    INT = "int"
    FLOAT = "float"
    TIME = "time"
    STRING = "string"
    JSON = "json"
    BYTES = "bytes"

  class BackupParams:
    def all_keys(self):
      return ["DriverMonitoringEnabled", "DriverMonitoringMode", "CarrotVisionEnabled"]

    def get_type(self, key):
      return FakeParamKeyType.INT if key == "DriverMonitoringMode" else FakeParamKeyType.BOOL

    def get_default_value(self, key):
      return "0" if key == "DriverMonitoringMode" else "1"

    def get(self, key, **_kwargs):
      return {
        "DriverMonitoringEnabled": "0",
        "DriverMonitoringMode": "1",
        "CarrotVisionEnabled": "1",
      }[key]

  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "ParamKeyType", FakeParamKeyType)
  monkeypatch.setattr(params_service, "Params", BackupParams)

  assert params_service.get_all_param_values_for_backup() == {
    "DriverMonitoringMode": "1",
    "CarrotVisionEnabled": "1",
  }
  # Keep the existing QR schema so older QR codes still decode the key and the
  # restore filter can safely ignore its value.
  assert params_service._backup_param_names() == [
    "DriverMonitoringEnabled",
    "DriverMonitoringMode",
    "CarrotVisionEnabled",
  ]

  qr = params_service.build_params_qr_payload({
    "DriverMonitoringEnabled": "0",
    "DriverMonitoringSessionDisabled": "1",
    "DriverMonitoringMode": "1",
    "CarrotVisionEnabled": "1",
  })
  assert qr["count"] == 2
  assert params_service.parse_params_qr_payload(qr["payload"]) == {
    "DriverMonitoringMode": "1",
    "CarrotVisionEnabled": "1",
  }

  # Simulate a QR made before the exclusion policy. The stable schema still
  # decodes the key, but restore refuses to apply it even when selected.
  old_qr = params_service._build_params_qr_payload_v4({
    "DriverMonitoringEnabled": "0",
    "DriverMonitoringMode": "1",
  })
  old_values = params_service.parse_params_qr_payload(old_qr["payload"])
  assert old_values == {
    "DriverMonitoringEnabled": "0",
    "DriverMonitoringMode": "1",
  }
  monkeypatch.setattr(params_service, "get_param_values", lambda names, defaults: {
    "DriverMonitoringEnabled": True,
    "DriverMonitoringMode": 0,
  })
  restored = params_service.restore_param_values_validated(
    old_values,
    selected_keys=["DriverMonitoringEnabled"],
  )
  entries = {entry["key"]: entry for entry in restored["preview"]["entries"]}
  assert entries["DriverMonitoringEnabled"]["reason"] == "excluded from backup restore"
  assert not entries["DriverMonitoringEnabled"]["apply"]
  assert restored["result"] == {"ok_cnt": 0, "fail_cnt": 0, "fails": []}


def test_driver_monitoring_enabled_from_old_backup_is_not_restored(monkeypatch):
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "ParamKeyType", object())
  monkeypatch.setattr(params_service, "Params", object)
  monkeypatch.setattr(params_service, "get_param_values", lambda names, defaults: {})

  preview = params_service.preview_param_restore_values(
    {"DriverMonitoringEnabled": "0"},
    selected_keys=["DriverMonitoringEnabled"],
  )
  assert preview["summary"] == {"changed": 0, "same": 0, "skipped": 1, "invalid": 0, "selected": 0}
  assert preview["entries"][0]["reason"] == "excluded from backup restore"
  assert not preview["entries"][0]["apply"]

  restored = params_service.restore_param_values_from_backup({"DriverMonitoringEnabled": "0"})
  assert restored == {"ok_cnt": 0, "fail_cnt": 0, "fails": []}


def test_reset_defaults_restores_driver_monitoring_enabled_to_on(monkeypatch):
  class FakeParamKeyType:
    BOOL = "bool"
    INT = "int"
    FLOAT = "float"
    TIME = "time"
    STRING = "string"
    JSON = "json"
    BYTES = "bytes"

  class RestoreParams:
    def get_type(self, key):
      assert key == "DriverMonitoringEnabled"
      return FakeParamKeyType.BOOL

    def get_bool(self, key):
      assert key == "DriverMonitoringEnabled"
      return False

  writes = []
  monkeypatch.setattr(params_service, "HAS_PARAMS", True)
  monkeypatch.setattr(params_service, "ParamKeyType", FakeParamKeyType)
  monkeypatch.setattr(params_service, "Params", RestoreParams)
  monkeypatch.setattr(params_service, "_catalog_definitions", dict)
  monkeypatch.setattr(params_service, "get_param_values", lambda names, defaults: {"DriverMonitoringEnabled": False})
  monkeypatch.setattr(params_service, "set_param_value", lambda key, value, definition=None: writes.append((key, value)))

  restored = params_service.restore_param_values_validated(
    {"DriverMonitoringEnabled": "1"},
    source="reset_defaults",
  )

  assert restored["preview"]["summary"] == {
    "changed": 1,
    "same": 0,
    "skipped": 0,
    "invalid": 0,
    "selected": 1,
  }
  assert restored["preview"]["entries"][0]["value"] is True
  assert restored["result"] == {"ok_cnt": 1, "fail_cnt": 0, "fails": []}
  assert writes == [("DriverMonitoringEnabled", True)]


def test_old_params_backup_file_is_filtered_before_download(tmp_path):
  backup_path = tmp_path / "params_backup.json"
  backup_path.write_text(json.dumps({
    "DriverMonitoringEnabled": "0",
    "DriverMonitoringSessionDisabled": "1",
    "DriverMonitoringMode": "1",
  }), encoding="utf-8")
  assert params_service.read_param_backup_values(str(backup_path)) == {"DriverMonitoringMode": "1"}


def test_map_param_reader_reads_map_fps_file_while_native_registry_is_stale(tmp_path):
  stale_params = StaleParams(tmp_path)
  (tmp_path / "ClusterNaviMapFps").write_text("3", encoding="utf-8")

  reader = carrot_navi.ClusterNaviMapParamReader(stale_params)

  assert reader._read_int("ClusterNaviMapFps", 1) == 3


@pytest.mark.parametrize("legacy", [False, "missing", "empty"])
@pytest.mark.parametrize("saved_method", [None, "adas"])
def test_ioniq9_stock_backup_preserves_connection_guidance(monkeypatch, tmp_path, legacy, saved_method):
  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.features.intro import routes
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9, IONIQ9_PLATFORM, UNKNOWN_CONNECTION_METHOD
  from openpilot.selfdrive.ioniq9_link_check.daemon import RuntimeContext
  from openpilot.selfdrive.ioniq9_link_check.rules import evaluate

  original = Params(str(tmp_path / "original"))
  original.put("CarSelected3", IONIQ9)
  original.put_int("CanfdHDA2", 1)
  preset, values = routes.resolve_connection_preset(IONIQ9, "stock", allow_stock=True)
  assert preset == "stock"
  routes._apply_selection(original, values, None, method="stock")
  monkeypatch.setattr(params_service, "Params", lambda: original)
  payload = params_service.get_all_param_values_for_backup()
  assert payload[CONNECTION_METHOD_PARAM] == "stock"
  assert CONNECTION_METHOD_PARAM in params_service._backup_param_names()
  keys = ["CarSelected3", "HyundaiCameraSCC", "EnableRadarTracks", "CanfdHDA2", "SpeedFromPCM", CONNECTION_METHOD_PARAM]
  payload = {key: payload[key] for key in keys}
  if legacy == "missing":
    del payload[CONNECTION_METHOD_PARAM]
  elif legacy == "empty":
    payload[CONNECTION_METHOD_PARAM] = ""
  path = tmp_path / "backup.json"
  path.write_text(json.dumps(payload))
  backup = params_service.read_param_backup_values(str(path))

  restored = Params(str(tmp_path / "restored"))
  # Match manager's initialization on a clean device.
  for key in keys:
    default = restored.get_default_value(key)
    if default is not None:
      params_service.put_typed(restored, key, default)
  if saved_method is not None:
    restored.put(CONNECTION_METHOD_PARAM, saved_method)
  monkeypatch.setattr(params_service, "Params", lambda: restored)
  result = params_service.restore_param_values_validated(backup)
  assert result["result"]["fail_cnt"] == 0
  assert restored.get("HyundaiCameraSCC") == 0
  assert restored.get(CONNECTION_METHOD_PARAM) == (UNKNOWN_CONNECTION_METHOD if legacy else "stock")
  context = RuntimeContext(restored)()
  assert context["platform"] == IONIQ9_PLATFORM
  assert context["selectedConnection"] == (None if legacy else "stock")
  findings = evaluate({}, context, 1, "restored")["findings"]
  assert not any(row["code"] == "adas_setting_mismatch" for row in findings)
  assert any(row.get("param") == "SpeedFromPCM" for row in findings)
  with pytest.raises(ValueError, match="controlled internally"):
    params_service.set_param_value(CONNECTION_METHOD_PARAM, "adas")


def test_unknown_connection_method_is_rejected_by_restore(monkeypatch, tmp_path):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM

  store = Params(str(tmp_path / "params"))
  monkeypatch.setattr(params_service, "Params", lambda: store)
  result = params_service.restore_param_values_validated({CONNECTION_METHOD_PARAM: "future-method"})
  assert result["preview"]["entries"][0]["status"] == "invalid"
  assert result["result"]["ok_cnt"] == 0
  assert store.get(CONNECTION_METHOD_PARAM) is None


@pytest.mark.parametrize("selected", [None, ["HyundaiCameraSCC"]])
def test_restore_does_not_reinfer_an_explicit_matching_method(monkeypatch, tmp_path, selected):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM

  store = Params(str(tmp_path / "params"))
  store.put(CONNECTION_METHOD_PARAM, "stock")
  store.put_int("HyundaiCameraSCC", 1)
  monkeypatch.setattr(params_service, "Params", lambda: store)
  backup = {CONNECTION_METHOD_PARAM: "stock", "HyundaiCameraSCC": 0}
  result = params_service.restore_param_values_validated(backup, selected_keys=selected)
  assert result["result"]["fail_cnt"] == 0
  assert store.get("HyundaiCameraSCC") == 0
  assert store.get(CONNECTION_METHOD_PARAM) == "stock"


@pytest.mark.parametrize("selected,method", [
  (["SpeedFromPCM"], "adas"),
  (["HyundaiCameraSCC"], None),
  (None, None),
])
def test_legacy_backup_respects_selected_keys(monkeypatch, tmp_path, selected, method):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, UNKNOWN_CONNECTION_METHOD

  store = Params(str(tmp_path / "params"))
  store.put(CONNECTION_METHOD_PARAM, "adas")
  store.put_int("HyundaiCameraSCC", 1)
  store.put_int("SpeedFromPCM", 0)
  monkeypatch.setattr(params_service, "Params", lambda: store)
  backup = {"HyundaiCameraSCC": 0, "SpeedFromPCM": 2}
  result = params_service.restore_param_values_validated(backup, selected_keys=selected)
  assert result["result"]["fail_cnt"] == 0
  assert store.get(CONNECTION_METHOD_PARAM) == (method or UNKNOWN_CONNECTION_METHOD)


def test_connection_method_round_trips_in_qr_backup(monkeypatch, tmp_path):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM

  store = Params(str(tmp_path / "params"))
  monkeypatch.setattr(params_service, "Params", lambda: store)
  payload = params_service.build_params_qr_payload({CONNECTION_METHOD_PARAM: "stock", "HyundaiCameraSCC": 0})
  restored = params_service.parse_params_qr_payload(payload["payload"])
  assert restored[CONNECTION_METHOD_PARAM] == "stock"
  assert restored["HyundaiCameraSCC"] == "0"


@pytest.mark.parametrize("different_key, current_value", [
  (None, None),
  ("EnableRadarTracks", 1),
  ("SpeedFromPCM", 0),
  ("CanfdHDA2", 0),
])
def test_selective_stock_restore_requires_all_differing_connection_settings(monkeypatch, tmp_path, different_key, current_value):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9, connection_method

  store = Params(str(tmp_path / "params"))
  backup = {"CarSelected3": IONIQ9, CONNECTION_METHOD_PARAM: "stock", "HyundaiCameraSCC": 0,
            "EnableRadarTracks": 0, "SpeedFromPCM": 2, "CanfdHDA2": 1}
  before = {**backup, CONNECTION_METHOD_PARAM: "adas", "HyundaiCameraSCC": 1}
  if different_key is not None:
    before[different_key] = current_value
  for key, value in before.items():
    store.put(key, value)
  monkeypatch.setattr(params_service, "Params", lambda: store)

  result = params_service.restore_param_values_validated(backup, selected_keys=["HyundaiCameraSCC"])
  if different_key is None:
    assert result["result"] == {"ok_cnt": 2, "fail_cnt": 0, "fails": []}
  else:
    assert result["result"]["fail_cnt"] == 1
    assert "함께 선택하세요" in result["result"]["fails"][0]["err"]
    assert not any(entry["apply"] for entry in result["preview"]["entries"])
    assert {key: store.get(key) for key in before} == before
    result = params_service.restore_param_values_validated(backup, selected_keys=["HyundaiCameraSCC", different_key])
    assert result["result"] == {"ok_cnt": 3, "fail_cnt": 0, "fails": []}
  assert {key: store.get(key) for key in backup} == backup
  assert connection_method(store) == "stock"


@pytest.mark.parametrize("validated", [True, False])
@pytest.mark.parametrize("silent", [True, False])
def test_connection_restore_rolls_back_on_method_write_failure(monkeypatch, tmp_path, validated, silent):
  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.services import param_changes
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9

  store = Params(str(tmp_path / "params"))
  before = {"CarSelected3": IONIQ9, CONNECTION_METHOD_PARAM: "adas", "HyundaiCameraSCC": 1,
            "EnableRadarTracks": 1, "SpeedFromPCM": 0, "CanfdHDA2": 1}
  for key, value in before.items():
    store.put(key, value)
  monkeypatch.setattr(params_service, "Params", lambda: store)
  log = []
  monkeypatch.setattr(param_changes, "append_param_change", lambda *args, **kwargs: log.append(args))
  real_put = params_service.put_typed

  def fail_method(params, key, value, p):
    if key == CONNECTION_METHOD_PARAM and value == "stock":
      assert store.get("HyundaiCameraSCC") == 0
      if silent:
        return
      real_put(params, key, value, p)
      raise OSError("injected method write failure")
    real_put(params, key, value, p)

  monkeypatch.setattr(params_service, "put_typed", fail_method)
  backup = {**before, CONNECTION_METHOD_PARAM: "stock", "HyundaiCameraSCC": 0,
            "EnableRadarTracks": 0, "SpeedFromPCM": 2, "CanfdHDA2": 0}
  if validated:
    result = params_service.restore_param_values_validated(backup)["result"]
  else:
    result = params_service.restore_param_values_from_backup(backup)
  assert result["fail_cnt"] and not result["ok_cnt"]
  assert {key: store.get(key) for key in before} == before
  assert not log



def test_validated_restore_rolls_back_when_only_hda_and_speed_differ(monkeypatch, tmp_path):
  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.services import param_changes
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9

  store = Params(str(tmp_path / "params"))
  before = {"CarSelected3": IONIQ9, CONNECTION_METHOD_PARAM: "adas", "HyundaiCameraSCC": 1,
            "EnableRadarTracks": 0, "SpeedFromPCM": 2, "CanfdHDA2": 0}
  for key, value in before.items():
    store.put(key, value)
  monkeypatch.setattr(params_service, "Params", lambda: store)
  history = []
  monkeypatch.setattr(param_changes, "append_param_change", lambda *args, **kwargs: history.append(args))
  real_put = params_service.put_typed

  def fail_speed(params, key, value, p):
    if key == "SpeedFromPCM" and value == 0:
      assert store.get("CanfdHDA2") == 1
      raise OSError("injected speed write failure")
    real_put(params, key, value, p)

  monkeypatch.setattr(params_service, "put_typed", fail_speed)
  result = params_service.restore_param_values_validated({**before, "CanfdHDA2": 1, "SpeedFromPCM": 0})
  assert {entry["key"] for entry in result["preview"]["entries"] if entry["apply"]} == {"CanfdHDA2", "SpeedFromPCM"}
  assert result["result"]["ok_cnt"] == 0
  assert {failure["key"] for failure in result["result"]["fails"]} == {"CanfdHDA2", "SpeedFromPCM"}
  assert {key: store.get(key) for key in before} == before
  assert not history


def test_unchanged_profile_keeps_saved_adas_method(monkeypatch, tmp_path):
  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.services import setting_profiles
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9

  store = Params(str(tmp_path / "params"))
  store.put("CarSelected3", IONIQ9)
  store.put(CONNECTION_METHOD_PARAM, "adas")
  values = {"HyundaiCameraSCC": 1, "EnableRadarTracks": 0}
  for key, value in values.items():
    store.put_int(key, value)
  monkeypatch.setattr(params_service, "Params", lambda: store)
  monkeypatch.setattr(setting_profiles, "CARROT_SETTING_PROFILES_PATH", str(tmp_path / "profiles.json"))
  monkeypatch.setattr(setting_profiles, "read_git_profile_meta", dict)
  monkeypatch.setattr(setting_profiles, "snapshot_current_setting_values", lambda: values)

  profile = setting_profiles.create_setting_profile("ADAS")
  assert profile["values"] == values
  preview = setting_profiles.preview_setting_profile(profile["id"])
  result = setting_profiles.apply_setting_profile(profile["id"])
  assert preview == result["preview"]
  assert {entry["key"] for entry in preview["entries"]} == values.keys()
  assert result["result"] == {"ok_cnt": 0, "fail_cnt": 0, "fails": []}
  assert store.get(CONNECTION_METHOD_PARAM) == "adas"


def test_reset_defaults_does_not_infer_a_connection_method(monkeypatch, tmp_path):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9

  store = Params(str(tmp_path / "params"))
  store.put("CarSelected3", IONIQ9)
  store.put(CONNECTION_METHOD_PARAM, "adas")
  store.put_int("HyundaiCameraSCC", 1)
  monkeypatch.setattr(params_service, "Params", lambda: store)

  result = params_service.restore_param_values_validated({"HyundaiCameraSCC": 0}, source="reset_defaults")
  assert result["result"] == {"ok_cnt": 1, "fail_cnt": 0, "fails": []}
  assert store.get("HyundaiCameraSCC") == 0
  assert store.get(CONNECTION_METHOD_PARAM) == "adas"


@pytest.mark.asyncio
async def test_speed_only_restore_leaves_connection_method_unchanged(monkeypatch, tmp_path):
  from types import SimpleNamespace

  from openpilot.common.params import Params
  from openpilot.selfdrive.carrot.server.features import params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9

  store = Params(str(tmp_path / "params"))
  store.put("CarSelected3", IONIQ9)
  store.put(CONNECTION_METHOD_PARAM, "adas")
  store.put_int("HyundaiCameraSCC", 1)
  store.put_int("SpeedFromPCM", 0)
  monkeypatch.setattr(params_service, "Params", lambda: store)

  async def body():
    return {"values": {CONNECTION_METHOD_PARAM: "stock", "SpeedFromPCM": 2}, "keys": ["SpeedFromPCM"]}

  response = await params.api_params_restore_json(SimpleNamespace(json=body))
  assert response.status == 200
  assert json.loads(response.text)["result"] == {"ok_cnt": 1, "fail_cnt": 0, "fails": []}
  assert (store.get("SpeedFromPCM"), store.get("HyundaiCameraSCC"), store.get(CONNECTION_METHOD_PARAM)) == (2, 1, "adas")
