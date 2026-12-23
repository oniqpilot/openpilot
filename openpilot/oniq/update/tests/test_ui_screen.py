"""The update screens driven like the device: real stock mici widgets in an offscreen window, taps as mouse events.

What is replaced: the vehicle check (no car on a desk), the launcher's install check for the staged build (no finalized
overlay here) and the SIGUSR1 to updated. Everything else (params, the request handshake, the apply request) is real.
"""
import json
import time
from pathlib import Path

import pytest

INSTALLED, REMOTE, NEWER = "1" * 40, "2" * 40, "3" * 40


@pytest.fixture(scope="module")
def ui():
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.common.params import Params
  with pytest.MonkeyPatch.context() as patch, OpenpilotPrefix():
    patch.setenv("OFFSCREEN", "1")
    import raylib_nb as rl
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    from openpilot.selfdrive.ui.ui_state import ui_state
    from openpilot.system.ui.lib.application import gui_app
    # Earlier UI imports can leave the singleton attached to a different params prefix.
    patch.setattr(ui_state, "params", Params())
    from openpilot.system.ui.lib.multilang import multilang
    patch.setattr(multilang, "_params", Params())
    previous_language = multilang.language
    multilang.change_language("en")
    gui_app.init_window("oniq update tests", fps=60)
    driver = Driver(gui_app, ui_state)
    try:
      yield driver
    finally:
      gui_app.close()
      multilang.change_language(previous_language)


class Driver:
  def __init__(self, gui_app, ui_state):
    from openpilot.system.ui.widgets import Widget

    class Root(Widget):
      def _render(self, rect):
        pass

    self.app, self.state, self.params = gui_app, ui_state, ui_state.params
    self.root = Root()
    gui_app.push_widget(self.root)
    self._frames = gui_app.render()

  def frames(self, n: int = 1):
    for _ in range(n):
      self.state.update()
      next(self._frames)

  def reset(self):
    while len(self.app._nav_stack) > 1:
      self.app.pop_widget()
    self.app._nav_stack_ticks.clear()

  def show(self, widget, scroll_to=None):
    if not self.app.widget_in_stack(widget):
      self.app.push_widget(widget)
      self.frames(3)
    if scroll_to is not None:
      widget._scroller._layout()
      first = widget._scroller.items[0]
      widget._scroller.scroll_panel.set_offset(first.rect.x - scroll_to.rect.x)
    self.frames(20)  # the push animation settles
    return widget

  def tap(self, widget, between=None):
    from openpilot.system.ui.lib.application import MouseEvent, MousePos
    r = widget.rect
    pos = MousePos(r.x + r.width / 2, r.y + r.height / 2)
    self.app._mouse._events.append(MouseEvent(pos, 0, True, False, True, time.monotonic()))  # t: a long press starts from it
    self.frames(2)
    if between is not None:
      between()
      self.frames(1)
    self.app._mouse._events.append(MouseEvent(pos, 0, False, True, False, time.monotonic()))
    self.frames(3)


