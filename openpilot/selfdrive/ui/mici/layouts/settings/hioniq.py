"""「하이오닉 연결」: the QR, address and token to pair the Hioniq phone app, the bridge's status, and 「토큰 새로 만들기」."""
from collections.abc import Callable
import time
from concurrent.futures import ThreadPoolExecutor

import pyray as rl

from openpilot.selfdrive.hioniq.bridged import ensure_token
from openpilot.selfdrive.hioniq_setup.setupd import bridge_state_lock, param_revision, set_bridge_without_setup
from openpilot.selfdrive.remote_debug.config import setup_authority
from openpilot.selfdrive.remote_debug.protocol import STATUS_PARAM, request as remote_debug_request
from openpilot.selfdrive.remote_debug.vehicle import boot_time
from openpilot.selfdrive.ui.carrot_web import fit_single_line_font_size
from openpilot.selfdrive.ui.hioniq_pairing import PairingState, ws_address
from openpilot.selfdrive.ui.ionpilot_firstrun import PhoneSetup
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialogBase
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.qr_code import QRCodeTexture
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label
from openpilot.system.ui.widgets.nav_widget import NAV_BAR_HEIGHT, NAV_BAR_MARGIN
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.system.ui.widgets.slider import LargerSlider

WHITE = rl.Color(255, 255, 255, int(255 * 0.9))
GREY = rl.Color(0xAA, 0xAA, 0xAA, 255)
CAPTION_GREY = rl.Color(135, 135, 135, 255)
PLACEHOLDER_BG = rl.Color(38, 38, 38, 255)


class _PairingCard(Widget):
  """QR on the left; status, address and token on the right."""

  GAP = 20
  FIELD_HEIGHT = 54
  FIELD_GAP = 2

  def __init__(self, state: PairingState):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width - 40, gui_app.height))
    self._state = state
    self._qr = QRCodeTexture(light_on_dark=True)
    self._status = UnifiedLabel("", font_size=28, font_weight=FontWeight.BOLD, text_color=WHITE, line_height=1.05)
    self._manual = self._child(UnifiedLabel(tr("Show for manual entry"), font_size=20, font_weight=FontWeight.SEMI_BOLD,
                                            alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE))
    self._manual.set_click_callback(self._show_token)
    self._manual.set_enabled(lambda: self.enabled)
    self._manual.set_touch_valid_callback(self._touch_valid)
    self._no_qr = UnifiedLabel("", font_size=28, font_weight=FontWeight.SEMI_BOLD, text_color=GREY,
                               alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE)

  def _update_state(self):
    self._state.refresh(rl.get_time())
    view = self._state.view
    self._qr.set_data(view.url)
    self._status.set_text(view.status)
    self._no_qr.set_text(view.qr_unavailable_text)

  def _render(self, rect: rl.Rectangle):
    view = self._state.view
    # Reserve the navigation handle above the entire QR, including its quiet zone.
    viewport_y = self._parent_rect.y if self._parent_rect is not None else 0
    top = max(rect.y, viewport_y + NAV_BAR_MARGIN + NAV_BAR_HEIGHT + 1)
    height = rect.y + rect.height - top
    qr_size = min(height, (rect.width - self.GAP) / 2)
    if qr_size <= 0:
      return
    qr_rect = rl.Rectangle(rect.x, top + (height - qr_size) / 2, qr_size, qr_size)
    if not self._qr.render(qr_rect):
      rl.draw_rectangle_rounded(qr_rect, 0.08, 8, PLACEHOLDER_BG)
      self._no_qr.render(rl.Rectangle(qr_rect.x + 16, qr_rect.y, qr_rect.width - 32, qr_rect.height))

    x = qr_rect.x + qr_rect.width + self.GAP
    width = rect.x + rect.width - x
    # Use the visible modules as the text anchors, leaving the quiet zone empty.
    quiet_zone = qr_size * self._qr.quiet_zone_fraction
    status_top = qr_rect.y + quiet_zone
    manual_height = 48
    manual_y = qr_rect.y + qr_size - quiet_zone - manual_height
    address_y = manual_y - self.FIELD_HEIGHT - self.FIELD_GAP
    self._status.render(rl.Rectangle(x, status_top, width, address_y - status_top - self.GAP))
    self._field(x, address_y, width, tr("address"), ws_address(view.addr) if view.addr else "-")
    if view.token:
      button = rl.Rectangle(x, manual_y, width, manual_height)
      rl.draw_rectangle_rounded(button, 0.2, 8, PLACEHOLDER_BG)
      if self._parent_rect is not None:
        self._manual.set_parent_rect(self._parent_rect)
      self._manual.render(button)

  def _show_token(self):
    from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog
    if token := self._state.view.token:
      gui_app.push_widget(BigDialog(tr("token"), token))

  @staticmethod
  def _field(x: float, y: float, width: float, caption: str, value: str):
    gui_label(rl.Rectangle(x, y, width, 22), caption, 20, CAPTION_GREY, alignment=TextAlignment.LEFT,
              alignment_vertical=TextAlignmentVertical.TOP)
    font = gui_app.font(FontWeight.SEMI_BOLD)
    size = fit_single_line_font_size(28, measure_text_cached(font, value, 28).x, width)
    while size > 1 and measure_text_cached(font, value, size).x > width:
      size -= 1
    gui_label(rl.Rectangle(x, y + 24, width, 30), value, size, WHITE, font_weight=FontWeight.SEMI_BOLD,
              alignment=TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.BOTTOM, elide_right=False)

  def __del__(self):
    self._qr.destroy()


