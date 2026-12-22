"""Observed-red indicator in the right panel, independently enabled by OniqSignalShadow."""
import time

import raylib_nb as rl
from openpilot.common.params import Params
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget


class OniqSignalIndicator(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._enabled = False
    self._refresh_at = 0.0
    self._font = gui_app.font(FontWeight.MEDIUM)

  def _render(self, rect: rl.Rectangle) -> None:
    now = time.monotonic()
    if now >= self._refresh_at:
      self._refresh_at = now + 1.0
      self._enabled = self._params.get_bool("OniqSignalShadow")
    if not self._enabled or not ui_state.started:
      return
    from openpilot.oniq.signal6.status import visible_red
    if not visible_red():
      return
    # Two short lines fit the 72 px side panel above the temperature row.
    for label, offset in ((tr("observed"), 85), (tr("red light"), 65)):
      width = measure_text_cached(self._font, label, 16)
      rl.draw_text_ex(self._font, label, rl.Vector2(rect.x + (rect.width - width.x) / 2, rect.y + rect.height - offset),
                      16, 0, rl.Color(255, 255, 255, 235))