@pytest.fixture
def screen(ui, monkeypatch):
  from openpilot.oniq.update import home, parked
  from openpilot.oniq.update.release_info import Release
  from openpilot.oniq.update.policy import ONIQ_CHANNEL
  from openpilot.oniq.update.ui import model, prompt
  from openpilot.oniq.update.ui import screen as screen_mod

  # These interaction scenarios intentionally model 1.0.1 -> 1.0.2.
  # Actual manifest rendering has separate integration coverage below.
  release = Release("1.0.1", ONIQ_CHANNEL, "openpilot v1.0", ())
  monkeypatch.setattr(screen_mod, "local_release", lambda: release)
  monkeypatch.setattr(home, "local_release", lambda: release)
  monkeypatch.setattr(prompt, "local_release", lambda: release)
  ui.reset()
  for key in ("OniqUpdaterPass", "OniqNewRelease", "OniqUpdateRequest", "OniqUpdateApplyRequest", "OniqUpdateAuto",
              "UpdaterState", "UpdateFailedCount", "LastUpdateException", "DoReboot", "DisableUpdates"):
    ui.params.remove(key)
  ui.params.put("Version", "1.0.1", block=True)
  ui.params.put("GitBranch", ONIQ_CHANNEL, block=True)
  ui.params.put("GitCommit", INSTALLED, block=True)
  ui.params.put("UpdaterState", "idle", block=True)

  state = {"allowed": True, "staged": None, "signals": 0}

  class FakeCheck:
    def __call__(self, pick):
      return state["staged"]

    def fresh(self, pick):
      return state["staged"]

  monkeypatch.setattr(parked, "update_allowed", lambda sm, params: state["allowed"])
  monkeypatch.setattr(screen_mod, "staged_check", FakeCheck())
  monkeypatch.setattr(screen_mod, "signal_updater", lambda: state.__setitem__("signals", state["signals"] + 1))
  monkeypatch.setattr(screen_mod, "system_time_valid", lambda: True)
  monkeypatch.setattr(screen_mod, "apply_controller", screen_mod.ApplyController())
  monkeypatch.setattr(prompt, "_prompt", None)
  assert model.effective_pick() == ONIQ_CHANNEL

  class S:
    mod, ui_, channel = screen_mod, ui, ONIQ_CHANNEL

    @staticmethod
    def passed(remote, release=None):
      ui.params.put("OniqUpdaterPass", {"pick": ONIQ_CHANNEL, "ok": True, "done": 0, "remote": remote}, block=True)
      if release:
        ui.params.put("OniqNewRelease", {"branch": ONIQ_CHANNEL, "commit": remote, **release}, block=True)

    @staticmethod
    def stage(commit=REMOTE, version="1.0.2"):
      state["staged"] = {"branch": ONIQ_CHANNEL, "commit": commit, "version": version, "notes": ["새 기능"], "prebuilt": True}

    @staticmethod
    def allow(allowed: bool):
      state["allowed"] = allowed

    @staticmethod
    def signals() -> int:
      return state["signals"]

  return S


def layout(screen):
  return screen.ui_.show(screen.mod.OniqUpdateLayout())


def primary(screen, view_layout):
  screen.ui_.show(view_layout, scroll_to=view_layout._primary_btn)
  return view_layout._primary_btn


@pytest.mark.parametrize("setup, status, action, text", [
  ("none", "Not checked yet", "check", "check now"),
  ("missing", "No update to download", "check", "check now"),
  ("current", "Up to date", "check", "check now"),
  ("new", "New version available", "fetch", "download"),
  ("ready", "Update ready - reboot to apply", "install", "Install update"),
])
def test_the_card_and_its_one_button(screen, setup, status, action, text):
  if setup == "missing":
    screen.passed(None)
  elif setup == "current":
    screen.passed(INSTALLED)
  elif setup == "new":
    screen.passed(REMOTE, {"version": "1.0.2", "notes": ["새 기능"]})
  elif setup == "ready":
    screen.passed(REMOTE)
    screen.stage()
  v = layout(screen)
  assert v._card._status.text == status  # the card's headline (the version and first note are on their own rows)
  assert (v._primary_btn.action, v._primary_btn.text) == (action, text)


def test_a_missing_channel_offers_no_download(screen):
  screen.passed(None)
  v = layout(screen)
  assert not v._card.view.can_fetch and not v._card.view.can_reboot
  screen.ui_.tap(primary(screen, v))
  request = screen.ui_.params.get("OniqUpdateRequest")
  assert request["kind"] == "check" and request["pick"] == screen.channel  # only ever the one channel
  assert screen.signals() == 1


