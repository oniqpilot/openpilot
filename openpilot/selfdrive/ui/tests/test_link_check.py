import json
import time

import pytest

from openpilot.selfdrive.carrot.server.services.link_check import ADAS_SETTINGS, RESULT_KEY
from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM
from openpilot.selfdrive.ui.link_check import cached_result, result_status, can_start_check
from openpilot.system.ui.lib.multilang import multilang, load_translations, TRANSLATIONS_DIR


@pytest.fixture(autouse=True)
def korean(monkeypatch):
  translations, _ = load_translations(TRANSLATIONS_DIR / "app_ko.po")
  monkeypatch.setattr(multilang, "_translations", translations)


def result(**changes):
  return {"schemaVersion": 1, "capturedAtUnixMs": 1000, "expiresAtUnixMs": 301000,
          "context": {"recognition": "recognized"}, "capture": {"motion": "parked"},
          "health": {"status": "healthy"}, "status": "mismatch", **changes}


@pytest.mark.parametrize(("value", "text"), [
  (None, "점검 기록 없음"),
  ({"schemaVersion": 2}, "점검 기록 없음"),
  (result(), "연결 설정 확인 필요 / 방금"),
  (result(context=None), "다시 점검해 주세요"),
  (result(context={"recognition": "mock"}), "차량 확인 중 / 방금"),
  (result(capture={"motion": "moving"}), "수신 상태만 표시 / 방금"),
  (result(health={"status": "fault"}), "통신 상태 확인 필요 / 방금"),
  (result(expiresAtUnixMs=1001), "다시 점검 필요 / 방금"),
  (result(capturedAtUnixMs=float("nan")), "다시 점검해 주세요"),
])
def test_status(value, text):
  assert result_status(value, 2000) == text


def test_age_and_corrupt_cache(mocker):
  assert result_status(result(), 62000).endswith("1분 전")
  params = mocker.Mock()
  params.get.return_value = b"bad json"
  assert cached_result(params) is None
  snapshot = result(context={"recognition": "recognized", "selectedConnection": "adas", "settings": ADAS_SETTINGS})
  params.get.side_effect = {RESULT_KEY: json.dumps(snapshot).encode(), "CarSelected3": "Hyundai Ioniq 9", CONNECTION_METHOD_PARAM: "adas"}.__getitem__
  params.get_int.side_effect = ADAS_SETTINGS.__getitem__
  assert cached_result(params) == snapshot
  params.put.assert_not_called()


@pytest.mark.parametrize(("parked", "fingerprint", "engaged", "can_valid", "age", "allowed"), [
  (True, "HYUNDAI_IONIQ_9", False, True, 0, True),
  (False, "HYUNDAI_IONIQ_9", False, True, 0, False),
  (True, "MOCK", False, True, 0, False),
  (True, "HYUNDAI_IONIQ_9", True, True, 0, False),
  (True, "HYUNDAI_IONIQ_9", False, False, 0, False),
  (True, "HYUNDAI_IONIQ_9", False, True, 500_000_000, False),
])
def test_start_requires_live_recognized_park_and_disengagement(monkeypatch, mocker, parked, fingerprint, engaged, can_valid, age, allowed):
  from openpilot.common import vehicle_parked
  monkeypatch.setattr(vehicle_parked, "car_state_parked", lambda sm: parked)
  params = mocker.Mock()
  params.get.return_value = "Hyundai Ioniq 9"
  sm = mocker.MagicMock()
  sm.logMonoTime = {"selfdriveState": time.monotonic_ns() - age}
  sm.valid = {"selfdriveState": True}
  sm.__getitem__.side_effect = {
    "selfdriveState": mocker.Mock(enabled=engaged),
    "carParams": mocker.Mock(carFingerprint=fingerprint),
    "carState": mocker.Mock(canValid=can_valid, vEgo=0),
  }.__getitem__
  assert can_start_check(sm, params) is allowed


# Independent of CAPTURE_SETTINGS so a dropped production key is caught.
TRACKED_SETTINGS = {**ADAS_SETTINGS, "EnableCornerRadar": 0, "CcncClusterDisplay": 0, "CcncTrafficBackground": 0, "HDPuse": 0}


@pytest.mark.parametrize("changed", [*TRACKED_SETTINGS, "CarSelected3"])
def test_cached_status_becomes_stale_after_connection_setting_changes(mocker, changed):
  settings = TRACKED_SETTINGS
  snapshot = result(status="match", context={"recognition": "recognized", "selectedConnection": "adas", "settings": settings})
  store = {RESULT_KEY: snapshot, "CarSelected3": "Hyundai Ioniq 9", CONNECTION_METHOD_PARAM: "adas", **settings}
  params = mocker.Mock()
  params.get.side_effect = store.get
  params.get_int.side_effect = store.get
  assert result_status(cached_result(params), 2000) == "설정 일치 / 방금"
  store[changed] = "MOCK" if changed == "CarSelected3" else store[changed] + 1
  assert result_status(cached_result(params), 2000) == "다시 점검 필요 / 방금"
  assert "stale" not in snapshot


def test_cached_adas_result_is_stale_after_stock_method_selected(mocker):
  snapshot = result(context={"recognition": "recognized", "selectedConnection": "adas", "settings": ADAS_SETTINGS})
  store = {RESULT_KEY: snapshot, "CarSelected3": "Hyundai Ioniq 9", CONNECTION_METHOD_PARAM: "adas", **ADAS_SETTINGS}
  params = mocker.Mock()
  params.get.side_effect = store.get
  params.get_int.side_effect = store.get
  assert cached_result(params) == snapshot
  store[CONNECTION_METHOD_PARAM] = "stock"
  assert cached_result(params)["stale"] is True
  snapshot["context"]["selectedConnection"] = "stock"
  assert cached_result(params) == snapshot
