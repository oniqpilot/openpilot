"""Mici's one-time guide for continuing setup in IonView."""
import time

import pyray as rl

from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ionview_setup.intro import IntroRecord
from openpilot.selfdrive.ui.ionpilot_firstrun import PhoneSetup, is_unconfigured
from openpilot.selfdrive.ui.mici.layouts.settings.ionview import GREY, HANGUL_LINE_HEIGHT, WHITE
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.qr_code import QRCodeTexture
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.nav_widget import NavWidget

REFRESH_S = 0.5


def phone_setup() -> PhoneSetup:
  return PhoneSetup(ui_state.params, ui_state.is_offroad, IntroRecord().done)


class PhoneSetupGuide(NavWidget):
  def __init__(self, setup: PhoneSetup):
    super().__init__()
    self._setup = setup
    self._qr = QRCodeTexture(light_on_dark=True)
    self._next = 0.0
    self._active = False
    self._failed = False
    self._title = UnifiedLabel("", font_size=34, font_weight=FontWeight.BOLD, text_color=WHITE, line_height=1.1)
    self._copy = UnifiedLabel("", font_size=25, font_weight=FontWeight.MEDIUM, text_color=GREY, line_height=1.1)
    self._open_button = self._child(Button(tr("Set up on phone"), self._open, font_size=25, button_style=ButtonStyle.PRIMARY))
    self._close_button = self._child(Button(tr("Not now"), self.dismiss, font_size=24))
    self._open_button.set_enabled(lambda: self.enabled and not self.is_dismissing and ui_state.is_offroad())
    self._close_button.set_enabled(lambda: self.enabled and not self.is_dismissing)

  def _open(self) -> None:
    try:
      self._failed = not self._setup.open()
    except OSError:
      cloudlog.exception("Could not open IonView setup")
      self._failed = True
    self._refresh()

  def _refresh(self) -> None:
    self._next = time.monotonic() + REFRESH_S
    if not self._setup.eligible():
      self._qr.set_data(None)
      self.dismiss()
      return
    self._active = self._setup.active()
    self._qr.set_data(self._setup.qr() if self._active else None)
    self._title.set_text(tr("Scan QR code") if self._qr.available else tr("Phone setup"))
    if self._failed:
      copy = tr("Could not open phone setup. Try again.")
    elif self._active and not self._qr.available:
      copy = tr("Connect to Wi-Fi to show the QR code")
    elif self._active:
      copy = tr("Open IonView on the same Wi-Fi.")
    else:
      copy = tr("Continue the first setup in IonView. This turns on the IonView bridge.")
    self._copy.set_text(copy)
    self._close_button.set_text(tr("Close") if self._active else tr("Not now"))

  def show_event(self):
    super().show_event()
    self._refresh()

  def _update_state(self):
    if not self._setup.parked():
      self._qr.set_data(None)
      if gui_app.get_active_widget() is self:
        self._finish_dismissal()
        self.set_enabled(False)
      return
    super()._update_state()
    if time.monotonic() >= self._next:
      self._refresh()

  def _render(self, rect: rl.Rectangle):
    super()._render(rect)
    x, y = rect.x + 24, rect.y + 21
    right = rect.x + rect.width - 24
    title_y = y + 2
    button_height = 48
    button_bottom = rect.y + rect.height - 13
    button_y = button_bottom - button_height
    if self._qr.available:
      qr_size = button_bottom - title_y
      x, right = rect.x + 16, rect.x + rect.width - 16
      self._qr.render(rl.Rectangle(x, title_y, qr_size, qr_size))
      x += qr_size + 12

    self._title.render(rl.Rectangle(x, title_y, right - x, 65))
    self._copy.render(rl.Rectangle(x, y + 62, right - x, 86))

    # The button callback can open the window while widgets consume this frame's touch.
    active = self._active
    if not active:
      self._open_button.render(rl.Rectangle(x, button_y, 286, button_height))
    close_x = x if active else x + 302
    self._close_button.render(rl.Rectangle(close_x, button_y, right - close_x, button_height))


class PhoneSetupButton(BigButton):
  def __init__(self):
    super().__init__(tr("Phone setup"))
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._setup = phone_setup()
    self._next = 0.0
    self._available = False
    self.set_visible(self._visible)
    self.set_enabled(ui_state.is_offroad)
    self.set_click_callback(self._open)

  def _visible(self) -> bool:
    now = time.monotonic()
    if now >= self._next:
      self._next = now + REFRESH_S
      self._available = self._setup.eligible()
    return self._available

  def _open(self) -> None:
    if self._setup.eligible():
      gui_app.push_widget(PhoneSetupGuide(self._setup))


class FirstRunTick:
  """Offer the guide once per UI run after the built-in onboarding is out of the way."""

  def __init__(self, home):
    self._home = home
    self._setup = phone_setup()
    self._seen = False
    self._next = 0.0

  def __call__(self) -> None:
    now = time.monotonic()
    if self._seen or now < self._next or gui_app.get_active_widget() is not self._home:
      return
    self._next = now + 1.0
    if is_unconfigured(ui_state.params) and self._setup.eligible():
      self._seen = True
      gui_app.push_widget(PhoneSetupGuide(self._setup))