def test_download_tap_sends_a_fetch_request_and_wakes_updated(screen):
  screen.passed(REMOTE, {"version": "1.0.2"})
  v = layout(screen)
  screen.ui_.tap(primary(screen, v))
  request = screen.ui_.params.get("OniqUpdateRequest")
  assert (request["kind"], request["pick"], request["commit"]) == ("fetch", screen.channel, REMOTE)  # the offer on screen
  assert screen.signals() == 1
  assert v._primary_btn.text == "Downloading..." and v._primary_btn.action is None  # no second tap while it runs


def test_reboot_to_apply_asks_the_manager_for_exactly_the_staged_build(screen):
  screen.passed(REMOTE)
  screen.stage()
  v = layout(screen)
  screen.ui_.tap(primary(screen, v))
  request = screen.ui_.params.get("OniqUpdateApplyRequest")
  assert (request["branch"], request["commit"]) == (screen.channel, REMOTE)
  assert not screen.ui_.params.get_bool("DoReboot")  # the manager sets it, after its own vehicle check


def test_reboot_to_apply_is_disabled_unless_parked_or_off(screen):
  screen.passed(REMOTE)
  screen.stage()
  screen.allow(False)
  v = layout(screen)
  assert v._primary_btn.action == "install" and not v._primary_btn.enabled
  screen.ui_.tap(primary(screen, v))
  assert screen.ui_.params.get("OniqUpdateApplyRequest") is None


def test_a_build_that_changes_under_the_finger_is_not_applied(screen):
  screen.passed(REMOTE)
  screen.stage()
  v = layout(screen)
  button = primary(screen, v)

  def restage():
    screen.stage(commit=NEWER)
    v._show(screen.mod.current_view())
  screen.ui_.tap(button, between=restage)
  assert screen.ui_.params.get("OniqUpdateApplyRequest") is None


def test_update_method_is_manual_until_the_user_switches_it(screen):
  v = layout(screen)
  toggle = v._mode_toggle
  assert not screen.ui_.params.get_bool("OniqUpdateAuto") and toggle.value == "check, then download"
  screen.ui_.show(v, scroll_to=toggle)
  screen.ui_.tap(toggle)
  assert screen.ui_.params.get_bool("OniqUpdateAuto") and toggle.value == "download automatically"
  screen.ui_.tap(toggle)
  assert not screen.ui_.params.get_bool("OniqUpdateAuto")


def test_the_channel_picker_lists_only_the_update_channel_and_asks_for_a_check(screen):
  v = layout(screen)
  screen.ui_.show(v, scroll_to=v._channel_btn)
  screen.ui_.tap(v._channel_btn)
  picker = screen.ui_.app.get_active_widget()
  assert isinstance(picker, screen.mod.ChannelPicker)
  assert [b.text for b in picker._scroller.items] == ["Release"]
  screen.ui_.frames(20)
  screen.ui_.tap(picker._scroller.items[0])
  screen.ui_.frames(30)
  request = screen.ui_.params.get("OniqUpdateRequest")
  assert (request["kind"], request["pick"]) == ("check", screen.channel)


def test_the_screen_holds_the_lease_while_it_is_shown(screen):
  from openpilot.oniq.update.parked import SCREEN_KEY, screen_params
  v = layout(screen)
  assert screen_params().get(SCREEN_KEY) is not None
  screen.ui_.app.pop_widget()
  v.hide_event()
  assert screen_params().get(SCREEN_KEY) is None


def test_the_device_entry_names_the_brand_and_the_version(screen):
  screen.passed(REMOTE, {"version": "1.0.2"})
  entry = screen.mod.OniqUpdateBigButton()
  assert entry.text in ("오닉파일럿", "ONIQPILOT") and entry.value == "Version 1.0.1" and entry.has_update
  screen.passed(INSTALLED)
  entry._refresh()
  assert not entry.has_update


