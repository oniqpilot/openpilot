import math
from collections.abc import Callable

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.oniq.driver_style.ui import ManualReferenceButton
from openpilot.oniq.long.road_speed_limit import (FOLLOW_PARAM, OFFSET_PARAM, MIN_OFFSET_KPH, MAX_OFFSET_KPH, MIN_ROAD_TARGET_KPH,
                                                 read_offset_kph, supports_road_speed_limit)
from openpilot.oniq.settings.registry import BY_KEY, IONIQ_9

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialogBase
from openpilot.system.ui.lib.application import FontWeight, MouseEvent, MousePos, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.lib.scroll_panel2 import GuiScrollPanel2, ScrollState, MIN_DRAG_PIXELS, MIN_VELOCITY_FOR_CLICKING
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.mici.layouts.settings.experimental import ExperimentalLayoutMici
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


def road_offset_number(offset: int) -> str:
  return f"{offset:+d}".replace("-", "−") if offset else "0"


def road_offset_text(offset: int) -> str:
  return f"{road_offset_number(offset)} km/h"


EXAMPLE_LIMIT_KPH = 50


class WheelPanel(GuiScrollPanel2):
  """Stock horizontal scrolling, for a strip that fills only part of the screen."""
  REST_SECONDS = 0.1  # touch is sampled at 140 Hz

  def _handle_mouse_event(self, mouse_event: MouseEvent, bounds: rl.Rectangle, bounds_size: float, content_size: float):
    # Stock takes a press anywhere while coasting.
    if mouse_event.left_pressed and not rl.check_collision_point_rec(rl.Vector2(mouse_event.pos.x, mouse_event.pos.y), bounds):
      return
    was_pressed = self._state == ScrollState.PRESSED
    # The device sends nothing while a finger is still, so a long gap before the release means it had stopped.
    rested = (mouse_event.left_released and self._state == ScrollState.MANUAL_SCROLL and
              mouse_event.t - self._previous_mouse_event.t > self.REST_SECONDS)
    super()._handle_mouse_event(mouse_event, bounds, bounds_size, content_size)
    if rested:
      self._velocity = 0.0  # no coast; a release past an end still returns to it
    # A swipe so fast that its first sample past the drag threshold is the release: stock stays in MANUAL_SCROLL
    # with no finger down.
    if was_pressed and mouse_event.left_released and self._state == ScrollState.MANUAL_SCROLL:
      self.set_offset(self.get_offset() + mouse_event.pos.x - self._initial_click_event.pos.x)
      self._state = ScrollState.STEADY
      self._velocity = 0.0


