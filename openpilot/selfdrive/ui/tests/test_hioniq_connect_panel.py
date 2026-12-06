from urllib.parse import parse_qs, urlsplit

import pyray as rl
import pytest

from openpilot.selfdrive.ui.hioniq_pairing import PairingState
from openpilot.selfdrive.ui.mici.layouts import hioniq_connect
from openpilot.selfdrive.ui.mici.layouts.hioniq_connect import HioniqConnectPanel
from openpilot.selfdrive.ui.mici.onroad import driving_overlay
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations, multilang


@pytest.fixture
def panel(monkeypatch, mocker):
  translations, _ = load_translations(TRANSLATIONS_DIR / "app_ko.po")
  monkeypatch.setattr(multilang, "_translations", translations)
  params = mocker.Mock()
  params.get_bool.return_value = True
  params.get.side_effect = lambda name: "first-token" if name == "HioniqBridgeToken" else None
  lookup = mocker.Mock(return_value="192.0.2.10")
  state = PairingState(params, started=lambda: False, lookup=lookup)
  texture = mocker.patch.object(hioniq_connect, "QRCodeTexture")
  qr = texture.return_value
  qr.quiet_zone_fraction = 4 / 49
  qr.render.side_effect = lambda _: bool(qr.set_data.call_args.args[0])
  labels = mocker.patch.object(hioniq_connect, "gui_label")
  unavailable = mocker.patch.object(hioniq_connect, "UnifiedLabel").return_value
  mocker.patch.object(rl, "draw_rectangle_rounded")
  mocker.patch.object(rl, "draw_rectangle_rec")
  clock = mocker.patch.object(rl, "get_time", return_value=10.0)
  widget = HioniqConnectPanel(state, setup_done=lambda: False, show_seconds=lambda: False, show_date=lambda: True)
  texture.assert_called_once_with(light_on_dark=True)
  return widget, params, lookup, qr, labels, unavailable, clock


def test_pairing_qr_and_app_only_copy(panel):
  widget, _, _, qr, labels, unavailable, _ = panel
  widget._render(rl.Rectangle(0, 0, 536, 240))

  link = urlsplit(qr.set_data.call_args.args[0])
  assert (link.scheme, link.netloc) == ("hioniq", "connect")
  assert parse_qs(link.query) == {"u": ["ws://192.0.2.10:8765/"], "t": ["first-token"]}
  rect = qr.render.call_args.args[0]
  assert (rect.y, rect.width, rect.height) == (0, 240, 240)
  assert labels.call_args_list[0].args[0].y == pytest.approx(rect.height * qr.quiet_zone_fraction)
  assert [call.args[1] for call in labels.call_args_list] == ["하이오닉 앱에서 스캔", "하이오닉"]
  assert all(call.args[0].x >= rect.x + rect.width for call in labels.call_args_list)
  unavailable.render.assert_not_called()


@pytest.mark.parametrize(("enabled", "message"), [
  (True, "Wi-Fi에 연결하면 QR이 나와요"),
  (False, "하이오닉 브리지를 켜면 QR이 나와요"),
])
def test_unavailable_qr_shows_pairing_guidance(panel, enabled, message):
  widget, params, lookup, qr, _, unavailable, _ = panel
  lookup.return_value = None
  params.get_bool.return_value = enabled
  widget._render(rl.Rectangle(0, 0, 536, 240))

  qr.set_data.assert_called_once_with(None)
  unavailable.set_text.assert_called_once_with(message)
  unavailable.render.assert_called_once()


def test_qr_refreshes_after_token_rotation(panel):
  widget, params, lookup, qr, _, _, clock = panel
  rect = rl.Rectangle(0, 0, 536, 240)
  widget._render(rect)
  params.get.side_effect = lambda name: "rotated-token" if name == "HioniqBridgeToken" else None
  clock.return_value = 10.5
  widget._render(rect)
  lookup.assert_called_once()
  assert parse_qs(urlsplit(qr.set_data.call_args.args[0]).query)["t"] == ["first-token"]

  clock.return_value = 11.0
  widget._render(rect)
  assert lookup.call_count == 2
  assert parse_qs(urlsplit(qr.set_data.call_args.args[0]).query)["t"] == ["rotated-token"]


@pytest.mark.parametrize("has_network", [True, False])
def test_unconfigured_driving_panel_draws_qr_or_unavailable_guidance(panel, mocker, has_network):
  widget, _, lookup, qr, labels, unavailable, _ = panel
  overlay = mocker.Mock()
  overlay.device_badge_bottom.return_value = 0
  widget._driving_overlay = overlay
  if not has_network:
    lookup.return_value = None

  rect = rl.Rectangle(0, 0, 536, 240)
  widget._render(rect)
  overlay.render.assert_called_once_with(rect)
  qr.render.assert_called_once()
  qr_rect = qr.render.call_args.args[0]
  assert qr_rect.width == qr_rect.height == 94
  assert qr_rect.x + qr_rect.width <= 396
  assert qr_rect.y + qr_rect.height <= 144

  if has_network:
    link = urlsplit(qr.set_data.call_args.args[0])
    assert parse_qs(link.query) == {"u": ["ws://192.0.2.10:8765/"], "t": ["first-token"]}
    assert [call.args[1] for call in labels.call_args_list] == ["하이오닉 앱에서 스캔", "하이오닉"]
    assert all(call.args[0].x + call.args[0].width < qr_rect.x for call in labels.call_args_list)
    unavailable.render.assert_not_called()
  else:
    qr.set_data.assert_called_once_with(None)
    unavailable.set_text.assert_called_once_with("Wi-Fi에 연결하면 QR이 나와요")
    unavailable.render.assert_called_once()


def test_driving_progress_waits_until_pairing_panel_is_gone(panel, mocker):
  widget, _, _, qr, _, _, clock = panel
  mocker.patch.object(driving_overlay, "ui_state", mocker.Mock(started=True, engaged=False))
  for name in ("HudRenderer", "AlertRenderer", "TrafficLight", "DriverPreview"):
    mocker.patch.object(driving_overlay, name)
  overlay = driving_overlay.DrivingOverlay()
  overlay._hud.device_badge_bottom.return_value = 0
  overlay._alerts.will_render.return_value = (None, False)
  widget._driving_overlay = overlay
  mocker.patch.object(driving_overlay, "calibration_percent", return_value=42)
  progress = mocker.patch.object(driving_overlay, "draw_calibration_progress")
  rect = rl.Rectangle(0, 0, 536, 240)

  widget._render(rect)

  qr.render.assert_called_once()
  progress.assert_not_called()
  overlay._hud.render.assert_called_once()

  widget._setup_done = lambda: True
  clock.return_value += 1.0
  widget._render(rect)

  qr.render.assert_called_once()
  progress.assert_called_once_with(rect, 42)
