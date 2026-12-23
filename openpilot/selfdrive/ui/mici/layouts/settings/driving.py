from collections.abc import Callable

import raylib_nb as rl

from opendbc.car.hyundai.values import CAR as HyundaiCar
from openpilot.cereal import log
from openpilot.oniq.driver_style.ui import ManualReferenceButton
from openpilot.oniq.long.road_speed_limit import (FOLLOW_PARAM, OFFSET_PARAM, MIN_OFFSET_KPH, MAX_OFFSET_KPH, MIN_ROAD_TARGET_KPH,
                                                 read_offset_kph, supports_road_speed_limit)

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialogBase
from openpilot.system.ui.lib.application import FontWeight, MouseEvent, MousePos, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.widgets.button import Button
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedButton
from openpilot.system.ui.lib.multilang import tr

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


def road_offset_text(offset: int) -> str:
  return f"{offset:+d} km/h".replace("-", "−") if offset else "0 km/h"


EXAMPLE_LIMIT_KPH = 50


class HoldButton(Button):
  """Steps once on a tap, or repeatedly while held."""
  HOLD_DELAY = 0.5

  def __init__(self, text: str, on_step: Callable[[], None], repeat_interval: float, font_size: int):
    super().__init__(text, font_size=font_size)
    self._on_step = on_step
    self._repeat_interval = repeat_interval
    self._next_repeat = 0.0
    self._repeated = False

  def _handle_mouse_press(self, mouse_pos: MousePos):
    self._next_repeat = rl.get_time() + self.HOLD_DELAY
    self._repeated = False

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if not self._repeated:
      self._on_step()

  def _process_mouse_events(self):
    # Repeat only after this frame's input, so a release or slide-off on a due frame adds no step.
    super()._process_mouse_events()
    if self.is_pressed and rl.get_time() >= self._next_repeat:
      self._next_repeat = rl.get_time() + self._repeat_interval
      self._repeated = True
      self._on_step()


