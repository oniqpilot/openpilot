import os
import sys
from types import SimpleNamespace

import pyray as rl
import pytest

from openpilot.system.ui.lib.multilang import Multilang


@pytest.mark.parametrize(("language", "expected"), [
  ("en", ("Connecting", "Remote check 1:30", "Ending check", "Stop remote check")),
  ("ko", ("원격 점검 연결 중", "원격 점검 1:30", "원격 연결 종료 중", "원격 점검 끄기")),
])
def test_remote_check_overlay_renders_the_selected_language(monkeypatch, mocker, language, expected):
  from openpilot.selfdrive.ui.mici.layouts.settings import hioniq

  translations = Multilang()
  translations.change_language(language, persist=False)
  monkeypatch.setattr(hioniq, "tr", translations.tr)
  monkeypatch.setattr(hioniq, "boot_time", lambda: 100)
  mocker.patch.object(rl, "draw_rectangle_rounded")
  label = mocker.patch.object(hioniq, "gui_label")
  overlay = hioniq.RemoteDebugStopOverlay()
  overlay._visible = True
  try:
    for index, state in enumerate(("joining", "connected", "stopping")):
      label.reset_mock()
      overlay._status = {"state": state, "deadline": 190}
      overlay.render()
      assert label.call_args_list[0].args[1] == expected[index]
      assert [call.args[1] for call in label.call_args_list[1:]] == ([] if state == "stopping" else [expected[3]])
  finally:
    overlay._executor.shutdown(wait=True)


@pytest.mark.parametrize(("language", "address_label", "approval_label"), [
  ("en", "Remote check address", "Park and approve"),
  ("ko", "원격 점검 주소", "주차 확인 · 연결 승인"),
])
def test_remote_check_approval_card_renders_the_selected_language(monkeypatch, mocker, language, address_label, approval_label):
  from openpilot.selfdrive.ui.mici.layouts.settings import hioniq

  translations = Multilang()
  translations.change_language(language, persist=False)
  monkeypatch.setattr(hioniq, "tr", translations.tr)
  monkeypatch.setattr(hioniq, "ui_state", SimpleNamespace(started=False))
  mocker.patch.object(hioniq.gui_app, "font")
  mocker.patch.object(hioniq.BigButton, "_load_images")
  mocker.patch.object(hioniq, "boot_time", side_effect=[100, 101])
  address = "192.0.2.10:8443"
  mocker.patch.object(hioniq, "setup_authority", return_value=address)
  mocker.patch.object(hioniq, "_remote_debug_status", side_effect=[
    {"can_approve": False},
    {"can_approve": True, "pairing_code": "123456"},
  ])

  card = hioniq._RemoteDebugApproval()
  try:
    card._update_state()
    assert (card.get_text(), card.get_value()) == (address_label, address)
    card._update_state()
    assert (card.get_text(), card.get_value()) == (approval_label, "123456")
  finally:
    card._executor.shutdown(wait=True)


@pytest.mark.parametrize(("language", "expected"), [
  ("en", ("Detection off", "No signal", "Paused", "Red", "Green", "Mixed signals",
          "Departure held", "Stop request", "Stop, no assist")),
  ("ko", ("감지 꺼짐", "신호 없음", "감지 일시 정지", "빨강", "초록", "신호 혼재",
          "출발 보류", "정지 요청", "정지 요청·미제어")),
])
def test_signal_status_renders_the_selected_language(monkeypatch, mocker, language, expected):
  from openpilot.selfdrive.ui.mici.onroad import traffic_light

  translations = Multilang()
  translations.change_language(language, persist=False)
  monkeypatch.setattr(traffic_light, "tr", translations.tr)
  monkeypatch.setattr(traffic_light, "ui_state", SimpleNamespace(CP=None, sm=None, started_frame=0))
  for method in ("draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex", "draw_line_ex",
                 "draw_rectangle", "draw_circle"):
    mocker.patch.object(rl, method)
  label = mocker.patch.object(traffic_light, "gui_label")
  status = mocker.patch.object(traffic_light, "traffic_light_status")
  widget = traffic_light.TrafficLight()
  widget._detect_mode = SimpleNamespace(refresh=lambda _: 2)
  for key, translated in zip(("off", "idle", "paused", "red", "green", "mixed", "departure_veto", "stop", "stop_uncontrolled"),
                             expected, strict=True):
    status.return_value = key
    widget._render(rl.Rectangle(0, 0, 536, 240))
    assert label.call_args.args[1] == translated


@pytest.mark.skipif(sys.platform != "darwin" and not os.environ.get("DISPLAY"),
                    reason="needs a display for a hidden raylib window")
def test_english_status_labels_fit_the_compact_hud(monkeypatch):
  from openpilot.selfdrive.ui.mici.onroad.traffic_light import STATUS_LABELS
  from openpilot.system.ui.lib.application import FontWeight, gui_app
  from openpilot.system.ui.lib.text_measure import measure_text_cached

  flags = rl.set_config_flags
  monkeypatch.setattr(rl, "set_config_flags", lambda value: flags(value | rl.ConfigFlags.FLAG_WINDOW_HIDDEN))
  gui_app.init_window("compact status translations", font_weights=(FontWeight.DISPLAY,))
  try:
    font = gui_app.font(FontWeight.DISPLAY)
    for label, _ in STATUS_LABELS.values():
      assert measure_text_cached(font, label, 22).x <= 186
  finally:
    gui_app.close()