def test_the_parked_question_opens_only_over_the_main_layout(screen):
  from openpilot.oniq.update.ui import prompt
  from openpilot.system.ui.widgets import Widget
  screen.passed(REMOTE)
  screen.stage()
  ui = screen.ui_
  main = ui.root
  tick = prompt.PromptTick(main)
  class Other(Widget):
    def _render(self, rect):
      pass
  ui.app.push_widget(Other())  # something else on top: no question
  tick()
  assert not isinstance(ui.app.get_active_widget(), prompt.UpdatePrompt)
  ui.app.pop_widget()
  tick._next = 0.0
  tick()
  assert isinstance(ui.app.get_active_widget(), prompt.UpdatePrompt)


def test_later_closes_the_question_and_it_does_not_come_back_for_that_build(screen):
  from openpilot.oniq.update.apply import Phase
  from openpilot.oniq.update.ui import prompt
  screen.passed(REMOTE)
  screen.stage()
  ui = screen.ui_
  prompt.open_prompt()
  question = ui.app.get_active_widget()
  ui.frames(30)
  assert "1.0.2" in question._card._ready.text
  ui.show(question, scroll_to=question._later_btn)
  ui.tap(question._later_btn)
  ui.frames(40)
  assert screen.mod.apply_controller.phase() != Phase.PROMPTED
  assert ui.params.get("OniqUpdateApplyRequest") is None


def test_update_now_asks_the_manager_for_the_staged_build(screen):
  from openpilot.oniq.update.ui import prompt
  screen.passed(REMOTE)
  screen.stage()
  ui = screen.ui_
  prompt.open_prompt()
  question = ui.app.get_active_widget()
  ui.frames(30)  # the ready line is drawn: the build the buttons act on is the one shown
  ui.show(question, scroll_to=question._now_btn)
  ui.tap(question._now_btn)
  assert ui.params.get("OniqUpdateApplyRequest")["commit"] == REMOTE


def test_the_question_closes_by_itself_when_driving(screen):
  from openpilot.oniq.update.ui import prompt
  screen.passed(REMOTE)
  screen.stage()
  ui = screen.ui_
  prompt.open_prompt()
  question = ui.app.get_active_widget()
  ui.frames(10)
  screen.allow(False)
  question._next_poll = 0.0
  ui.frames(60)
  assert not ui.app.widget_in_stack(question)


def test_no_question_without_a_ready_build_or_while_driving(screen):
  from openpilot.oniq.update.ui import prompt
  prompt.open_prompt()
  assert not isinstance(screen.ui_.app.get_active_widget(), prompt.UpdatePrompt)
  screen.stage()
  screen.allow(False)
  prompt.open_prompt()
  assert not isinstance(screen.ui_.app.get_active_widget(), prompt.UpdatePrompt)


def test_the_offroad_alert_names_the_staged_build_and_a_tap_asks_instead_of_rebooting(screen, monkeypatch):
  from openpilot.common.hardware import HARDWARE
  from openpilot.oniq.update.ui import prompt
  from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import MiciOffroadAlerts
  monkeypatch.setattr(HARDWARE, "reboot", lambda *a, **k: pytest.fail("the alert must not reboot"))
  screen.passed(REMOTE)
  screen.stage()
  alerts = screen.ui_.show(MiciOffroadAlerts())
  screen.ui_.frames(70)  # the params thread samples every second
  item = next(i for i in alerts.alert_items if i.alert_data.key == "UpdateAvailable")
  assert item.alert_data.visible and "1.0.1 -> 1.0.2" in item.alert_data.text
  screen.ui_.tap(item)
  assert isinstance(screen.ui_.app.get_active_widget(), prompt.UpdatePrompt)


def test_the_stock_software_screen_has_no_update_buttons(ui):
  from openpilot.selfdrive.ui.mici.layouts.settings import software
  page = software.SoftwareLayoutMici()
  kinds = {type(w) for w in page._scroller.items}
  assert not kinds & {software.CheckUpdateButton, software.InstallUpdateButton, software.TargetBranchButton}


