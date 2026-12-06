import json
import time

import pytest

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
  params.get.return_value = json.dumps(result()).encode()
  assert cached_result(params) == result()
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