class _NewTokenDialog(BigDialogBase):
  """The confirm step: what a new token means, then a slider."""

  def __init__(self, confirm_callback: Callable[[], None]):
    super().__init__()
    self._confirm_callback = confirm_callback
    self._warning = UnifiedLabel(tr("Phones connected now will have to connect again with the new token."), font_size=32,
                                 font_weight=FontWeight.BOLD, text_color=WHITE, alignment=TextAlignment.CENTER,
                                 alignment_vertical=TextAlignmentVertical.MIDDLE, line_height=1.1)
    self._slider = self._child(LargerSlider(tr("slide to make"), confirm_callback=self._on_confirm, green=False))
    self._slider.set_enabled(lambda: self.enabled and not self.is_dismissing)

  def _on_confirm(self):
    self.dismiss(self._confirm_callback)

  def _update_state(self):
    super()._update_state()
    if self.is_dismissing and not self._slider.confirmed:
      self._slider.reset()

  def _render(self, rect: rl.Rectangle):
    slider = self._slider.rect
    slider_y = rect.y + rect.height - slider.height - 8
    self._warning.render(rl.Rectangle(rect.x + 24, rect.y + 8, rect.width - 48, slider_y - rect.y - 12))
    self._slider.render(rl.Rectangle(rect.x + (rect.width - slider.width) / 2, slider_y, slider.width, slider.height))


# Both labels wrap to two lines in Korean, and two lines of Hangul overlap at the buttons' default line height (0.9).
HANGUL_LINE_HEIGHT = 1.15


class HangulParamControl(BigParamControl):
  def __init__(self, text: str, param: str, toggle_callback: Callable[[bool], None] | None = None):
    super().__init__(text, param, toggle_callback=toggle_callback)
    self._label.set_line_height(HANGUL_LINE_HEIGHT)


class HioniqBridgeToggle(BigToggle):
  def __init__(self):
    super().__init__(tr("Hioniq bridge"), tr("Streams your drive to the Hioniq app"),
                     initial_state=ui_state.params.get_bool("HioniqBridgeEnabled"), toggle_callback=self._apply)
    self._sub_label.set_font_size(22)
    self._label.set_line_height(HANGUL_LINE_HEIGHT)

  def _apply(self, enabled: bool):
    params = ui_state.params
    set_bridge_without_setup(params, enabled)
    actual = params.get_bool("HioniqBridgeEnabled")
    self.set_checked(actual)
    if actual:
      ensure_token(params)