class RoadOffsetWheel(Widget):
  """Sideways strip of allowances in 5 km/h steps, lower values on the left.

  on_settled gets a value only after the user moved the strip and it came to rest, never one on the way.
  """
  VALUES = tuple(range(MIN_OFFSET_KPH, MAX_OFFSET_KPH + 1, 5))
  CELL = 170
  COAST_VELOCITY = 250  # px/s, snap to a value only below this so a flick travels

  def __init__(self, on_settled: Callable[[int], None]):
    super().__init__()
    self._on_settled = on_settled
    self.set_value(0)

  def set_value(self, value: int):
    """Show a stored value as it is, also one that is not a multiple of 5."""
    self.value = value
    self.panel = WheelPanel(horizontal=True)
    self.panel.set_offset(-self._position(value) * self.CELL)
    self._press_x: float | None = None
    self._moved = False
    self._tapped: int | None = None
    self._was_coasting = False
    self._stopping = False

  @property
  def idle(self) -> bool:
    return self._press_x is None and not self._moved

  @property
  def shown_value(self) -> int:
    return self.VALUES[self._nearest()] if self._moved else self.value

  @staticmethod
  def _position(value: int) -> float:
    return (value - MIN_OFFSET_KPH) / 5

  def _nearest(self) -> int:
    return max(0, min(len(self.VALUES) - 1, round(-self.panel.get_offset() / self.CELL)))

  def _tap_index(self, x: float) -> int | None:
    cells = round((x - (self._rect.x + self._rect.width / 2)) / self.CELL)
    if not cells:
      return None
    position = self._position(self.value) if not self._moved else self._nearest()
    # From a value between two steps, the neighbours are the steps around it.
    index = math.floor(position) + cells if cells > 0 else math.ceil(position) + cells
    return max(0, min(len(self.VALUES) - 1, index))

  def _handle_mouse_event(self, mouse_event: MouseEvent):
    x = mouse_event.pos.x
    if mouse_event.left_pressed:
      self._press_x = x
      self._tapped = None
      self._dragged = False
      self._stopping = self._was_coasting  # as it was when the finger landed
      return
    if self._press_x is None:
      return
    if abs(x - self._press_x) > MIN_DRAG_PIXELS:
      self._moved = self._dragged = True
    if mouse_event.left_released:
      # A touch that stops a coasting strip is not a choice of the value under it.
      if not self._dragged and not self._stopping:
        self._tapped = self._tap_index(x)
        self._moved = self._moved or self._tapped is not None
      self._press_x = None

  def _update_state(self):
    if not self.enabled:
      self._press_x = None

  def _render(self, rect: rl.Rectangle):
    self._was_coasting = abs(self.panel.velocity) > MIN_VELOCITY_FOR_CLICKING
    target = None
    if self._moved and self._press_x is None and (self._tapped is not None or abs(self.panel.velocity) < self.COAST_VELOCITY):
      target = -(self._nearest() if self._tapped is None else self._tapped) * self.CELL
    self.panel.set_enabled(self.enabled)
    offset = self.panel.update(rect, rect.width + (len(self.VALUES) - 1) * self.CELL, snap_target=target)

    if target is not None and self.enabled and self.panel.state == ScrollState.STEADY and abs(offset - target) < 0.5:
      value = self.VALUES[self._nearest()]
      self._moved, self._tapped = False, None
      self.value = value
      self._on_settled(value)

    self._draw(rect)

  def _draw(self, rect: rl.Rectangle):
    center = rect.x + rect.width / 2
    if self._moved or self.value in self.VALUES:
      offset = self.panel.get_offset()
      cells = [(center + offset + i * self.CELL, v) for i, v in enumerate(self.VALUES)]
    else:  # between two steps: the stored value in the middle, its neighbouring steps beside it
      below, above = math.floor(self._position(self.value)), math.ceil(self._position(self.value))
      cells = [(center, self.value), (center - self.CELL, self.VALUES[below]), (center + self.CELL, self.VALUES[above])]
    for x, value in cells:
      if abs(x - center) > rect.width / 2 + self.CELL / 2:
        continue
      near = max(0.0, 1.0 - abs(x - center) / self.CELL)
      size = 40 + 56 * near
      weight = FontWeight.BOLD if near > 0.5 else FontWeight.MEDIUM
      alpha = int((90 + 165 * near) * (1.0 if self.enabled else 0.35))
      text = road_offset_number(value)
      font = gui_app.font(weight)
      extent = measure_text_cached(font, text, int(size))
      rl.draw_text_ex(font, text, rl.Vector2(x - extent.x / 2, rect.y + (rect.height - extent.y) / 2),
                      int(size), 0, rl.Color(255, 255, 255, alpha))