class RoadOffsetPicker(BigDialogBase):
  REFRESH_SECONDS = 0.5  # the phone app can change the setting while this is open

  def __init__(self, on_change: Callable[[], None]):
    super().__init__()
    self._on_change = on_change
    self._offset = 0
    self._follow = True
    self._refreshed_at = 0.0
    self._press_pos: MousePos | None = None

    def label(size, weight=FontWeight.MEDIUM, color=rl.WHITE):
      return self._child(UnifiedLabel("", size, weight, color, alignment=TextAlignment.CENTER,
                                      alignment_vertical=TextAlignmentVertical.MIDDLE))

    self._value = label(60, FontWeight.BOLD)
    self._unit = label(22, color=rl.GRAY)
    self._example = label(32)
    self._note = label(24, color=rl.GRAY)
    self._unit.set_text("km/h")

    self._decrease = self._child(HoldButton("−5", lambda: self._step(-5), 0.3, 60))
    self._increase = self._child(HoldButton("+5", lambda: self._step(5), 0.3, 60))
    self._decrease_one = self._child(HoldButton("−1", lambda: self._step(-1), 0.15, 36))
    self._increase_one = self._child(HoldButton("+1", lambda: self._step(1), 0.15, 36))
    for button in (self._decrease, self._decrease_one):
      button.set_enabled(lambda: self._editable() and self._offset > MIN_OFFSET_KPH)
    for button in (self._increase, self._increase_one):
      button.set_enabled(lambda: self._editable() and self._offset < MAX_OFFSET_KPH)

  def _editable(self) -> bool:
    return self.enabled and not self.is_dismissing and self._follow

  def show_event(self):
    super().show_event()
    self._refresh()

  def _refresh(self):
    self._refreshed_at = rl.get_time()
    self._follow = ui_state.params.get(FOLLOW_PARAM, return_default=True)
    self._offset = read_offset_kph(ui_state.params)
    self._value.set_text(f"{self._offset:+d}".replace("-", "−") if self._offset else "0")
    applied = max(MIN_ROAD_TARGET_KPH, EXAMPLE_LIMIT_KPH + self._offset)
    self._example.set_text(tr("Limit {} → up to {}").format(EXAMPLE_LIMIT_KPH, applied) if self._follow else "")
    self._note.set_text(tr("Saved at once. Applies from the next drive.") if self._follow else
                        tr("Follow road speed limit is off."))

  def _update_state(self):
    super()._update_state()
    if rl.get_time() - self._refreshed_at >= self.REFRESH_SECONDS:
      self._refresh()
      self._on_change()

  def _step(self, step: int):
    params = ui_state.params
    if params.get(FOLLOW_PARAM, return_default=True):
      offset = read_offset_kph(params)
      if abs(step) == 1:
        offset += step
      else:  # 5 km/h steps land on multiples of 5
        offset = (offset // 5 + 1) * 5 if step > 0 else -(-offset // 5 + 1) * 5
      params.put(OFFSET_PARAM, max(MIN_OFFSET_KPH, min(MAX_OFFSET_KPH, offset)), block=True)
    self._refresh()
    self._on_change()

  def _handle_mouse_event(self, mouse_event: MouseEvent):
    if mouse_event.left_pressed:
      self._press_pos = mouse_event.pos
    super()._handle_mouse_event(mouse_event)

  def _back_enabled(self) -> bool:
    # A finger sliding down while tapping or holding a button must not close the screen and drop the input.
    if self._press_pos is None:
      return True
    pos = rl.Vector2(self._press_pos.x, self._press_pos.y)
    buttons = (self._decrease, self._increase, self._decrease_one, self._increase_one)
    return not any(rl.check_collision_point_rec(pos, button.rect) for button in buttons)

  def _render(self, rect: rl.Rectangle):
    center = rect.x + rect.width / 2
    big_width, big_height = 164, 134
    self._decrease.render(rl.Rectangle(rect.x + 8, rect.y + 22, big_width, big_height))
    self._increase.render(rl.Rectangle(rect.x + rect.width - 8 - big_width, rect.y + 22, big_width, big_height))
    self._value.render(rl.Rectangle(center - 90, rect.y + 20, 180, 50))
    self._unit.render(rl.Rectangle(center - 90, rect.y + 68, 180, 22))
    self._decrease_one.render(rl.Rectangle(center - 90, rect.y + 92, 86, 64))
    self._increase_one.render(rl.Rectangle(center + 4, rect.y + 92, 86, 64))
    self._example.render(rl.Rectangle(rect.x, rect.y + 164, rect.width, 38))
    self._note.render(rl.Rectangle(rect.x, rect.y + 204, rect.width, 30))


class DrivingLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._personality_toggle = BigMultiParamToggle(tr("driving personality"), "LongitudinalPersonality", [tr("aggressive"), tr("standard"), tr("relaxed")],
                                                   description=tr("Standard is recommended.\n"  # noqa: ISC002
                                                                  "Aggressive follows closer, with firmer gas and braking.\n"  # noqa: ISC002
                                                                  "Relaxed follows at the same distance as Standard, with gentler acceleration.\n"  # noqa: ISC002
                                                                  "Use the steering wheel distance button on supported cars."))
    self._manual_reference = ManualReferenceButton()
    self._initial_cruise_speed = InitialCruiseSpeedButton()
    self._initial_cruise_speed.set_visible(lambda: ui_state.CP is not None and ui_state.has_longitudinal_control and not ui_state.CP.pcmCruise)
    ldw_toggle = BigParamControl(tr("lane departure warnings"), "IsLdwEnabled",
                                 description=tr("Warn when you drift across a detected lane line.\n"  # noqa: ISC002
                                                "Only above 31 mph (50 km/h), with no turn signal."))
    dm_alerts_toggle = BigParamControl(tr("Driver Monitoring Alerts"), "AlwaysOnDM",
                                       description=tr("Turn on distraction and unresponsiveness alerts whether or not openpilot is engaged. "  # noqa: ISC002
                                                      "Turning this off also disables driver-monitoring slowdown and disengagement."))
    hud_extras_toggle = BigParamControl(tr("driving screen extras"), "OniqHudExtras",
                                        description=tr("Show the clock, the gap to the car ahead and blind-spot warnings on the driving screen.\n"  # noqa: ISC002
                                                       "Display only. Does not change how the car drives."))
    signal_shadow_toggle = BigParamControl(tr("traffic light observation"), "OniqSignalShadow",
                                           description=tr("Show observed red lights and record experimental stop decisions. "  # noqa: ISC002
                                                          "Does not control braking. Applies from the next drive."))
    signal_shadow_toggle.set_enabled(lambda: not ui_state.started)
    cluster_cars_toggle = BigParamControl(tr("cluster car icons"), "OniqClusterCars",
                                          description=tr("Show vehicles ahead and beside you as car icons on the instrument cluster."  # noqa: ISC002
                                                         " Applies from the next drive."))
    cluster_cars_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    corner_radar_toggle = BigParamControl(tr("corner radar activation"), "OniqCornerRadarActivate",
                                          toggle_callback=restart_needed_callback,
                                          description=tr("Request stock corner radar display data. Applies from the next drive. "  # noqa: ISC002
                                                         "Turn off if the stock HDA display, navigation or warning lights change unexpectedly."))
    corner_radar_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    corner_radar_toggle.set_enabled(lambda: not ui_state.started)
    smooth_stop_toggle = BigParamControl(tr("smooth stop"), "SmoothStop",
                                         description=tr("With openpilot longitudinal, brake lightly in the last moment of a stop "  # noqa: ISC002
                                                        "and hold firmly only after the car has stopped.\n"  # noqa: ISC002
                                                        "Applies from the next drive. Not an emergency braking function."))
    smooth_stop_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    self._road_limit_toggle = BigParamControl(tr("follow road speed limit"), FOLLOW_PARAM,
                                             toggle_callback=self._set_road_limit_enabled,
                                             description=tr("Use - or + to adjust the posted road limit by up to 30 km/h. "  # noqa: ISC002
                                                            "Cruise stays at or below your set speed.\n"  # noqa: ISC002
                                                            "Applies from the next drive. Camera slowdown has its own setting."))
    self._road_offset = BigButton(tr("road speed allowance"))
    self._offset_picker = RoadOffsetPicker(self._refresh_road_offset)
    self._road_offset.set_click_callback(lambda: gui_app.push_widget(self._offset_picker))
    for widget in (self._road_limit_toggle, self._road_offset):
      widget.set_visible(lambda: ui_state.CP is not None and supports_road_speed_limit(ui_state.CP))
    speed_camera_toggle = BigParamControl(tr("speed camera slowdown"), "SpeedCameraSlowdown",
                                          description=tr("With openpilot longitudinal, slow down gently for speed cameras reported by the stock navigation.\n"  # noqa: ISC002
                                                         "Keep watching the road and control speed when needed."))
    speed_camera_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    lane_center_toggle = BigParamControl(tr("lane centring"), "OniqLaneCenterBias",
                                         description=tr("Slowly nudge the car toward the middle of the lane, up to about 20 cm.\n"  # noqa: ISC002
                                                        "Pauses in curves, while signalling or changing lanes, near a line and when you steer."))
    lever_lane_change_toggle = BigParamControl(tr("lane change by turn signal"), "LaneChangeLeverOnly",
                                               description=tr("Turn on the signal and openpilot changes lanes once that side is clear, "  # noqa: ISC002
                                                              "with no steering nudge.\nMinimum speed is 20 km/h by default. Steer the other way, "  # noqa: ISC002
                                                              "release a held lever or tap the other side to cancel."))
    lane_change_lamp_toggle = BigParamControl(tr("keep turn signal on"), "OniqLaneChangeLamp", toggle_callback=restart_needed_callback,
                                              description=tr("Keeps the turn signal flashing until openpilot's lane change is done.\n"  # noqa: ISC002
                                                             "Your own lever always wins. Applies from the next drive."))
    early_decel_toggle = BigParamControl(tr("early slowdown for the car ahead"), "EarlyLeadDecel",
                                         description=tr("With openpilot longitudinal, when the radar sees a slower or stopped car ahead, "  # noqa: ISC002
                                                        "start slowing down gently earlier instead of braking harder later.\n"  # noqa: ISC002
                                                        "Applies from the next drive. Never brakes less than openpilot would."))
    early_decel_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    closer_stop_toggle = BigParamControl(tr("shorter stop gap behind a car"), "CloserLeadStop",
                                         description=tr("Reduce the target gap by up to 1.5 m when approaching a stopped car detected by radar. "  # noqa: ISC002
                                                        "Actual distance may vary. Applies from the next drive."))
    closer_stop_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    model_stop_toggle = BigParamControl(tr("smooth stop with no car ahead"), "SmoothModelStop",
                                        description=tr("With openpilot longitudinal, when openpilot plans a stop with no car ahead "  # noqa: ISC002
                                                       "(e.g. first at a red light), adjust braking near the stop. "  # noqa: ISC002
                                                       "The stopping position may change.\n"  # noqa: ISC002
                                                       "Applies from the next drive. This adjustment stops when a lead is detected."))
    model_stop_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    enable_openpilot = BigParamControl(tr("enable openpilot"), "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback,
                                       description=tr("Enable to use openpilot driver assistance.\n"  # noqa: ISC002
                                                      "Disable to use your car's stock driver assistance."))

    self._scroller.add_widgets([
      self._personality_toggle,
      self._initial_cruise_speed,
      self._manual_reference,
      dm_alerts_toggle,
      ldw_toggle,
      hud_extras_toggle,
      signal_shadow_toggle,
      cluster_cars_toggle,
      corner_radar_toggle,
      smooth_stop_toggle,
      self._road_limit_toggle,
      self._road_offset,
      speed_camera_toggle,
      lane_center_toggle,
      lever_lane_change_toggle,
      lane_change_lamp_toggle,
      early_decel_toggle,
      closer_stop_toggle,
      model_stop_toggle,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", dm_alerts_toggle),
      ("OniqHudExtras", hud_extras_toggle),
      ("OniqSignalShadow", signal_shadow_toggle),
      ("OniqClusterCars", cluster_cars_toggle),
      ("OniqCornerRadarActivate", corner_radar_toggle),
      ("SmoothStop", smooth_stop_toggle),
      ("SpeedCameraSlowdown", speed_camera_toggle),
      ("OniqLaneCenterBias", lane_center_toggle),
      ("LaneChangeLeverOnly", lever_lane_change_toggle),
      ("OniqLaneChangeLamp", lane_change_lamp_toggle),
      ("EarlyLeadDecel", early_decel_toggle),
      ("CloserLeadStop", closer_stop_toggle),
      ("SmoothModelStop", model_stop_toggle),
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
    self._initial_cruise_speed.refresh()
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