def test_home_shows_the_release_line_on_the_channel(screen):
  from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
  page = screen.ui_.show(MiciHomeLayout())
  assert page._version_text == "Release 1.0.1"
  screen.ui_.params.put("GitBranch", "master", block=True)
  assert MiciHomeLayout()._get_version_text() == "1.0.1"  # stock text off the channel


def test_device_home_rows(screen, monkeypatch):
  from openpilot.selfdrive.ui.mici.layouts import home
  screen.ui_.params.put("GitBranch", "oniq-device", block=True)
  monkeypatch.setattr(home, "iface_ipv4", lambda iface: "192.168.1.23")
  page = screen.ui_.show(home.MiciHomeLayout())
  page._wake_start = None
  screen.ui_.frames(2)
  assert page._version_text == "Release 1.0.1"
  assert page._ip_label.text == "192.168.1.23"
  rows = [page._openpilot_label, page._version_label, page._ip_label]
  assert [row.font_size for row in rows] == [72, 30, 26]
  assert [row.rect.y - page.rect.y for row in rows] == [14, 100, 142]
  monkeypatch.setattr(home, "iface_ipv4", lambda iface: None)
  page._next_ip_refresh = 0
  screen.ui_.frames(2)
  assert page._ip_label.text == home.tr("No Wi-Fi")


def test_home_shortcuts(screen):
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
  from openpilot.selfdrive.ui.mici.layouts.settings.settings import SettingsLayout
  from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import HioniqLayoutMici
  from openpilot.system.ui.lib.application import MousePos
  ui = screen.ui_
  ui.params.put_bool("HioniqFrame", False, block=True)  # even an explicit OFF can reach its connection switch
  page = ui.show(MiciHomeLayout())
  settings = SettingsLayout()
  hits, alerts = [], [0]
  page.set_callbacks(on_settings=lambda: hits.append("settings"), on_alerts=lambda: hits.append("alerts"),
                     alert_count_callback=lambda: alerts[0], on_hioniq=settings.show_hioniq)
  ui.frames(2)
  assert page._symbol_rect is not None
  # a press that starts on one target and ends on another opens nothing
  symbol = MousePos(page._symbol_rect.x + 5, page._symbol_rect.y + 5)
  for start, end in ((MousePos(10, 20), symbol), (symbol, MousePos(10, 20))):
    page._handle_mouse_press(start)
    page._handle_mouse_release(end)
  ui.frames(2)
  assert not hits
  assert ui.app.get_active_widget() is page
  ui.tap(page._alerts_pill)  # no pill is drawn without alerts: the corner opens settings
  alerts[0] = 1
  ui.tap(page._alerts_pill)
  ui.tap(page)
  assert hits == ["settings", "alerts", "settings"]
  ui.tap(SimpleNamespace(rect=page._symbol_rect))
  ui.frames(20)
  assert isinstance(ui.app.get_active_widget(), HioniqLayoutMici)


@pytest.mark.parametrize("case", ["bridge_on", "bridge_off", "no_wifi"])
def test_home_logo_opens_the_qr_first(screen, monkeypatch, tmp_path, case):
  """The device path: the main layout's home and the logo tap.

  Bridge on: the Hioniq page with the whole QR in view (a grey placeholder there instead when there is no Wi-Fi).
  Bridge off: the logo directly opens Hioniq and shows the actionable placeholder in the QR's place.
  The drawn pixels are checked alongside widget state.
  """
  from openpilot.selfdrive.ui.mici.layouts import home, main, onboarding
  from openpilot.selfdrive.ui.mici.layouts.settings import hioniq
  from openpilot.selfdrive.ui.ui_state import device
  ui = screen.ui_
  link = tmp_path / "link"
  # main.py registers on global singletons: keep those registrations out of the other tests.
  monkeypatch.setattr(device, "add_interactive_timeout_callback", lambda callback: None)
  monkeypatch.setattr(ui.state, "add_on_body_changed_callbacks", lambda callback: None)
  monkeypatch.setattr(onboarding.OnboardingWindow, "completed", property(lambda self: True))
  addr = None if case == "no_wifi" else "192.168.0.42"
  for module in (home, hioniq):
    monkeypatch.setattr(module, "iface_ipv4", lambda iface: addr)
  ui.params.put_bool("HioniqFrame", case != "bridge_off", block=True)
  monkeypatch.setattr(hioniq.link_identity, "default_directory", lambda: link)
  hioniq.link_identity.ensure(link, had_token=False)

  layout = main.MiciMainLayout()
  try:
    _tap_logo_and_check_qr(ui, layout, hioniq, case)
  finally:
    ui.reset()  # the next tests take `ui` without `screen`: drop main's nav ticks and stack here


