import pyray as rl

from openpilot.cereal import car
from openpilot.selfdrive.ui.mici.onroad import SIDE_PANEL_WIDTH
from openpilot.selfdrive.ui.mici.onroad.alert_renderer import AlertRenderer
from openpilot.selfdrive.ui.mici.onroad.calibration_progress import (
  CALIBRATION_ADVISORIES, calibration_percent, draw_calibration_progress,
)
from openpilot.selfdrive.ui.mici.onroad.hud_renderer import HudRenderer
from openpilot.selfdrive.ui.mici.onroad.traffic_light import TrafficLight
from openpilot.selfdrive.ui.onroad.driver_preview import DriverPreview
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.widgets import Widget


class DrivingOverlay(Widget):
  """The driving HUD, alerts and driver monitoring."""

  def __init__(self):
    super().__init__()
    self._hud = HudRenderer(show_date_time=False, compact_cruise_animation=True)
    self._alerts = AlertRenderer()
    self._traffic_light = TrafficLight()
    self._driver_preview = DriverPreview(compact=True)

  def device_badge_bottom(self) -> float:
    return self._hud.device_badge_bottom()

  def set_pairing_hint(self, rect: "rl.Rectangle | None") -> None:
    self._hud.pairing_hint = (rect.x, rect.y, rect.width, rect.height) if rect is not None else None

  def _render(self, rect: rl.Rectangle):
    alert, fading_out = self._alerts.will_render()
    # Pairing is drawn behind this overlay. Preserve it alongside the normal HUD.
    if (self._hud.pairing_hint is None and ui_state.started and not ui_state.engaged
        and (alert is None or alert.alert_type in CALIBRATION_ADVISORIES)):
      percent = calibration_percent(ui_state.sm, ui_state.started_frame)
      if percent is not None:
        draw_calibration_progress(rect, percent)
        return

    steer_required = alert is not None and alert.visual_alert == car.CarControl.HUDControl.VisualAlert.steerRequired
    self._hud.set_can_draw_top_icons(alert is None)
    self._hud.set_wheel_critical_icon(steer_required and not fading_out)
    content = rl.Rectangle(rect.x, rect.y, rect.width - SIDE_PANEL_WIDTH, rect.height)
    self._hud.render(content)
    self._traffic_light.render(rect)

    # Leave the steering wheel and exclamation point visible beside takeover text.
    inset = 100 if steer_required else 0
    self._alerts.render(rl.Rectangle(content.x + inset, content.y, content.width - inset, content.height))
    self._driver_preview.draw_onroad(rect, alert is not None)
