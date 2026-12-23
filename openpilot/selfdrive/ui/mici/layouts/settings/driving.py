from collections.abc import Callable

import raylib_nb as rl

from opendbc.car.hyundai.values import CAR as HyundaiCar
from openpilot.cereal import log
from openpilot.oniq.driver_style.ui import ManualReferenceButton
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM, MIN_OFFSET_KPH, MAX_OFFSET_KPH, read_offset_kph, supports_road_speed_limit

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialogBase
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.widgets.button import Button
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedButton
from openpilot.system.ui.lib.multilang import tr

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


def road_offset_text(offset: int) -> str:
  return f"{offset:+d} km/h".replace("-", "−") if offset else "0 km/h"


class RoadOffsetPicker(BigDialogBase):
  def __init__(self, on_change: Callable[[], None]):
    super().__init__()
    self._on_change = on_change
    self._value = self._child(UnifiedLabel("", 46, FontWeight.BOLD, alignment=TextAlignment.CENTER,
                                           alignment_vertical=TextAlignmentVertical.MIDDLE))
    self._decrease = self._child(Button("−1", lambda: self._step(-1)))
    self._increase = self._child(Button("+1", lambda: self._step(1)))
    self._decrease.set_enabled(lambda: self.enabled and not self.is_dismissing and self._offset > MIN_OFFSET_KPH)
    self._increase.set_enabled(lambda: self.enabled and not self.is_dismissing and self._offset < MAX_OFFSET_KPH)
    self._offset = 0

  def show_event(self):
    super().show_event()
    self._refresh()

  def _refresh(self):
    self._offset = read_offset_kph(ui_state.params)
    self._value.set_text(road_offset_text(self._offset))

  def _step(self, step: int):
    params = ui_state.params
    if params.get(FOLLOW_PARAM, return_default=True):
      offset = max(MIN_OFFSET_KPH, min(MAX_OFFSET_KPH, read_offset_kph(params) + step))
      params.put(OFFSET_PARAM, offset, block=True)
    self._refresh()
    self._on_change()

  def _render(self, rect: rl.Rectangle):
    self._value.render(rl.Rectangle(rect.x, rect.y + 20, rect.width, 48))
    center = rect.x + rect.width / 2
    width, height, gap = 200, 140, 16
    self._decrease.render(rl.Rectangle(center - width - gap / 2, rect.y + 80, width, height))
    self._increase.render(rl.Rectangle(center + gap / 2, rect.y + 80, width, height))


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
    lead_smooth_toggle = BigParamControl(tr("steady lead display"), "OniqLeadSmooth",
                                         description=tr("Keep the car ahead from blinking on the instrument cluster. "  # noqa: ISC002
                                                        "Works with cluster car icons on. Applies from the next drive."))
    lead_smooth_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lead_smooth_toggle.set_enabled(lambda: not ui_state.started)
    lane_change_icon_toggle = BigParamControl(tr("cluster lane change icon"), "OniqLaneChangeIcon",
                                              description=tr("Show the lane change icons on the instrument cluster while openpilot is driving. "  # noqa: ISC002
                                                             "They mean openpilot can change lanes, not that the next lane is clear. "  # noqa: ISC002
                                                             "Always check the lane yourself. Applies from the next drive."))
    lane_change_icon_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lane_change_icon_toggle.set_enabled(lambda: not ui_state.started)
    corner_radar_toggle = BigParamControl(tr("corner radar activation"), "OniqCornerRadarActivate",
                                          toggle_callback=restart_needed_callback,
                                          description=tr("Request stock corner radar display data. Applies from the next drive. "  # noqa: ISC002
                                                         "Turn off if the stock HDA display, navigation or warning lights change unexpectedly."))
    corner_radar_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    corner_radar_toggle.set_enabled(lambda: not ui_state.started)
    standstill_engage_toggle = BigParamControl(tr("engage at a stop"), "OniqStandstillEngage",
                                               description=tr("While stopped, one press of SET or RES engages even if cruise is off.\n"  # noqa: ISC002
                                                              "The car may set off at once if the road ahead is clear. "  # noqa: ISC002
                                                              "Applies from the next drive."))
    standstill_engage_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9 and
                                         ui_state.has_longitudinal_control)
    standstill_engage_toggle.set_enabled(lambda: not ui_state.started)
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
      lead_smooth_toggle,
      lane_change_icon_toggle,
      corner_radar_toggle,
      standstill_engage_toggle,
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
      ("OniqLeadSmooth", lead_smooth_toggle),
      ("OniqLaneChangeIcon", lane_change_icon_toggle),
      ("OniqCornerRadarActivate", corner_radar_toggle),
      ("OniqStandstillEngage", standstill_engage_toggle),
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
