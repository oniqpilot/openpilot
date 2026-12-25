import math
from collections.abc import Callable

import raylib_nb as rl

from opendbc.car.hyundai.values import CAR as HyundaiCar
from openpilot.cereal import log
from openpilot.oniq.driver_style.ui import ManualReferenceButton
from openpilot.oniq.long.road_speed_limit import (FOLLOW_PARAM, OFFSET_PARAM, MIN_OFFSET_KPH, MAX_OFFSET_KPH, MIN_ROAD_TARGET_KPH,
                                                 read_offset_kph, supports_road_speed_limit)

from openpilot.oniq.settings.ui import changeable_in_park
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialogBase
from openpilot.system.ui.lib.application import FontWeight, MouseEvent, MousePos, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.lib.scroll_panel2 import GuiScrollPanel2, ScrollState, MIN_DRAG_PIXELS, MIN_VELOCITY_FOR_CLICKING
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedButton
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
    next_turn_toggle = BigParamControl(tr("next turn display"), "OniqNextTurn",
                                       description=tr("Show the next left or right turn and the distance to it "  # noqa: ISC002
                                                       "on the driving screen while the stock navigation guides you.\n"  # noqa: ISC002
                                                       "Display only. Does not change how the car drives. "  # noqa: ISC002
                                                       "The distance can differ from the navigation by about 20 m. "  # noqa: ISC002
                                                       "Slight turns, U-turns and highway exits are not shown.\n"  # noqa: ISC002
                                                       "Needs speed camera slowdown to be on."))
    next_turn_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9 and
                                 ui_state.has_longitudinal_control)
    signal_shadow_toggle = BigParamControl(tr("traffic light observation"), "OniqSignalShadow",
                                           description=tr("Show observed red lights and record experimental stop decisions. "  # noqa: ISC002
                                                          "Does not control braking. Applies after the car is turned off and on."))
    signal_shadow_toggle.set_enabled(changeable_in_park)
    light_notice_toggle = BigParamControl(tr("traffic light notice (experimental)"), "OniqLightNotice",
                                          description=tr("Standing first in line, shows and says the light the camera sees: green for straight on, "  # noqa: ISC002
                                                         "left arrow, and red again after that. "  # noqa: ISC002
                                                         "It does not start the car and never touches the gas or the brake.\n"  # noqa: ISC002
                                                         "It can be wrong, does not know your lane and does not see people. "  # noqa: ISC002
                                                         "Always check the light and the crossing yourself. "  # noqa: ISC002
                                                         "The notice may come after you have already driven off. "  # noqa: ISC002
                                                         "If the car moves and stops again, it starts over and may not tell the red. "  # noqa: ISC002
                                                         "The voice is machine-made.\n"  # noqa: ISC002
                                                         "Applies after the car is turned off and on."))
    light_notice_toggle.set_enabled(changeable_in_park)
    person_shadow_toggle = BigParamControl(tr("pedestrian slowdown record"), "OniqPersonShadow",
                                           description=tr("Record where the car would have slowed gently for people. "  # noqa: ISC002
                                                          "Records only. Does not slow the car. Applies after the car is turned off and on."))
    person_shadow_toggle.set_enabled(changeable_in_park)
    cluster_cars_toggle = BigParamControl(tr("cluster car icons"), "OniqClusterCars",
                                          description=tr("Show vehicles ahead and beside you as car icons on the instrument cluster."  # noqa: ISC002
                                                         " Applies from the next drive."))
    cluster_cars_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lead_smooth_toggle = BigParamControl(tr("steady lead display"), "OniqLeadSmooth",
                                         description=tr("Keep the car ahead from blinking on the instrument cluster. "  # noqa: ISC002
                                                        "Works with cluster car icons on. Applies after the car is turned off and on."))
    lead_smooth_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lead_smooth_toggle.set_enabled(changeable_in_park)
    lane_change_icon_toggle = BigParamControl(tr("cluster lane change icon"), "OniqLaneChangeIcon",
                                              description=tr("Show the lane change icons on the instrument cluster. "  # noqa: ISC002
                                                             "Green while openpilot is steering, gray on the side with a car in the blind spot, "  # noqa: ISC002
                                                             "off while stopped. "  # noqa: ISC002
                                                             "Green does not mean that the next lane is clear. Always check the lane yourself. "  # noqa: ISC002
                                                             "On by default. Changes apply after the car is turned off and on."))
    lane_change_icon_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lane_change_icon_toggle.set_enabled(changeable_in_park)
    corner_radar_toggle = BigParamControl(tr("corner radar activation"), "OniqCornerRadarActivate",
                                          description=tr("Request stock corner radar display data. Applies after the car is turned off and on. "  # noqa: ISC002
                                                         "Turn off if the stock HDA display, navigation or warning lights change unexpectedly."))
    corner_radar_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    corner_radar_toggle.set_enabled(changeable_in_park)
    standstill_steer_toggle = BigParamControl(tr("standstill steering test"), "StandstillSteerTest",
                                              description=tr("Turns the steering wheel by itself, step by step up to 175 degrees each way, "  # noqa: ISC002
                                                             "while the car stands still.\n"  # noqa: ISC002
                                                             "Only in an empty flat lot with nobody near. "  # noqa: ISC002
                                                             "Hold the brake, press SET, then use one turn signal. Release the brake to stop.\n"  # noqa: ISC002
                                                             "While this is on, openpilot does not drive. It turns off with the car."))
    standstill_steer_toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9 and
                                        ui_state.has_longitudinal_control)
    standstill_steer_toggle.set_enabled(lambda: not ui_state.engaged)
    smooth_stop_toggle = BigParamControl(tr("smooth stop"), "SmoothStop",
                                         description=tr("With openpilot longitudinal, brake lightly in the last moment of a stop "  # noqa: ISC002
                                                        "and hold firmly only after the car has stopped.\n"  # noqa: ISC002
                                                        "A change in that last moment applies from the next stop. Not an emergency braking function."))
    smooth_stop_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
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
    garage_speed_toggle = BigParamControl(tr("slower in car parks"), "OniqGarageSpeed",
                                          description=tr("With openpilot longitudinal, drive at most 20 km/h in an underground car park, "  # noqa: ISC002
                                                         "and slow to about 12 km/h by the foot of a down ramp.\n"  # noqa: ISC002
                                                         "Never faster than openpilot would drive. It starts after you come down a ramp. "  # noqa: ISC002
                                                         "A flat way in, or a start inside, is not recognised until the next down ramp.\n"  # noqa: ISC002
                                                         "It does not see people or pillars. Watch the road yourself. The accelerator overrides it."))
    garage_speed_toggle.set_visible(lambda: ui_state.has_longitudinal_control and ui_state.CP is not None and
                                    ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    alley_speed_toggle = BigParamControl(tr("slower in alleys"), "OniqAlleySpeed",
                                         description=tr("With openpilot longitudinal, drive at most 20 km/h in narrow alleys and on steep car park ramps, "  # noqa: ISC002
                                                        "and speed up gently there.\n"  # noqa: ISC002
                                                        "Never faster than openpilot would drive. "  # noqa: ISC002
                                                        "It starts about 15 m into the alley, from how narrow the camera sees the way. "  # noqa: ISC002
                                                        "It can miss an alley, or take a narrow one-lane road for one.\n"  # noqa: ISC002
                                                        "It does not see people or cars coming out of a side street. Watch the road yourself. "  # noqa: ISC002
                                                        "Pressing the accelerator above 24 km/h turns it off until the end of the alley."))
    alley_speed_toggle.set_visible(lambda: ui_state.has_longitudinal_control and ui_state.CP is not None and
                                   ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lane_center_toggle = BigParamControl(tr("lane centring"), "OniqLaneCenterBias",
                                         description=tr("Slowly nudge the car toward the middle of the lane, up to about 20 cm.\n"  # noqa: ISC002
                                                        "Pauses in curves, while signalling or changing lanes, near a line and when you steer."))
    steer_smooth_toggle = BigParamControl(tr("smoother steering"), "OniqSteerSmooth",
                                          description=tr("Take the small back-and-forth jumps out of the steering request, so the wheel shakes less in turns.\n"  # noqa: ISC002
                                                         "Steering follows about 0.1 seconds later."))
    steady_hand_toggle = BigParamControl(tr("keep steering when the wheel shakes"), "OniqSteadyHand",
                                         description=tr("Tell the wheel's own shaking from your hand, so openpilot does not let go in the middle of a turn.\n"  # noqa: ISC002
                                                        "It still gives way when you push the wheel one way."))
    for toggle in (steer_smooth_toggle, steady_hand_toggle):
      toggle.set_visible(lambda: ui_state.CP is not None and ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    lever_lane_change_toggle = BigParamControl(tr("lane change by turn signal"), "LaneChangeLeverOnly",
                                               description=tr("Turn on the signal and openpilot changes lanes once that side is clear, "  # noqa: ISC002
                                                              "with no steering nudge.\nMinimum speed is 20 km/h by default. Steer the other way, "  # noqa: ISC002
                                                              "release a held lever or tap the other side to cancel."))
    lane_change_lamp_toggle = BigParamControl(tr("keep turn signal on"), "OniqLaneChangeLamp", toggle_callback=restart_needed_callback,
                                              description=tr("Keeps the turn signal flashing until openpilot's lane change is done.\n"  # noqa: ISC002
                                                             "Your own lever always wins. Applies from the next drive."))
    lane_change_wait_toggle = BigParamControl(tr("wait for a gap to change lanes"), "OniqLaneChangeWait",
                                              description=tr("Experimental. If the next lane is not clear when you signal, keep the signal on, "  # noqa: ISC002
                                                             "slow down slightly and change lanes once the lane stays clear. "  # noqa: ISC002
                                                             "It goes by itself only between 30 and 70 km/h; otherwise signal again.\n"  # noqa: ISC002
                                                             "It waits up to 10 seconds. If it has not changed lanes by then, the request ends: signal again.\n"  # noqa: ISC002
                                                             "If only the blind-spot light was on, it changes by itself only when that light goes out early.\n"  # noqa: ISC002
                                                             "Tap the other side, brake or steer the other way to cancel.\n"  # noqa: ISC002
                                                             "The car cannot see what is behind you. Check behind you.\n"  # noqa: ISC002
                                                             "Needs lane change by turn signal and keep turn signal on. Applies from the next drive."))
    early_decel_toggle = BigParamControl(tr("early slowdown for the car ahead"), "EarlyLeadDecel",
                                         description=tr("With openpilot longitudinal, when the radar sees a slower or stopped car ahead, "  # noqa: ISC002
                                                        "start slowing down gently earlier instead of braking harder later.\n"  # noqa: ISC002
                                                        "Never brakes less than openpilot would."))
    early_decel_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    closer_stop_toggle = BigParamControl(tr("shorter stop gap behind a car"), "CloserLeadStop",
                                         description=tr("Reduce the target gap by up to 1.5 m when approaching a stopped car detected by radar. "  # noqa: ISC002
                                                        "Actual distance may vary. Turned off while adjusting a stop, it finishes that stop first."))
    closer_stop_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    model_stop_toggle = BigParamControl(tr("smooth stop with no car ahead"), "SmoothModelStop",
                                        description=tr("With openpilot longitudinal, when openpilot plans a stop with no car ahead "  # noqa: ISC002
                                                       "(e.g. first at a red light), adjust braking near the stop. "  # noqa: ISC002
                                                       "The stopping position may change.\n"  # noqa: ISC002
                                                       "Turned off while adjusting a stop, it finishes that stop first. "  # noqa: ISC002
                                                       "This adjustment stops when a lead is detected."))
    model_stop_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    ramp_boost_toggle = BigParamControl(tr("gentler on steep ramps"), "OniqRampBoostGate",
                                        description=tr("With openpilot longitudinal, drop the extra acceleration on steep uphill ramps at low speed. "  # noqa: ISC002
                                                       "What openpilot itself asks for is unchanged.\n"  # noqa: ISC002
                                                       "Applies from the next drive. It does not slow the car for the top of a ramp."))
    ramp_boost_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    lead_depart_toggle = BigParamControl(tr("lead departure alert"), "OniqLeadDepartAlert",
                                         description=tr("When the car ahead leaves and yours is still stopped, show a notice and play a short sound. "  # noqa: ISC002
                                                        "Works while openpilot controls the speed.\n"  # noqa: ISC002
                                                        "The car does not start by itself. It can also sound when only the car ahead leaves on a red light. "  # noqa: ISC002
                                                        "Check the traffic light yourself.\n"  # noqa: ISC002
                                                        "Turned off, these moments are still recorded."))
    lead_depart_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    blinker_yield_toggle = BigParamControl(tr("make room when signalling"), "OniqBlinkerYield",
                                           description=tr("With openpilot longitudinal, if a car is beside you when you signal, "  # noqa: ISC002
                                                          "stop accelerating and slow down slightly for a few seconds. "  # noqa: ISC002
                                                          "Below 36 km/h it only stops accelerating.\n"  # noqa: ISC002
                                                          "The car cannot see what is behind you. Check behind you before signalling.\n"  # noqa: ISC002
                                                          "Applies from the next drive. It can also act when you signal for a turn."))
    blinker_yield_toggle.set_visible(lambda: ui_state.has_longitudinal_control)
    close_up_toggle = BigParamControl(tr("stop closer behind a car (experimental)"), "OniqCloseUp",
                                      description=tr("With openpilot longitudinal, behind a stopped car, roll on at about 1 km/h and stop about 3 m away. "  # noqa: ISC002
                                                     "If it has already stopped, it creeps closer. "  # noqa: ISC002
                                                     "Starts only when the camera sees no person or two-wheeler in between.\n"  # noqa: ISC002
                                                     "Experimental. The camera can miss people and bikes between the cars, more often at night, "  # noqa: ISC002
                                                     "and cannot see low objects near the bumper. "  # noqa: ISC002
                                                     "It does not see stop lines or crosswalks and may cross them. "  # noqa: ISC002
                                                     "Use it by day with nobody around, and keep your foot over the brake.\n"  # noqa: ISC002
                                                     "When the device is too slow or too hot, it takes a break of half a minute to five minutes "  # noqa: ISC002
                                                     "and tries again. "  # noqa: ISC002
                                                     "Meanwhile the car just stays where it stopped, and the screen says so. "  # noqa: ISC002
                                                     "After a fault it stays off for that drive.\n"  # noqa: ISC002
                                                     "Pressing the brake or accelerator ends it at once. Changes apply from the next drive."))
    close_up_toggle.set_visible(lambda: ui_state.has_longitudinal_control and ui_state.CP is not None and
                                ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
    start_button_toggle = BigParamControl(tr("start with the RES button (experimental)"), "OniqStartButton",
                                          description=tr("With openpilot longitudinal, press RES once while stopped with no car ahead. "  # noqa: ISC002
                                                         "The car first crawls, then pulls away gently.\n"  # noqa: ISC002
                                                         "It does not read the light. A wrong press at a red light moves the car about 2 m, more downhill. "  # noqa: ISC002
                                                         "Then it stops again.\n"  # noqa: ISC002
                                                         "It can miss people and bikes and may drive toward them. "  # noqa: ISC002
                                                         "It does not see people beside the path and drives past them. "  # noqa: ISC002
                                                         "Press only after you have checked the light and the way. Keep your foot over the brake.\n"  # noqa: ISC002
                                                         "Once it stops again, it stands until you press RES or the accelerator, "  # noqa: ISC002
                                                         "also when the car ahead drives off or the light turns green. "  # noqa: ISC002
                                                         "With anything within 40 m ahead RES does nothing; use the accelerator.\n"  # noqa: ISC002
                                                         "The brake or cancel ends this hold. "  # noqa: ISC002
                                                         "Switching openpilot on again is then a normal start: the car may drive off by itself.\n"  # noqa: ISC002
                                                         "While this is on, a short RES press at a standstill does not raise the set speed. "  # noqa: ISC002
                                                         "Changes apply from the next drive."))
    start_button_toggle.set_visible(lambda: ui_state.has_longitudinal_control and ui_state.CP is not None and
                                    ui_state.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9)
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
      next_turn_toggle,
      signal_shadow_toggle,
      light_notice_toggle,
      person_shadow_toggle,
      cluster_cars_toggle,
      lead_smooth_toggle,
      lane_change_icon_toggle,
      corner_radar_toggle,
      standstill_steer_toggle,
      smooth_stop_toggle,
      self._road_limit_toggle,
      self._road_offset,
      speed_camera_toggle,
      garage_speed_toggle,
      alley_speed_toggle,
      lane_center_toggle,
      steer_smooth_toggle,
      steady_hand_toggle,
      lever_lane_change_toggle,
      lane_change_lamp_toggle,
      lane_change_wait_toggle,
      early_decel_toggle,
      closer_stop_toggle,
      model_stop_toggle,
      ramp_boost_toggle,
      lead_depart_toggle,
      blinker_yield_toggle,
      close_up_toggle,
      start_button_toggle,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", dm_alerts_toggle),
      ("OniqHudExtras", hud_extras_toggle),
      ("OniqNextTurn", next_turn_toggle),
      ("OniqSignalShadow", signal_shadow_toggle),
      ("OniqLightNotice", light_notice_toggle),
      ("OniqPersonShadow", person_shadow_toggle),
      ("OniqClusterCars", cluster_cars_toggle),
      ("OniqLeadSmooth", lead_smooth_toggle),
      ("OniqLaneChangeIcon", lane_change_icon_toggle),
      ("OniqCornerRadarActivate", corner_radar_toggle),
      ("StandstillSteerTest", standstill_steer_toggle),
      ("SmoothStop", smooth_stop_toggle),
      ("SpeedCameraSlowdown", speed_camera_toggle),
      ("OniqGarageSpeed", garage_speed_toggle),
      ("OniqAlleySpeed", alley_speed_toggle),
      ("OniqLaneCenterBias", lane_center_toggle),
      ("OniqSteerSmooth", steer_smooth_toggle),
      ("OniqSteadyHand", steady_hand_toggle),
      ("LaneChangeLeverOnly", lever_lane_change_toggle),
      ("OniqLaneChangeLamp", lane_change_lamp_toggle),
      ("OniqLaneChangeWait", lane_change_wait_toggle),
      ("EarlyLeadDecel", early_decel_toggle),
      ("CloserLeadStop", closer_stop_toggle),
      ("SmoothModelStop", model_stop_toggle),
      ("OniqRampBoostGate", ramp_boost_toggle),
      ("OniqLeadDepartAlert", lead_depart_toggle),
      ("OniqBlinkerYield", blinker_yield_toggle),
      ("OniqCloseUp", close_up_toggle),
      ("OniqStartButton", start_button_toggle),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    enable_openpilot.set_enabled(lambda: not ui_state.engaged)
    lane_change_lamp_toggle.set_enabled(lambda: not ui_state.engaged)  # it starts and stops blinkerd, mid lane change too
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