def _screen_crop(ui, rect):
  """The frame drawn so far inside a layout rect, top row first (the software renderer's buffer is bottom-up).

  The framebuffer is in physical pixels: SCALE (or the PC's auto scale) shrinks the 536x240 layout, so the rect is scaled.
  """
  import numpy as np
  import raylib_nb as rl
  scale = ui.app._scale
  pixels = np.array(rl.cpu.screen())[::-1, :, :3].astype(int)
  assert pixels.shape[:2] == (ui.app._scaled_height, ui.app._scaled_width)
  x0, y0 = round(rect.x * scale), round(rect.y * scale)
  x1, y1 = round((rect.x + rect.width) * scale), round((rect.y + rect.height) * scale)
  return pixels[y0:y1, x0:x1], scale


def _tap_logo_and_check_qr(ui, layout, hioniq, case):
  from types import SimpleNamespace
  ui.frames(30)
  logo = layout._home_layout._symbol_rect
  assert logo is not None
  ui.tap(SimpleNamespace(rect=logo))
  ui.frames(20)
  page = ui.app.get_active_widget()
  assert isinstance(page, hioniq.HioniqLayoutMici)
  assert ui.params.get_bool("HioniqFrame") is (case != "bridge_off")

  items = [w for w in page._scroller.items if w.is_visible]
  assert items[:3] == [page._qr, page._guide, page._bridge]
  qr = page._qr.rect
  assert 0 <= qr.x and qr.x + qr.width <= ui.app.width  # whole QR on screen
  tile, scale = _screen_crop(ui, qr)
  if case == "bridge_on":
    assert page._qr._texture is not None
    assert (tile == 255).all(axis=2).any() and (tile == 0).all(axis=2).any()  # black modules on white
    return

  # No code: a grey tile says how to get one, and the bridge switch follows the guide.
  assert page._qr._texture is None
  expected = "Turn on the Hioniq bridge to show the QR code" if case == "bridge_off" else "Connect to Wi-Fi to show the QR code"
  assert page._qr._placeholder.text == hioniq.tr(expected)
  corner, inset = round(12 * scale), round(16 * scale)  # layout px to framebuffer px
  assert (tile[corner, corner] == 38).all() and (tile[-corner, -corner] == 38).all()  # the grey square, corner to corner
  text = tile[inset:-inset, inset:-inset]
  assert ((text > 150).all(axis=2)).sum() > 200 * scale ** 2  # light-grey lines of text drawn on it
  assert not (tile == 255).all(axis=2).any()  # and no QR


def test_the_real_vehicle_check_on_the_ui_submaster(ui, monkeypatch):
  from openpilot.oniq.update.ui import screen as screen_mod
  monkeypatch.delenv("NOBOARD", raising=False)
  ui.frames(2)
  assert screen_mod.update_allowed() is False  # ui_state.sm has heard no panda or car: no evidence, no update
  assert screen_mod.update_allowed_now() is False


