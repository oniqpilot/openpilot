import pyray as rl
from openpilot.selfdrive.hioniq_setup.intro import IntroRecord
from openpilot.selfdrive.ui.ionpilot_firstrun import is_unconfigured
from openpilot.selfdrive.ui.mici.layouts.flip_clock import SHOW_DATE, SHOW_SECONDS
from openpilot.selfdrive.ui.hioniq_pairing import PairingState
from openpilot.selfdrive.ui.mici.layouts.hioniq_connect import HioniqConnectPanel
from openpilot.selfdrive.ui.mici.layouts.ionpilot_firstrun import FirstRunTick
from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
from openpilot.selfdrive.ui.mici.layouts.settings.settings import SettingsLayout
from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import MiciOffroadAlerts
from openpilot.selfdrive.ui.mici.layouts.update_prompt import PromptTick
from openpilot.selfdrive.ui.mici.onroad.driving_overlay import DrivingOverlay
from openpilot.selfdrive.ui.mici.onroad.driver_camera_dialog import DriverCameraDialog
from openpilot.selfdrive.ui.mici.widgets.dialog import DeviceActionConfirmationDialog
from openpilot.selfdrive.ui.mici.onroad import SIDE_PANEL_WIDTH
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.selfdrive.ui.b1_badge import draw as draw_b1_badge
from openpilot.selfdrive.ui.widgets.carrot_web_dialog import CarrotWebDialog
from openpilot.selfdrive.ui.mici.layouts.onboarding import OnboardingWindow
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.system.ui.lib.application import gui_app
from openpilot.selfdrive.ui.mici.onroad.debug_plot import DebugPlot

ONROAD_DELAY = 2.5  # seconds


