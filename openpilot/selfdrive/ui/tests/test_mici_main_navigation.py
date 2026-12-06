from types import SimpleNamespace

import pyray as rl
import pytest

from openpilot.selfdrive.ui.mici.layouts import main
from openpilot.selfdrive.ui.mici.layouts.settings import device as device_settings
from openpilot.system.ui.lib.scroll_panel2 import ScrollState
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import Scroller


class Panel(Widget):
  def _render(self, _):
    pass


@pytest.fixture
def layout(monkeypatch, mocker):
  app = mocker.Mock(width=536, height=240, target_fps=60, mouse_events=[])
  app.widget_in_stack.return_value = False
  monkeypatch.setattr(main, "gui_app", app)
  monkeypatch.setattr("openpilot.system.ui.widgets.scroller.gui_app", app)
  monkeypatch.setattr("openpilot.system.ui.lib.scroll_panel2.gui_app", app)
  monkeypatch.setattr(main, "device", mocker.Mock())

  state = SimpleNamespace(started=False, show_camera_with_cluster=False, params=mocker.Mock(), sm={"carState": SimpleNamespace(standstill=False)})
  state.is_onroad = lambda: state.started
  monkeypatch.setattr(main, "ui_state", state)
  monkeypatch.setattr(rl, "get_time", lambda: state.time)
  state.time = 0.0

  home = Panel()
  home.set_callbacks = mocker.Mock()
  monkeypatch.setattr(main, "DrivingOverlay", Panel)
  monkeypatch.setattr(main, "HioniqConnectPanel", lambda *args, **kwargs: Panel())
  monkeypatch.setattr(main, "MiciHomeLayout", lambda: home)
  alerts = Panel()
  alerts.active_alerts = mocker.Mock(return_value=0)
  monkeypatch.setattr(main, "MiciOffroadAlerts", lambda: alerts)
  monkeypatch.setattr(main, "SettingsLayout", Panel)
  monkeypatch.setattr(main, "DebugPlot", Panel)
  for name in ("FirstRunTick", "PromptTick", "OnboardingWindow", "CarrotWebDialog"):
    monkeypatch.setattr(main, name, mocker.Mock())
  main.OnboardingWindow.return_value.completed = True

  screen = main.MiciMainLayout()
  scroller = screen._scroller
  scroller.set_rect(rl.Rectangle(0, 0, app.width, app.height))
  scroller.scroll_panel.set_offset(-app.width)  # parked start page is home, the middle of alerts - home - clock
  return screen, scroller, state, app


def test_parked_swipe_panels_and_home_shortcuts(layout):
  screen, scroller, _, app = layout
  scroller._layout()
  assert scroller._visible_items == [screen._alerts_layout, screen._home_layout, screen._connect_layout]
  assert scroller.content_size == 3 * app.width
  assert screen._home_layout.rect.x == 0
  assert screen._alerts_layout.rect.x == -app.width
  assert screen._connect_layout.rect.x == app.width

  callbacks = screen._home_layout.set_callbacks.call_args.kwargs
  callbacks["on_settings"]()
  app.push_widget.assert_called_with(screen._settings_layout)
  callbacks["on_carrot_web"]()
  app.push_widget.assert_called_with(main.CarrotWebDialog.return_value)


def test_clock_panel_opens_on_start_and_returns_home_from_debug(layout):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  state.started = True
  screen._handle_transitions()
  scroller._layout()
  assert scroller._visible_items == [screen._alerts_layout, screen._home_layout, screen._onroad_layout, screen._debug_layout]
  state.time = main.ONROAD_DELAY
  screen._handle_transitions()
  app.pop_widgets_to.assert_not_called()
  assert scroller._scrolling_to[0] == -2 * app.width
  scroller.scroll_panel.set_offset(-2 * app.width)
  scroller._layout()
  screen._onroad_layout._click_callback()
  assert scroller._scrolling_to[0] == -app.width

  state.params.get_int.return_value = 1
  screen._handle_transitions()
  assert scroller._scrolling_to[0] == -3 * app.width
  scroller.scroll_panel.set_offset(-3 * app.width)
  scroller._layout()

  state.started = False
  screen._handle_transitions()
  assert not scroller.is_auto_scrolling
  assert scroller.scroll_panel.get_offset() == -app.width
  scroller._update_state()
  scroller._layout()
  assert scroller._visible_items == [screen._alerts_layout, screen._home_layout, screen._connect_layout]
  assert -2 * app.width <= scroller.scroll_panel.get_offset() <= 0
  assert abs(screen._home_layout.rect.x) < app.width / 2
  for _ in range(120):
    scroller._layout()
  assert abs(screen._home_layout.rect.x) < 1


