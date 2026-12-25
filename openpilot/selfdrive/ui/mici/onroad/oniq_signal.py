"""What the light observer sees, in the right panel: the observed red (OniqSignalShadow) and the light that came on (OniqLightNotice)."""
import time

import raylib_nb as rl
from openpilot.common.params import Params
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

WHITE, GO = rl.Color(255, 255, 255, 235), rl.Color(90, 230, 150, 255)
SIZE, GO_SIZE = 16, 20
LAMP_Y, LAMP_R = 108, 14  # from the bottom; where the distance to a car ahead stands, so only drawn without one


class OniqSignalIndicator(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._enabled = self._notice = False
    self._refresh_at = 0.0
    self._font = gui_app.font(FontWeight.MEDIUM)

  def _lines(self, rect: rl.Rectangle, lines: tuple[str, str], size: int, color: rl.Color) -> None:
    # Two short lines fit the 72 px side panel above the temperature row.
    for label, offset in zip(lines, (69 + size, 65), strict=True):
      s = size
      while (width := measure_text_cached(self._font, label, s)).x > rect.width - 2 and s > SIZE:
        s -= 1
      rl.draw_text_ex(self._font, label, rl.Vector2(rect.x + (rect.width - width.x) / 2, rect.y + rect.height - offset), s, 0, color)

  def _render(self, rect: rl.Rectangle) -> None:
    now = time.monotonic()
    if now >= self._refresh_at:
      self._refresh_at = now + 1.0
      self._enabled = self._params.get_bool("OniqSignalShadow")
      self._notice = self._params.get_bool("OniqLightNotice")
    if not ui_state.started:
      return
    if self._notice:
      from openpilot.oniq.signal6.notice import ARROW_ON, BOTH_ON, visible
      if (kind := visible()) is not None:
        self._go(rect, kind != ARROW_ON, kind in (ARROW_ON, BOTH_ON))
        return
    if not self._enabled:
      return
    from openpilot.oniq.signal6.status import visible_red
    if visible_red():
      self._lines(rect, (tr("observed"), tr("red light")), SIZE, WHITE)

  def _go(self, rect: rl.Rectangle, straight: bool, left: bool) -> None:
    if straight and left:
      lines = tr("straight on"), tr("left turn")
    else:
      lines = (tr("left turn"), tr("arrow")) if left else (tr("straight on"), tr("green light"))
    self._lines(rect, lines, GO_SIZE, GO)
    if ui_state.sm['radarState'].leadOne.present:
      return
    y, xs = rect.y + rect.height - LAMP_Y, [rect.x + rect.width/2]
    if straight and left:
      xs = [xs[0] - LAMP_R - 3, xs[0] + LAMP_R + 3]
    if left:
      x = xs[0]
      tip = rl.Vector2(x - LAMP_R + 2, y)
      rl.draw_line_ex(tip, rl.Vector2(x + LAMP_R, y), 5, GO)
      for dy in (-10, 10):
        rl.draw_line_ex(rl.Vector2(tip.x - 1, y - dy/10), rl.Vector2(x - 1, y + dy), 5, GO)
    if straight:
      rl.draw_circle_v(rl.Vector2(xs[-1], y), LAMP_R, GO)
