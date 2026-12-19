from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import pytest

from openpilot.selfdrive.ui.mici.layouts.settings import hioniq


@pytest.fixture(autouse=True)
def untranslated(monkeypatch):
  monkeypatch.setattr(hioniq, "tr", lambda text: text)


@pytest.mark.parametrize("addr", [None, "", "0.0.0.0", "not-an-address", "::1"])
def test_qr_requires_specific_ipv4(addr):
  assert hioniq.connect_url(addr, "secret") is None


def test_qr_uses_legacy_app_format_and_escapes_token():
  url = hioniq.connect_url("192.168.1.24", "a/b?&+=test")
  assert isinstance(url, str)
  parsed = urlparse(url)
  assert (parsed.scheme, parsed.netloc) == ("hioniq", "connect")
  assert parse_qs(parsed.query) == {"u": ["ws://192.168.1.24:8765/"], "t": ["a/b?&+=test"]}
  assert hioniq.connect_url("192.168.1.24", "") is None


def test_bridge_status_ignores_stale_serving_after_car_off():
  assert hioniq.bridge_status({"state": "serving", "clients": 2}, True, False) == "Starts when the car is on"
  assert hioniq.bridge_status({"state": "serving", "clients": 2}, False, True) == "Hioniq bridge is off"
  assert hioniq.bridge_status({"state": "cpu"}, True, False) == "Stopped for this drive: high CPU use"
  assert hioniq.bridge_status({"state": "serving", "clients": 0}, True, True) == "Waiting for a connection"


def test_disabled_bridge_does_not_generate_token_or_qr():
  panel = SimpleNamespace(_next_refresh=0, _params=Mock(), _bridge=Mock(), _video=Mock(), _qr=Mock(), _status=Mock(),
                          _address=Mock(), _token=Mock(), _reveal_token=True)
  panel._params.get_bool.return_value = False
  panel._params.get.return_value = {"state": "serving", "addr": "192.168.1.12"}
  with patch.object(hioniq.NavScroller, "_update_state"), patch.object(hioniq, "ensure_token") as token, \
       patch.object(hioniq, "iface_ipv4", return_value="192.168.1.12"), patch.object(hioniq, "ui_state"):
    # Use an actual instance for super(), without initializing the rendering stack.
    instance = object.__new__(hioniq.HioniqLayoutMici)
    instance.__dict__.update(panel.__dict__)
    instance._update_state()
  token.assert_not_called()
  panel._video.set_enabled.assert_called_once_with(False)
  panel._qr.set_url.assert_called_once_with(None)
  panel._token.set_value.assert_called_once_with("tap to show")
  panel._token.set_enabled.assert_called_once_with(False)


def test_hidden_screen_forgets_token_and_qr_texture():
  panel = object.__new__(hioniq.HioniqLayoutMici)
  panel._reveal_token = True
  panel._token = Mock()
  with patch.object(hioniq.NavScroller, "hide_event"):
    panel.hide_event()
  assert panel._reveal_token is False
  panel._token.set_value.assert_called_once_with("tap to show")

  qr = object.__new__(hioniq.PairingQR)
  qr._texture = SimpleNamespace(id=1)
  qr._url = "secret"
  with patch.object(hioniq.rl, "unload_texture") as unload, patch.object(hioniq.Widget, "hide_event"):
    qr.hide_event()
  unload.assert_called_once()
  assert qr._url is None and qr._texture is None


def test_display_id_fallback_is_local_only(tmp_path, monkeypatch):
  from openpilot.selfdrive.ui.mici.layouts.settings.device import device_layout as device
  monkeypatch.setattr(device.Paths, "persist_root", lambda: str(tmp_path))
  saved = tmp_path / "comma" / "dongle_id"
  saved.parent.mkdir()
  assert device.display_dongle_id(None) == "N/A"
  saved.write_text("0123456789abcdef\n")
  assert device.display_dongle_id(device.UNREGISTERED_DONGLE_ID) == "0123456789abcdef"
  assert device.display_dongle_id("active") == "active"
  saved.write_text("bad")
  assert device.display_dongle_id(None) == "N/A"