@pytest.fixture
def big_staged(screen, tmp_path, monkeypatch):
  """A real staged build on disk (record + marker) for the large-screen UI, which has no update screen of its own."""
  from openpilot.oniq.update import parked
  from openpilot.oniq.update.staged_record import MARKER, write_record
  from openpilot.oniq.update.tests.fakes import make_repo
  from openpilot.system.updated import updated
  finalized = tmp_path / "finalized"
  head = make_repo(finalized, branch=screen.channel)
  (finalized / MARKER).touch()
  write_record(str(finalized), screen.channel, head, "1.0.2", [])
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  monkeypatch.setattr(parked, "overlay_fresh", lambda basedir: True)
  return head


def test_large_screen_install_asks_the_manager_for_the_staged_build(screen, big_staged):
  from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout
  page = SoftwareLayout()
  page._on_install_update()
  request = screen.ui_.params.get("OniqUpdateApplyRequest")
  assert (request["branch"], request["commit"]) == (screen.channel, big_staged)
  assert not screen.ui_.params.get_bool("DoReboot")  # the manager approves the build, checks the car, then reboots


def test_large_screen_reboot_and_update_asks_too(screen, big_staged, monkeypatch):
  from openpilot.common.hardware import HARDWARE
  from openpilot.selfdrive.ui.widgets.offroad_alerts import UpdateAlert
  monkeypatch.setattr(HARDWARE, "reboot", lambda *a, **k: pytest.fail("a direct reboot skips the approval"))
  alert = UpdateAlert()
  assert alert.reboot_btn._click_callback is not None
  alert.reboot_btn._click_callback()
  assert screen.ui_.params.get("OniqUpdateApplyRequest")["commit"] == big_staged


def test_hioniq_default_and_explicit_off(screen):
  params = screen.ui_.params
  params.remove("HioniqFrame")
  assert params.get_default_value("HioniqFrame") is True
  params.put_bool("HioniqFrame", False, block=True)
  assert params.get_bool("HioniqFrame") is False


def test_pairing_does_not_enable_video(ui):
  from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import HioniqLayoutMici
  ui.params.put_bool("HioniqFrame", True, block=True)
  ui.params.remove("HioniqRoadVideo")
  try:
    page = ui.show(HioniqLayoutMici())
    assert page._scroller.items[0] is page._qr
    assert not ui.params.get_bool("HioniqRoadVideo")
    ui.show(page, page._video)
    ui.tap(page._video)
    assert ui.params.get_bool("HioniqRoadVideo")
    ui.tap(page._video)
    assert not ui.params.get_bool("HioniqRoadVideo")
  finally:
    ui.params.remove("HioniqRoadVideo")
    ui.reset()


@pytest.mark.parametrize("stock_version", ["1.0", "0.75"])
def test_korean_device_version_reads_running_manifest(ui, stock_version):
  """Use actual Params and manifest readers, independent of the interaction fixture."""
  from openpilot.common.basedir import BASEDIR
  from openpilot.oniq.update import release_info
  from openpilot.oniq.update.ui import screen as update_screen
  from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
  from openpilot.system.ui.lib.multilang import multilang, tr

  release = release_info.local_release()
  assert release is not None
  expected = json.loads(Path(BASEDIR, release_info.RELEASE_PATH).read_text())["version"]
  previous_language = multilang.language
  ui.reset()
  ui.params.put("Version", stock_version, block=True)
  ui.params.put("GitBranch", "oniq-device", block=True)
  multilang.change_language("ko")
  try:
    home = ui.show(MiciHomeLayout())
    home._wake_start = None
    ui.frames(2)
    assert home._version_label.text == f"Release {expected}"
    entry = update_screen.OniqUpdateBigButton()
    assert entry.value == tr("Version {}").format(expected)
    page = ui.show(update_screen.OniqUpdateLayout())
    assert page._card.view.installed_version == expected
    assert expected in page._card.view.versions
    assert ui.params.get("Version") == stock_version
  finally:
    ui.reset()
    multilang.change_language(previous_language)
