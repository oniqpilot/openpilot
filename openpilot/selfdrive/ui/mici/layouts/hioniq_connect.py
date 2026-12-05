from collections.abc import Callable

import pyray as rl

from openpilot.selfdrive.ui.mici.layouts.flip_clock import FlipClock
from openpilot.selfdrive.ui.ionview_pairing import PAIRING_QR_SIZE, PairingState
from openpilot.selfdrive.ui.widgets.qr_code import QRCodeTexture
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label


class HioniqConnectPanel(Widget):
  def __init__(self, state: PairingState, setup_done: Callable[[], bool], show_seconds: Callable[[], bool],
               alerts: Widget | None = None):
    super().__init__()
    self._state = state
    self._setup_done = setup_done
    self._show_seconds = show_seconds
    self._alerts = alerts
    self._clock = FlipClock()
    self._next_setup_check = 0.0
    self._last_frame = float("-inf")
    self._configured = False
    self._qr = QRCodeTexture(light_on_dark=True)
    self._unavailable = UnifiedLabel("", font_size=24, font_weight=FontWeight.SEMI_BOLD, text_color=rl.LIGHTGRAY,
                                     alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE,
                                     line_height=1.15)

  def _render(self, rect: rl.Rectangle):
    # The scroller calls this only while the panel intersects the viewport.
    now = rl.get_time()
    if now >= self._next_setup_check or now - self._last_frame >= 0.25:
      self._configured = self._setup_done()
      self._next_setup_check = now + 0.5
    self._last_frame = now
    if self._configured:
      self._clock.draw(rect, now, self._show_seconds())
    else:
      self._render_pairing(rect, now)
    if self._alerts is not None:
      self._alerts.render(rect)

  def _render_pairing(self, rect: rl.Rectangle, now: float):
    self._state.refresh(now)
    view = self._state.view
    self._qr.set_data(view.url)

    qr_rect = rl.Rectangle(rect.x + 24, rect.y + (rect.height - PAIRING_QR_SIZE) / 2, PAIRING_QR_SIZE, PAIRING_QR_SIZE)
    if not self._qr.render(qr_rect):
      rl.draw_rectangle_rounded(qr_rect, 0.08, 8, rl.Color(38, 38, 38, 255))
      self._unavailable.set_text(view.qr_unavailable_text)
      self._unavailable.render(rl.Rectangle(qr_rect.x + 16, qr_rect.y, qr_rect.width - 32, qr_rect.height))

    x = qr_rect.x + qr_rect.width + 4
    width = rect.x + rect.width - x - 24
    gui_label(rl.Rectangle(x, rect.y + 28, width, 32), tr("Scan with the Hioniq app"), 24, rl.LIGHTGRAY,
              font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.LEFT)
    gui_label(rl.Rectangle(x, rect.y + 62, width, 68), "Hioniq", 60, rl.WHITE,
              font_weight=FontWeight.BOLD, alignment=TextAlignment.LEFT)
