from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui.mici.onroad import alert_renderer
from openpilot.system.ui.lib.multilang import multilang


@pytest.mark.parametrize(("received_at_frame", "enabled", "expected"), [
  (9, False, ("openpilot 사용 불가", "시작 대기 중")),
  (10, True, ("즉시 차량을 직접 제어하세요", "시스템이 응답하지 않습니다")),
  (10, False, ("시스템이 응답하지 않습니다", "기기를 재부팅하세요")),
], ids=("awaiting-startup", "takeover", "reboot"))
def test_mici_fallback_alerts_in_korean(monkeypatch, received_at_frame, enabled, expected):
  previous_language = multilang.language
  monkeypatch.setattr(alert_renderer, "TICI", True)
  monkeypatch.setattr(alert_renderer, "time", SimpleNamespace(monotonic=lambda: 16.0))
  monkeypatch.setattr(alert_renderer, "ui_state", SimpleNamespace(started_frame=10, started_time=10.0))

  class SubMaster:
    updated = {"selfdriveState": False}
    recv_frame = {"selfdriveState": received_at_frame}
    recv_time = {"selfdriveState": 10.0}

    def __getitem__(self, key):
      assert key == "selfdriveState"
      return SimpleNamespace(enabled=enabled, alertSize=0)

  try:
    multilang.change_language("ko", persist=False)
    renderer = object.__new__(alert_renderer.AlertRenderer)
    alert = renderer.get_alert(SubMaster())
    assert alert is not None
    assert (alert.text1, alert.text2) == expected
  finally:
    multilang.change_language(previous_language, persist=False)
