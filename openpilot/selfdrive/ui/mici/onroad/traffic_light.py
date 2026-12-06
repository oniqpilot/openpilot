import time

import pyray as rl

from openpilot.selfdrive.ui.carrot_param_cache import TimedSnapshotCache
from openpilot.selfdrive.ui.signal_status import traffic_light_status
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

STATUS_BOTTOM = 36
RIGHT_BADGE_WIDTH = 128
STATUS_LABELS = {
  "off": (tr_noop("Detection off"), (172, 180, 190)),
  "idle": (tr_noop("No signal"), (172, 180, 190)),
  "paused": (tr_noop("Paused"), (232, 236, 240)),
  "red": (tr_noop("Red"), (255, 112, 112)),
  "green": (tr_noop("Green"), (96, 230, 144)),
  "mixed": (tr_noop("Mixed signals"), (255, 200, 80)),
  "departure_veto": (tr_noop("Departure held"), (255, 112, 112)),
  "stop": (tr_noop("Stop request"), (255, 112, 112)),
  "stop_uncontrolled": (tr_noop("Stop, no assist"), (255, 190, 112)),
}


class TrafficLight(Widget):
  def __init__(self):
    super().__init__()
    self._detect_mode = TimedSnapshotCache(None, lambda: ui_state.params.get_int("TrafficLightDetectMode"))
    self.set_enabled(False)
    self.set_visible(lambda: ui_state.started)

  def _render(self, rect: rl.Rectangle):
    # Between the wheel and right status badges, above the speed/QR overlay.
    badge = rl.Rectangle(rect.x + 92, rect.y + 4, min(224, rect.width - 248), STATUS_BOTTOM - 6)
    if badge.width <= 38:
      return

    cp = ui_state.CP
    mode = self._detect_mode.refresh(time.monotonic())
    status = traffic_light_status(ui_state.sm, mode, bool(cp and cp.openpilotLongitudinalControl), ui_state.started_frame)
    label, rgb = STATUS_LABELS[status]
    color = rl.Color(*rgb, 255)
    background = rl.Color(18, 22, 28, 255)
    rl.draw_rectangle_rounded(badge, 0.4, 8, background)

    x, y = int(badge.x + 16), int(badge.y + badge.height / 2)
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x - 7, y - 12, 14, 24), 0.5, 6, 1.5, color)
    if status == "off":
      rl.draw_line_ex(rl.Vector2(x - 5, y + 6), rl.Vector2(x + 5, y - 6), 2, color)
    elif status == "paused":
      for offset in (-3, 2):
        rl.draw_rectangle(x + offset, y - 5, 2, 10, color)
    elif status in ("departure_veto", "stop", "stop_uncontrolled"):
      rl.draw_rectangle(x - 4, y - 4, 8, 8, color)
    else:
      inactive = rl.Color(106, 112, 120, 255)
      red = rl.Color(*STATUS_LABELS["red"][1], 255) if status in ("red", "mixed") else inactive
      green = rl.Color(*STATUS_LABELS["green"][1], 255) if status in ("green", "mixed") else inactive
      rl.draw_circle(x, y - 7, 2.5, red)
      rl.draw_circle(x, y, 2.5, inactive)
      rl.draw_circle(x, y + 7, 2.5, green)

    gui_label(rl.Rectangle(badge.x + 30, badge.y, badge.width - 38, badge.height),
              tr(label), 22, color, FontWeight.DISPLAY)