class _NewTokenButton(BigButton):
  def __init__(self):
    super().__init__(tr("make a new token"))
    self._label.set_line_height(HANGUL_LINE_HEIGHT)


class LinkCheckStatus(Widget):
  """One cached status line. Only refreshed while this panel is visible."""

  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width - 40, 52))
    self._text = tr("Connection check") + " / " + tr("No connection check yet")
    self._next_refresh = 0.0

  def _update_state(self):
    from openpilot.selfdrive.ui.link_check import cached_result, result_status
    now = time.monotonic()
    if now >= self._next_refresh:
      self._text = tr("Connection check") + " / " + result_status(cached_result(ui_state.params), time.time() * 1000)  # noqa: TID251 - cached result uses Unix timestamps for display age
      self._next_refresh = now + 1.0

  def _render(self, rect):
    gui_label(rect, self._text, 24, GREY, alignment=TextAlignment.LEFT)


class _LinkCheckButton(BigButton):
  def __init__(self):
    super().__init__(tr("Start connection check"))
    from openpilot.selfdrive.ui.link_check import can_start_check
    self.set_enabled(lambda: can_start_check(ui_state.sm, ui_state.params))
    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="link-check")
    self._pending = None
    self.set_click_callback(self._request)

  def _update_state(self):
    super()._update_state()
    if self._pending is not None and self._pending.done():
      try:
        result = self._pending.result()
        waiting = result.get("state") == "waiting"
        if result.get("ok"):
          if result.get("state") not in ("waiting", "running") and result.get("retryAfterMs", 0) > 0:
            self.set_value(tr("Wait before checking again"))
          else:
            self.set_value(tr("Turn on the ignition") if waiting else tr("Check requested"))
        else:
          self.set_value(tr("Try again in the web console"))
      except (ImportError, OSError, RuntimeError):
        self.set_value(tr("Try again in the web console"))
      self._pending = None

  def _request(self):
    from openpilot.selfdrive.ui.link_check import can_start_check
    if not can_start_check(ui_state.sm, ui_state.params):
      return
    if self._pending is not None:
      return
    def request():
      from openpilot.selfdrive.carrot.server.services.link_check import request_check
      return request_check()
    self._pending = self._executor.submit(request)
    self.set_value(tr("Requesting check"))


def _remote_debug_status(now):
  value = ui_state.params_memory.get(STATUS_PARAM)
  if isinstance(value, dict) and isinstance(value.get("stamp"), (int, float)) and 0 <= now - value["stamp"] < 6:
    return value
  return {}


class RemoteDebugStopOverlay:
  """Keep the physical stop visible across the mici navigation stack."""
  def __init__(self):
    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="remote-debug-stop")
    self._request = None
    self._next_refresh = 0.0
    self._status = {}
    self._slot = None
    self._visible = False
    self._rect = rl.Rectangle(gui_app.width - 205, 6, 198, 47)

  def tick(self):
    now = boot_time()
    if now >= self._next_refresh:
      self._status = _remote_debug_status(now)
      self._next_refresh = now + 0.25
    driving = ui_state.sm["selfdriveState"]
    critical = ui_state.started and (driving.alertSize.raw == 3 or driving.alertStatus.raw == 2)
    self._visible = not critical and self._status.get("state") in ("joining", "connected", "stopping")
    if not self._visible and self._slot is None:
      return
    events = gui_app.mouse_events
    other_events = []
    for event in events:
      inside = rl.check_collision_point_rec(rl.Vector2(event.pos.x, event.pos.y), self._rect)
      if self._visible and self._slot is None and event.left_pressed and inside:
        self._slot = event.slot
      elif self._slot == event.slot:
        if event.left_released:
          self._slot = None
          if self._visible and inside and (self._request is None or self._request.done()):
            self._request = self._executor.submit(remote_debug_request, "local_stop")
      else:
        other_events.append(event)
    events[:] = other_events

  def render(self):
    if not self._visible:
      return
    state = self._status["state"]
    remaining = max(0, int(self._status.get("deadline", 0) - boot_time()))
    label = {"joining": tr("Connecting"), "connected": tr("Remote check {time}").format(
               time=f"{remaining // 60}:{remaining % 60:02d}"), "stopping": tr("Ending check")}[state]
    rl.draw_rectangle_rounded(self._rect, 0.2, 8, rl.Color(121, 38, 32, 255))
    center = TextAlignment.CENTER
    gui_label(rl.Rectangle(self._rect.x, self._rect.y + 2, self._rect.width, 21), label, 18, WHITE, alignment=center)
    if state != "stopping":
      gui_label(rl.Rectangle(self._rect.x, self._rect.y + 23, self._rect.width, 20), tr("Stop remote check"), 16, WHITE, alignment=center)