def test_cluster_hud_leaves_clock_as_onroad_default_with_plot_setting(layout):
  screen, scroller, state, _ = layout
  state.params.get_int.return_value = 1
  state.params.get_bool.side_effect = lambda key: key == "ClusterHudConnected"
  state.started = True
  screen._handle_transitions()
  scroller._layout()
  state.time = main.ONROAD_DELAY
  screen._handle_transitions()
  assert scroller._scrolling_to[0] == -2 * scroller.rect.width


def test_ignition_off_cancels_pending_onroad_navigation(layout):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  state.started = True
  state.sm["carState"].standstill = True
  screen._handle_transitions()
  scroller._layout()

  state.started = False
  state.sm["carState"].standstill = False
  state.time = main.ONROAD_DELAY
  screen._handle_transitions()
  app.pop_widgets_to.assert_not_called()
  assert screen._onroad_time_delay is None


def test_persisted_plot_opens_after_first_onroad_layout(layout):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 1
  state.params.get_bool.return_value = False
  scroller._layout()

  state.started = True
  screen._handle_transitions()
  assert not scroller.is_auto_scrolling

  scroller._layout()
  screen._handle_transitions()
  assert scroller._scrolling_to[0] == -3 * app.width


@pytest.mark.parametrize("covered", ["settings", "road", "wide"])
def test_settings_stay_open_through_ignition_and_motion(layout, covered):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  if covered == "settings":
    active = screen._settings_layout
  else:
    from openpilot.selfdrive.ui.mici.onroad.road_camera_dialog import RoadCameraDialog
    active = object.__new__(RoadCameraDialog)
    active._wide = covered == "wide"
  app.get_active_widget.return_value = active
  app.push_widget(active)
  state.started = True
  screen._handle_transitions()
  scroller._layout()
  state.time = main.ONROAD_DELAY
  screen._handle_transitions()
  app.pop_widgets_to.assert_not_called()
  assert scroller._scrolling_to[0] == -2 * app.width

  scroller.scroll_to(0)
  state.sm["carState"].standstill = True
  screen._handle_transitions()
  state.sm["carState"].standstill = False
  screen._handle_transitions()
  app.pop_widgets_to.assert_not_called()
  assert not scroller.is_auto_scrolling

  state.started = False
  screen._handle_transitions()
  scroller._layout()
  assert screen._onroad_layout.rect.x == app.width
  assert not scroller.is_auto_scrolling
  assert scroller.scroll_panel.get_offset() == -app.width


@pytest.mark.parametrize("transition", ["ignition", "motion"])
def test_device_action_confirmation_closes_on_driving_transition(layout, transition):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  state.started = True
  state.sm["carState"].standstill = True
  screen._handle_transitions()
  scroller._layout()

  if transition == "motion":
    state.time = main.ONROAD_DELAY
    screen._handle_transitions()
    state.sm["carState"].standstill = False
  else:
    state.time = main.ONROAD_DELAY
  app.get_active_widget.return_value = object.__new__(main.DeviceActionConfirmationDialog)
  screen._handle_transitions()
  app.pop_widgets_to.assert_called_once()