class MiciMainLayout(Scroller):
  def __init__(self):
    super().__init__(snap_items=True, spacing=0, pad=0, scroll_indicator=False, edge_shadows=False)

    self._prev_onroad = False
    self._prev_standstill = False
    self._onroad_time_delay: float | None = None
    self._setup = False

    # Initialize widgets
    pairing = PairingState(ui_state.params, started=lambda: ui_state.started)
    record = IntroRecord()

    def setup_done():
      return record.done() or not is_unconfigured(ui_state.params)

    def show_seconds():
      return ui_state.params.get_bool(SHOW_SECONDS)

    def show_date():
      return bool(ui_state.params.get(SHOW_DATE, return_default=True))

    self._connect_layout = HioniqConnectPanel(pairing, setup_done, show_seconds, show_date=show_date)
    self._connect_layout.set_visible(lambda: not ui_state.is_onroad())
    self._home_layout = MiciHomeLayout()
    self._alerts_layout = MiciOffroadAlerts()
    self._settings_layout = SettingsLayout()
    self._onroad_layout = HioniqConnectPanel(pairing, setup_done, show_seconds, driving_overlay=DrivingOverlay(), show_date=show_date)
    self._debug_layout = DebugPlot()
    self._onroad_layout.set_visible(ui_state.is_onroad)
    self._debug_layout.set_visible(ui_state.is_onroad)
    self._show_plot_mode = 0
    self._in_plot_mode = False

    # Initialize widget rects
    for widget in (self._connect_layout, self._home_layout, self._settings_layout, self._alerts_layout, self._onroad_layout, self._debug_layout):
      # TODO: set parent rect and use it if never passed rect from render (like in Scroller)
      widget.set_rect(rl.Rectangle(0, 0, gui_app.width, gui_app.height))

    self._scroller.add_widgets([
      self._connect_layout,
      self._alerts_layout,
      self._home_layout,
      self._onroad_layout,
      self._debug_layout,
    ])
    self._scroller.set_reset_scroll_at_show(False)

    # Set callbacks
    self._setup_callbacks()

    gui_app.add_nav_stack_tick(self._handle_transitions)
    gui_app.add_nav_stack_tick(FirstRunTick(self))
    gui_app.add_nav_stack_tick(PromptTick(self))  # ionpilot: 「지금 업데이트할까요?」 when parked with a ready build
    gui_app.push_widget(self)

    # Start onboarding if terms or training not completed, make sure to push after self
    self._onboarding_window = OnboardingWindow(lambda: gui_app.pop_widgets_to(self))
    if not self._onboarding_window.completed:
      gui_app.push_widget(self._onboarding_window)

  def _setup_callbacks(self):
    self._home_layout.set_callbacks(
      on_settings=lambda: gui_app.push_widget(self._settings_layout),
      on_carrot_web=lambda: gui_app.push_widget(CarrotWebDialog()),
    )
    self._onroad_layout.set_click_callback(lambda: self._scroll_to(self._home_layout))
    device.add_interactive_timeout_callback(self._on_interactive_timeout)

  def _scroll_to(self, layout: Widget):
    target_is_plot = layout is self._debug_layout
    if not layout.is_visible or (self._in_plot_mode and not target_is_plot):
      return
    self._in_plot_mode = target_is_plot
    # Settings can cover this strip through visibility changes, before its next layout.
    visible = [item for item in self._scroller.items if item.is_visible]
    target_x = sum(item.rect.width for item in visible[:visible.index(layout)])
    self._scroller.scroll_to(self._scroller.scroll_panel.get_offset() + target_x, smooth=True)

  def _render(self, _):
    if not self._setup:
      target_x = self._connect_layout.rect.width if self._connect_layout.is_visible else 0
      if self._alerts_layout.active_alerts() == 0:
        target_x += self._alerts_layout.rect.width
      self._scroller.scroll_to(self._scroller.scroll_panel.get_offset() + target_x)
      self._setup = True

    # Render
    super()._render(self._rect)
    # Keep the S3 link clear of the digit cards on the active QR/clock panel.
    panel = self._onroad_layout if ui_state.started else self._connect_layout
    panel_centered = abs(panel.rect.x - self._rect.x) < self._rect.width / 2
    if ui_state.started and rl.check_collision_recs(panel.rect, self._rect):
      # A moving QR can cross the fixed badge position before the panel settles.
      if abs(panel.rect.x - self._rect.x) < 0.5:
        badge_bottom = panel.device_badge_bottom()
        draw_b1_badge(self._rect, top=max(54, int(badge_bottom + 2)), right_margin=12)
    else:
      draw_b1_badge(self._rect, top=201 if panel_centered else 52, right_margin=SIDE_PANEL_WIDTH + 24)

  def _handle_transitions(self):
    # Don't pop if onboarding
    if gui_app.widget_in_stack(self._onboarding_window):
      return

    if ui_state.started != self._prev_onroad:
      self._prev_onroad = ui_state.started

      # Move the underlying strip while leaving any open settings or tools visible.
      if ui_state.started:
        self._onroad_time_delay = rl.get_time()
        # Removing the first panel shifts the remaining panels left by one width.
        offset = self._scroller.scroll_panel.get_offset()
        target = min(0, offset + self._connect_layout.rect.width)
        self._scroller.scroll_to(offset - target)
      else:
        self._onroad_time_delay = None
        self._show_plot_mode = 0
        self._in_plot_mode = False
        # The parked strip ends at home. Jump before the hidden panels disappear.
        home_x = self._connect_layout.rect.width + self._alerts_layout.rect.width
        self._scroller.scroll_to(self._scroller.scroll_panel.get_offset() + home_x)

    ignition_delay_elapsed = self._onroad_time_delay is not None and rl.get_time() - self._onroad_time_delay >= ONROAD_DELAY
    standstill = ui_state.sm["carState"].standstill
    started_moving = ui_state.started and self._prev_standstill and not standstill
    self._prev_standstill = standstill
    if ignition_delay_elapsed or started_moving:
      active_widget = gui_app.get_active_widget()
      if isinstance(active_widget, (DeviceActionConfirmationDialog, DriverCameraDialog)):
        gui_app.pop_widgets_to(self, lambda: self._scroll_to(self._onroad_layout))
      elif ignition_delay_elapsed or (active_widget is self and self._onroad_time_delay is None):
        self._scroll_to(self._onroad_layout)
    if ignition_delay_elapsed:
      self._onroad_time_delay = None

    if ui_state.started:
      show_plot_mode = ui_state.params.get_int("ShowPlotMode")
      cluster_hud_connected = ui_state.params.get_bool("ClusterHudConnected")
      effective_plot_mode = 0 if cluster_hud_connected else show_plot_mode
      if effective_plot_mode != self._show_plot_mode:
        if effective_plot_mode <= 0:
          self._show_plot_mode = effective_plot_mode
          self._in_plot_mode = False
          self._scroll_to(self._onroad_layout)
        elif self._debug_layout in self._scroller._visible_items:
          # The ignition tick runs before the newly visible panel has a position.
          self._show_plot_mode = effective_plot_mode
          self._scroll_to(self._debug_layout)

  def _on_interactive_timeout(self):
    # Don't pop if onboarding
    if gui_app.widget_in_stack(self._onboarding_window):
      return

    if ui_state.started:
      # Don't pop if at standstill
      if not ui_state.sm["carState"].standstill:
        gui_app.pop_widgets_to(self, lambda: self._scroll_to(self._onroad_layout))
    else:
      # Screen turns off on timeout offroad, so pop immediately without animation
      gui_app.pop_widgets_to(self, instant=True)
      self._scroll_to(self._home_layout)