class _RemoteDebugApproval(BigButton):
  def __init__(self):
    super().__init__(tr("Remote check"))
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="remote-debug-approve")
    self._pending = None
    self._code = None
    self._authority = setup_authority()
    self._next_refresh = 0.0
    self.set_visible(lambda: bool(self._authority))
    self.set_enabled(lambda: self._code is not None and not ui_state.started and self._pending is None)
    self.set_click_callback(self._approve)

  def _approve(self):
    if self._code and not ui_state.started and self._pending is None:
      self._pending = self._executor.submit(remote_debug_request, "local_approve", code=self._code)

  def _update_state(self):
    super()._update_state()
    if self._pending is not None and self._pending.done():
      self._pending = None
    now = boot_time()
    if now < self._next_refresh:
      return
    self._next_refresh = now + 0.25
    status = _remote_debug_status(now)
    self._code = status.get("pairing_code") if status.get("can_approve") and not ui_state.started else None
    self.set_text(tr("Park and approve") if self._code else tr("Remote check address"))
    self.set_value(self._code or self._authority)
    self._sub_label.set_font_size(32 if self._code else 21)


class HioniqConnectLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._state = PairingState(ui_state.params, started=lambda: ui_state.started)
    self._setup = PhoneSetup(ui_state.params, completed=lambda: False)
    self._window_revision = None
    self._temporary_bridge_revision = None
    self._new_token_btn = _NewTokenButton()
    self._new_token_btn.set_click_callback(
      lambda: gui_app.push_widget(_NewTokenDialog(lambda: self._state.rotate(rl.get_time()))))
    from openpilot.selfdrive.ui.widgets.carrot_web_dialog import CarrotWebDialog
    self._link_status = LinkCheckStatus()
    self._link_start = _LinkCheckButton()
    self._link_details = BigButton(tr("Connection check details"))
    self._link_details.set_click_callback(lambda: gui_app.push_widget(CarrotWebDialog()))
    self._scroller.add_widgets([_PairingCard(self._state), self._new_token_btn,
                               self._link_status, self._link_start, self._link_details, _RemoteDebugApproval()])

  def show_event(self):
    super().show_event()
    params = ui_state.params
    with bridge_state_lock(params):
      bridge_was_enabled = params.get_bool("HioniqBridgeEnabled")
      if self._setup.open():
        self._window_revision = param_revision(params, "HioniqSetupOpen")
        if not bridge_was_enabled:
          self._temporary_bridge_revision = param_revision(params, "HioniqBridgeEnabled")
    self._state.refresh(rl.get_time(), force=True)

  def hide_event(self):
    super().hide_event()
    if self._window_revision is None:
      return

    params = ui_state.params
    with bridge_state_lock(params):
      # Leave a newer setup window or an explicit bridge setting change alone.
      open_now = params.get_bool("HioniqSetupOpen")
      owns_window = param_revision(params, "HioniqSetupOpen") == self._window_revision
      if open_now and owns_window:
        params.put_bool("HioniqSetupOpen", False)
      if (not params.get_bool("HioniqSetupOpen") and self._temporary_bridge_revision is not None
          and param_revision(params, "HioniqBridgeEnabled") == self._temporary_bridge_revision):
        params.put_bool("HioniqBridgeEnabled", False)
    self._window_revision = None
    self._temporary_bridge_revision = None
