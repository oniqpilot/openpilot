from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from openpilot.oniq.settings import ui as settings_ui
from openpilot.oniq.update.tests.fakes import FakeSM
from openpilot.selfdrive.hioniq import link_identity
from openpilot.selfdrive.ui.mici.layouts.settings import hioniq


@pytest.fixture(autouse=True)
def untranslated(monkeypatch):
  monkeypatch.setattr(hioniq, "tr", lambda text: text)


@pytest.fixture
def link(tmp_path, monkeypatch):
  directory = tmp_path / "link"
  monkeypatch.setattr(link_identity, "default_directory", lambda: directory)
  return link_identity.ensure(directory, had_token=True)


@pytest.fixture
def page(link):
  """The page's logic without the rendering stack."""
  page = object.__new__(hioniq.HioniqLayoutMici)
  page.__dict__.update(_next_refresh=0, _making=None, _problem="", _params=Mock(),
                       **{name: Mock() for name in ("_bridge", "_video", "_qr", "_status", "_address", "_new_code")})
  page._params.get.return_value = {"state": "serving", "addr": "192.168.1.12"}
  return page


def manager(running, alive=True):
  processes = [SimpleNamespace(name="ui", running=True), SimpleNamespace(name="hioniq_bridged", running=running)]
  return SimpleNamespace(started=False, sm=type("SM", (dict,), {"alive": {"managerState": alive}})(managerState=SimpleNamespace(processes=processes)))


def make_new_code(page):
  page._make_new_code()
  page._making.join(5)


def refresh(page, enabled=True, addr="192.168.1.12", running=True):
  page._next_refresh = 0
  page._params.get_bool.return_value = enabled
  with patch.object(hioniq.NavScroller, "_update_state"), patch.object(hioniq, "iface_ipv4", return_value=addr), \
       patch.object(hioniq, "ui_state", manager(running)):
    page._update_state()
  return page._qr.set_url.call_args.args[0]


@pytest.mark.parametrize("addr", [None, "", "0.0.0.0", "not-an-address", "::1"])
def test_qr_requires_specific_ipv4(addr, link):
  assert hioniq.pairing_code(addr, link) is None


def test_qr_is_text_for_the_apps_own_scanner_and_no_link(link):
  code = hioniq.pairing_code("192.168.1.24", link)
  assert code == f"HIONIQ2:192.168.1.24:8767:{link.secret}:{link.pin}"
  assert "//" not in code and len(code) < 106  # QR version 5, level M at most: readable from the driver's seat
  assert hioniq.pairing_code("192.168.1.24", None) is None


def test_status_is_what_a_running_bridge_says_parked_or_not_and_never_a_stale_one():
  assert hioniq.bridge_status({"state": "serving", "clients": 2}, True, True) == "Connected phones: 2"
  assert hioniq.bridge_status({"state": "serving", "clients": 2}, True, False) == "Starting"
  assert hioniq.bridge_status({"state": "retry"}, True, True) == "Could not open the connection, trying again"
  assert hioniq.bridge_status({"state": "serving", "clients": 2}, False, True) == "Hioniq bridge is off"
  assert hioniq.bridge_status({"state": "cpu"}, True, False) == "Stopped for this drive: high CPU use"
  assert hioniq.bridge_status({"state": "serving", "clients": 0}, True, True) == "Waiting for a connection"


def test_no_qr_while_the_bridge_is_off(page):
  assert refresh(page, enabled=False) is None
  assert not page._video.set_enabled.call_args.args[0]()


@pytest.mark.parametrize("bridge,on,car,allowed", [
  (True, False, None, True), (True, False, {}, True),  # car off, P
  (True, False, {"gear": "drive"}, False), (True, False, {"speed": 0.3}, False), (True, False, {"gear": "unknown"}, False),
  (True, False, {"car_age_s": 1.0}, False),
  (True, True, {"gear": "drive"}, True),  # once on it can always be switched off
  (False, False, {}, False), (False, True, None, False)])
def test_the_road_video_is_switched_on_only_with_the_car_off_or_in_p(page, monkeypatch, bridge, on, car, allowed):
  refresh(page)
  page._next_refresh = 0
  page._params.get_bool.side_effect = {"HioniqFrame": bridge, "HioniqRoadVideo": on}.__getitem__
  with patch.object(hioniq.NavScroller, "_update_state"), patch.object(hioniq, "iface_ipv4", return_value=None), \
       patch.object(hioniq, "ui_state", manager(True)):
    page._update_state()
  sm = FakeSM(started=car is not None, ignition=car is not None, **(car or {}))
  monkeypatch.setattr(settings_ui, "ui_state", SimpleNamespace(started=car is not None, engaged=False, sm=sm, CP=None, has_longitudinal_control=False))
  assert bool(page._video.set_enabled.call_args.args[0]()) is allowed


def test_no_qr_without_an_identity(page, link):
  assert refresh(page) == hioniq.pairing_code("192.168.1.12", link)
  link.pem.unlink()
  assert refresh(page) is None
  assert not link.pem.exists()  # only the bridge makes one
  page._new_code.set_enabled.assert_called_with(False)


def test_new_code_is_asked_for_first_and_then_ends_every_pairing(page, link):
  before = refresh(page)
  with patch.object(hioniq, "BigConfirmationDialog") as dialog, patch.object(hioniq, "gui_app"):
    page._ask_new_code()
  assert refresh(page) == before  # nothing yet
  dialog.call_args.args[2]()
  page._making.join(5)
  after = link_identity.load(link.directory)
  assert after.secret != link.secret and after.pin == link.pin and not after.legacy
  assert refresh(page) == hioniq.pairing_code("192.168.1.12", after) != before


def test_new_code_that_could_not_be_stored_says_so(page, link):
  with patch.object(link_identity, "new_secret", side_effect=OSError(28, "no space")), patch.object(hioniq, "gui_app") as app, \
       patch.object(hioniq, "BigDialog") as dialog:
    make_new_code(page)
    app.push_widget.assert_not_called()  # the screen's own thread shows it
    refresh(page)
    refresh(page)
  assert "could not be stored" in dialog.call_args.args[1]
  app.push_widget.assert_called_once()
  assert link_identity.load(link.directory) == link


def test_new_code_that_a_power_cut_could_undo_says_that_instead(page, link):
  with patch.object(link_identity, "_sync", side_effect=OSError(5, "io")), patch.object(hioniq, "gui_app"), \
       patch.object(hioniq, "BigDialog") as dialog:
    make_new_code(page)
    shown = refresh(page)
  assert "may be lost" in dialog.call_args.args[1]
  assert shown == hioniq.pairing_code("192.168.1.12", link_identity.load(link.directory)) != hioniq.pairing_code("192.168.1.12", link)


def test_the_screen_goes_on_while_the_bridge_holds_the_lock(page, link):
  with link_identity._locked(link.directory):
    page._make_new_code()
    assert refresh(page) == hioniq.pairing_code("192.168.1.12", link)
    page._new_code.set_enabled.assert_called_with(False)
  page._making.join(5)
  assert refresh(page) != hioniq.pairing_code("192.168.1.12", link)


def test_a_parked_connection_is_shown_and_a_killed_bridge_is_not(page):
  page._params.get.return_value = {"state": "serving", "addr": "192.168.1.12", "clients": 1}
  refresh(page)
  page._status.set_value.assert_called_with("Connected phones: 1")
  refresh(page, running=False)
  page._status.set_value.assert_called_with("Starting")
  with patch.object(hioniq, "ui_state", manager(True, alive=False)):
    assert not hioniq.bridge_runs()


def test_hidden_screen_forgets_the_qr_texture():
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