class RoadOffsetPicker(BigDialogBase):
  REFRESH_SECONDS = 0.5  # the phone app can change the setting while this is open

  def __init__(self, on_change: Callable[[], None]):
    super().__init__()
    self._on_change = on_change
    self._follow = True
    self._refreshed_at = 0.0
    self._press_pos: MousePos | None = None

    def label(size, weight=FontWeight.MEDIUM, color=rl.WHITE):
      return self._child(UnifiedLabel("", size, weight, color, alignment=TextAlignment.CENTER,
                                      alignment_vertical=TextAlignmentVertical.MIDDLE))

    self._example = label(48, FontWeight.BOLD)
    self._unit = label(22, color=rl.GRAY)
    self._note = label(26, color=rl.GRAY)
    self._unit.set_text("km/h")
    self._wheel = self._child(RoadOffsetWheel(self._save))
    self._wheel.set_enabled(lambda: self.enabled and not self.is_dismissing and self._follow)

  def show_event(self):
    super().show_event()
    self._press_pos = None
    self._wheel.set_value(read_offset_kph(ui_state.params))
    self._refresh()

  def _refresh(self):
    self._refreshed_at = rl.get_time()
    self._follow = ui_state.params.get(FOLLOW_PARAM, return_default=True)
    stored = read_offset_kph(ui_state.params)
    if not self._follow or (self._wheel.idle and stored != self._wheel.value):
      self._wheel.set_value(stored)
      self._on_change()
    self._note.set_text(tr("Raising this can speed the car up at once.") if self._follow else tr("Follow road speed limit is off."))

  def _save(self, offset: int):
    params = ui_state.params
    if params.get(FOLLOW_PARAM, return_default=True) and offset != read_offset_kph(params):
      params.put(OFFSET_PARAM, offset, block=True)
    self._refresh()
    self._on_change()

  def _update_state(self):
    super()._update_state()
    if rl.get_time() - self._refreshed_at >= self.REFRESH_SECONDS:
      self._refresh()

  def _handle_mouse_event(self, mouse_event: MouseEvent):
    if mouse_event.left_pressed:
      self._press_pos = mouse_event.pos
    super()._handle_mouse_event(mouse_event)

  def _back_enabled(self) -> bool:
    # A sideways swipe that drifts down must not close the screen; swipe down from above the strip to close.
    if self._press_pos is None:
      return True
    return not rl.check_collision_point_rec(rl.Vector2(self._press_pos.x, self._press_pos.y), self._wheel.rect)

  def _render(self, rect: rl.Rectangle):
    applied = max(MIN_ROAD_TARGET_KPH, EXAMPLE_LIMIT_KPH + self._wheel.shown_value)
    self._example.set_text(tr("Limit {} → up to {}").format(EXAMPLE_LIMIT_KPH, applied) if self._follow else "")
    self._example.render(rl.Rectangle(rect.x, rect.y + 18, rect.width, 56))
    self._wheel.render(rl.Rectangle(rect.x, rect.y + 78, rect.width, 104))
    self._unit.render(rl.Rectangle(rect.x, rect.y + 176, rect.width, 24))
    self._note.render(rl.Rectangle(rect.x, rect.y + 204, rect.width, 32))


class DrivingLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._personality_toggle = BigMultiParamToggle(tr("driving personality"), "LongitudinalPersonality", [tr("aggressive"), tr("standard"), tr("relaxed")],
                                                   description=tr("Standard is recommended.\n"  # noqa: ISC002
                                                                  "Aggressive follows closer, with firmer gas and braking.\n"  # noqa: ISC002
                                                                  "Relaxed follows at the same distance as Standard, with gentler acceleration.\n"  # noqa: ISC002
                                                                  "Use the steering wheel distance button on supported cars."))
    self._manual_reference = ManualReferenceButton()
    ldw_toggle = BigParamControl(tr("lane departure warnings"), "IsLdwEnabled",
                                 description=tr("Warn when you drift across a detected lane line.\n"  # noqa: ISC002
                                                "Only above 31 mph (50 km/h), with no turn signal."))
    monitoring = BY_KEY["AlwaysOnDM"]  # oniq: its text depends on whose comma this is
    dm_alerts_toggle = BigParamControl(tr(monitoring.title), monitoring.key, description=tr(monitoring.description))
    self._road_limit_toggle = BigParamControl(tr("follow road speed limit"), FOLLOW_PARAM,
                                             toggle_callback=self._set_road_limit_enabled,
                                             description=tr("Swipe sideways to adjust the posted road limit by up to 30 km/h. "  # noqa: ISC002
                                                            "Cruise stays at or below your set speed.\n"  # noqa: ISC002
                                                            "Turning this off can speed the car up to your set speed right away. "  # noqa: ISC002
                                                            "Camera slowdown has its own setting."))
    self._road_offset = BigButton(tr("road speed allowance"))
    self._offset_picker = RoadOffsetPicker(self._refresh_road_offset)
    self._road_offset.set_click_callback(lambda: gui_app.push_widget(self._offset_picker))
    for widget in (self._road_limit_toggle, self._road_offset):
      widget.set_visible(lambda: ui_state.CP is not None and supports_road_speed_limit(ui_state.CP))
    speed_camera_toggle = BigParamControl(tr("speed camera slowdown"), "SpeedCameraSlowdown",
                                          description=tr("With openpilot longitudinal, slow down gently for speed cameras reported by the stock navigation.\n"  # noqa: ISC002
                                                         "Keep watching the road and control speed when needed."))
    speed_camera_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    lever_lane_change_toggle = BigParamControl(tr("lane change by turn signal"), "OniqLeverLaneChange",
                                               description=tr("Turn on the signal and openpilot changes lanes once that side is clear, "  # noqa: ISC002
                                                              "with no steering nudge.\nMinimum speed is 20 km/h by default. Steer the other way, "  # noqa: ISC002
                                                              "release a held lever or tap the other side to cancel."))
    lever_lane_change_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == IONIQ_9)
    lead_depart_toggle = BigParamControl(tr("lead departure alert"), "OniqLeadDepartAlert",
                                         description=tr("When the car ahead leaves and yours is still stopped, show a notice and play a short sound. "  # noqa: ISC002
                                                        "Works while openpilot controls the speed.\n"  # noqa: ISC002
                                                        "The car does not start by itself. It can also sound when only the car ahead leaves on a red light. "  # noqa: ISC002
                                                        "Check the traffic light yourself.\n"  # noqa: ISC002
                                                        "Turned off, these moments are still recorded."))
    lead_depart_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    enable_openpilot = BigParamControl(tr("enable openpilot"), "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback,
                                       description=tr("Enable to use openpilot driver assistance.\n"  # noqa: ISC002
                                                      "Disable to use your car's stock driver assistance."))

    experimental_panel = ExperimentalLayoutMici()
    self._experimental_btn = BigButton(tr("experimental features"), "", gui_app.texture("icons_mici/settings/developer_icon.png", 64, 60))
    self._experimental_btn.set_click_callback(lambda: gui_app.push_widget(experimental_panel))

    self._scroller.add_widgets([
      enable_openpilot,
      self._personality_toggle,
      self._road_limit_toggle,
      self._road_offset,
      speed_camera_toggle,
      lever_lane_change_toggle,
      lead_depart_toggle,
      dm_alerts_toggle,
      ldw_toggle,
      self._experimental_btn,
      self._manual_reference,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", dm_alerts_toggle),
      ("SpeedCameraSlowdown", speed_camera_toggle),
      ("OniqLeverLaneChange", lever_lane_change_toggle),
      ("OniqLeadDepartAlert", lead_depart_toggle),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    enable_openpilot.set_enabled(lambda: not ui_state.engaged)
    dm_alerts_toggle.set_enabled(not ui_state.params.get_bool("AlwaysOnDMLock"))

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()

    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._personality_toggle.set_value(self._personality_toggle._options[personality])
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _set_road_limit_enabled(self, enabled: bool):
    self._road_offset.set_enabled(enabled)

  def _refresh_road_offset(self):
    self._road_offset.set_value(road_offset_text(read_offset_kph(ui_state.params)))

  def _update_toggles(self):
    ui_state.update_params()
    self._manual_reference.refresh()
    follow = ui_state.params.get(FOLLOW_PARAM, return_default=True)
    self._road_limit_toggle.set_checked(follow)
    self._set_road_limit_enabled(follow)
    self._refresh_road_offset()

    if ui_state.CP is not None:
      self._personality_toggle.set_visible(ui_state.has_longitudinal_control)

    # Refresh toggles from params to mirror external changes
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))