def test_ignition_off_settles_on_home_during_fling(layout, monkeypatch):
  screen, scroller, state, app = layout
  monkeypatch.setattr(rl, "get_frame_time", lambda: 1 / app.target_fps)
  state.params.get_int.return_value = 1
  state.params.get_bool.return_value = False
  state.started = True
  screen._handle_transitions()
  scroller.scroll_panel.set_offset(-3 * app.width)
  scroller._layout()

  scroller.scroll_panel._state = ScrollState.AUTO_SCROLL
  scroller.scroll_panel._velocity = 9000.0
  state.started = False
  screen._handle_transitions()
  for _ in range(120):
    scroller._update_state()
    scroller._layout()
  assert abs(screen._home_layout.rect.x) < 1


@pytest.mark.parametrize("active_alerts", [0, 1])
def test_initial_parked_panel(layout, monkeypatch, active_alerts):
  screen, scroller, _, app = layout
  screen._alerts_layout.active_alerts.return_value = active_alerts
  scroller.scroll_panel.set_offset(0)
  monkeypatch.setattr(Scroller, "_render", lambda self, rect: self._scroller._layout())
  monkeypatch.setattr(main, "draw_b1_badge", lambda *args, **kwargs: None)

  screen._render(scroller.rect)

  expected = screen._alerts_layout if active_alerts else screen._home_layout
  assert expected.rect.x == 0
  assert scroller.scroll_panel.get_offset() == (0 if active_alerts else -app.width)


@pytest.mark.parametrize("parked_index, onroad_index", [(0, 0), (1, 1), (2, 2)])
def test_ignition_on_preserves_visible_parked_panel(layout, parked_index, onroad_index):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  scroller.scroll_panel.set_offset(-parked_index * app.width)
  scroller._layout()

  state.started = True
  screen._handle_transitions()
  scroller._layout()

  assert screen._connect_layout not in scroller._visible_items
  assert scroller._visible_items[onroad_index].rect.x == 0


@pytest.mark.parametrize("started", [False, True])
def test_qr_clock_panel_does_no_work_outside_viewport(layout, mocker, started):
  screen, scroller, state, app = layout
  state.started = started
  panel = screen._onroad_layout if started else screen._connect_layout
  scroller.scroll_panel.set_offset(-app.width)
  render = mocker.patch.object(panel, "render")
  scroller._layout()

  scroller._render_item(panel)
  render.assert_not_called()

  scroller.scroll_panel.set_offset(-app.width - 12)
  scroller._layout()
  scroller._render_item(panel)
  render.assert_called_once()


def test_training_review_closes_onroad(monkeypatch, mocker):
  app = mocker.Mock()
  device = mocker.Mock()
  state = mocker.Mock()
  monkeypatch.setattr(device_settings, "gui_app", app)
  monkeypatch.setattr(device_settings, "device", device)
  monkeypatch.setattr(device_settings, "ui_state", state)
  mocker.patch.object(device_settings.TrainingGuide, "show_event")
  mocker.patch.object(device_settings.TrainingGuide, "hide_event")
  guide = object.__new__(device_settings.ReviewTrainingGuide)
  guide._return_to_settings = mocker.Mock()
  guide.show_event()
  tick = app.add_nav_stack_tick.call_args.args[0]

  state.is_offroad.return_value = True
  tick()
  guide._return_to_settings.assert_not_called()
  state.is_offroad.return_value = False
  tick()
  guide._return_to_settings.assert_called_once_with()

  guide.hide_event()
  app.remove_nav_stack_tick.assert_called_once_with(tick)
  state.params.put_bool_nonblocking.assert_called_once_with("IsDriverViewEnabled", False)


@pytest.mark.parametrize("cycle", [1, 2])
def test_covered_settings_queues_driving_panel_before_next_layout(layout, cycle):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  scroller._layout()
  for _ in range(cycle):
    state.started = True
    app.get_active_widget.return_value = screen._settings_layout
    screen._handle_transitions()
    state.time += main.ONROAD_DELAY
    screen._handle_transitions()
    assert scroller._scrolling_to[0] == -2 * app.width
    app.pop_widgets_to.assert_not_called()
    state.started = False
    screen._handle_transitions()


