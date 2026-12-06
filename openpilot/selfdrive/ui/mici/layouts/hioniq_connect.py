from collections.abc import Callable
from typing import TYPE_CHECKING

import pyray as rl

from openpilot.selfdrive.ui.mici.layouts.flip_clock import BACKGROUND, FlipClock
from openpilot.selfdrive.ui.hioniq_pairing import PairingState
from openpilot.selfdrive.ui.widgets.qr_code import QRCodeTexture
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label


if TYPE_CHECKING:
  from openpilot.selfdrive.ui.mici.onroad.driving_overlay import DrivingOverlay


class HioniqConnectPanel(Widget):
  def __init__(self, state: PairingState, setup_done: Callable[[], bool], show_seconds: Callable[[], bool],
               driving_overlay: "DrivingOverlay | None" = None, *, show_date: Callable[[], bool]):
    super().__init__()
    self._state = state
    self._setup_done = setup_done
    self._show_seconds = show_seconds
    self._show_date = show_date
    self._driving_overlay = driving_overlay
    self._clock = FlipClock()
    self._next_setup_check = 0.0
    self._last_frame = float("-inf")
    self._configured = False
    self._qr = QRCodeTexture(light_on_dark=True)
    self._unavailable = UnifiedLabel("", font_size=24, font_weight=FontWeight.SEMI_BOLD, text_color=rl.LIGHTGRAY,
                                     alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE,
                                     line_height=1.15)

  def device_badge_bottom(self) -> float:
    return self._driving_overlay.device_badge_bottom() if self._driving_overlay is not None else 0

  def _render(self, rect: rl.Rectangle):
    # The scroller calls this only while the panel intersects the viewport.
    now = rl.get_time()
    if now >= self._next_setup_check or now - self._last_frame >= 0.25:
      self._configured = self._setup_done()
      self._next_setup_check = now + 0.5
    self._last_frame = now
    if self._driving_overlay is not None:
      rl.draw_rectangle_rec(rect, BACKGROUND)
      hint = None if self._configured else self._render_pairing(rect, now)
      self._driving_overlay.set_pairing_hint(hint)
      self._driving_overlay.render(rect)
    elif self._configured:
      self._clock.draw(rect, now, self._show_seconds(), self._show_date())
    else:
      self._render_pairing(rect, now)

  def _render_pairing(self, rect: rl.Rectangle, now: float) -> rl.Rectangle:
    self._state.refresh(now)
    view = self._state.view
    self._qr.set_data(view.url)

    if self._driving_overlay is not None:
      # The badge column starts at x=396, and driver monitoring starts at y=144.
      qr_top = max(48, self.device_badge_bottom() + 2)
      qr_size = 142 - qr_top
      qr_rect = rl.Rectangle(rect.x + rect.width - 253, rect.y + qr_top, qr_size, qr_size)
      x, width = rect.x + 109, qr_rect.x - rect.x - 119
      hint_y, brand_y, brand_size = 66, 88, 36
    else:
      qr_size = min(rect.height, (rect.width - 48) / 2)
      qr_rect = rl.Rectangle(rect.x + 24, rect.y + (rect.height - qr_size) / 2, qr_size, qr_size)
      x = qr_rect.x + qr_rect.width + 4
      width = rect.x + rect.width - x - 24
      hint_y = qr_rect.y - rect.y + qr_size * self._qr.quiet_zone_fraction
      brand_y, brand_size = hint_y + 34, 60
    if not self._qr.render(qr_rect):
      rl.draw_rectangle_rounded(qr_rect, 0.08, 8, rl.Color(38, 38, 38, 255))
      self._unavailable.set_text(view.qr_unavailable_text)
      if self._driving_overlay is not None:
        hint = rl.Rectangle(x, rect.y + hint_y, width, 54)
        self._unavailable.render(hint)
        return hint
      self._unavailable.render(rl.Rectangle(qr_rect.x + 16, qr_rect.y, qr_rect.width - 32, qr_rect.height))

    hint = rl.Rectangle(x, rect.y + hint_y, width, 32)
    gui_label(hint, tr("Scan with the Hioniq app"), 16 if self._driving_overlay else 24, rl.LIGHTGRAY,
              font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.LEFT)
    gui_label(rl.Rectangle(x, rect.y + brand_y, width, brand_size + 8), tr("Hioniq"), brand_size, rl.WHITE,
              font_weight=FontWeight.BOLD, alignment=TextAlignment.LEFT)
    return hint