def test_leaving_standstill_returns_visible_home_to_driving_panel(layout):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  state.started = True
  state.sm["carState"].standstill = True
  screen._handle_transitions()
  scroller._layout()
  state.time = main.ONROAD_DELAY
  screen._handle_transitions()
  scroller.scroll_to(scroller.scroll_panel.get_offset() + app.width)
  scroller._layout()
  assert not scroller.is_auto_scrolling
  app.get_active_widget.return_value = screen
  state.sm["carState"].standstill = False
  screen._handle_transitions()
  assert scroller._scrolling_to[0] == -2 * app.width
  app.pop_widgets_to.assert_not_called()


@pytest.mark.parametrize("transition", ["ignition", "motion"])
def test_driver_camera_closes_and_releases_preview_on_driving_transition(layout, monkeypatch, mocker, transition):
  from openpilot.selfdrive.ui.mici.onroad import driver_camera_dialog as driver

  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  state.started = True
  state.sm["carState"].standstill = True
  screen._handle_transitions()
  scroller._layout()
  if transition == "motion":
    state.time = main.ONROAD_DELAY
    screen._handle_transitions()
    state.sm["carState"].standstill = False
  state.time = main.ONROAD_DELAY
  dialog = object.__new__(driver.DriverCameraDialog)
  Widget.__init__(dialog)
  dialog._camera_view = None
  monkeypatch.setattr(driver, "ui_state", state)
  monkeypatch.setattr(driver, "device", mocker.Mock())
  app.get_active_widget.return_value = dialog
  app.pop_widgets_to.side_effect = lambda _, callback: (dialog.hide_event(), callback())
  screen._handle_transitions()
  app.pop_widgets_to.assert_called_once()
  state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", False)
  driver.device.set_override_interactive_timeout.assert_called_once_with(None)


def test_motion_waits_for_ignition_delay_before_scrolling_main(layout):
  screen, scroller, state, app = layout
  state.params.get_int.return_value = 0
  state.params.get_bool.return_value = False
  state.started = True
  state.sm["carState"].standstill = True
  app.get_active_widget.return_value = screen
  screen._handle_transitions()
  scroller._layout()
  state.time = main.ONROAD_DELAY / 2
  state.sm["carState"].standstill = False
  screen._handle_transitions()
  assert not scroller.is_auto_scrolling
  app.pop_widgets_to.assert_not_called()
  state.time = main.ONROAD_DELAY
  screen._handle_transitions()
  assert scroller._scrolling_to[0] == -2 * app.width


def test_strip_order_is_alerts_home_clock_then_driving_and_plot(layout):
  screen, scroller, state, _ = layout
  assert scroller.items == [screen._alerts_layout, screen._home_layout, screen._connect_layout, screen._onroad_layout, screen._debug_layout]
  scroller._layout()
  assert scroller._visible_items == [screen._alerts_layout, screen._home_layout, screen._connect_layout]
  state.started = True
  scroller._layout()
  assert scroller._visible_items == [screen._alerts_layout, screen._home_layout, screen._onroad_layout, screen._debug_layout]


@pytest.mark.parametrize("target, index", [("_alerts_layout", 0), ("_home_layout", 1), ("_connect_layout", 2)])
def test_parked_scroll_targets_follow_strip_order(layout, target, index):
  screen, scroller, _, app = layout
  scroller.scroll_panel.set_offset(-app.width if index == 0 else 0)  # start away from the target
  scroller._layout()
  screen._scroll_to(getattr(screen, target))
  assert scroller._scrolling_to[0] == -index * app.width


@pytest.mark.parametrize("target, index", [("_alerts_layout", 0), ("_home_layout", 1), ("_onroad_layout", 2), ("_debug_layout", 3)])
def test_driving_scroll_targets_follow_strip_order(layout, target, index):
  screen, scroller, state, app = layout
  state.started = True
  scroller.scroll_panel.set_offset(-app.width if index == 0 else 0)  # start away from the target
  scroller._layout()
  screen._scroll_to(getattr(screen, target))
  assert scroller._scrolling_to[0] == -index * app.width
