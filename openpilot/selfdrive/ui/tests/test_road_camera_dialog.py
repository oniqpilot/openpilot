import math
import time
from dataclasses import replace
from types import SimpleNamespace

import pyray as rl
import pytest

from openpilot.cereal import car
from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.selfdrive.ui.mici.onroad import road_camera_dialog as road
from openpilot.system.ui.lib.multilang import Multilang


def test_guide_projects_pitch_and_centers_on_video(monkeypatch, mocker):
  camera = DEVICE_CAMERAS["mici", "os04c10"].fcam
  video = road.video_rect(rl.Rectangle(10, 20, 536, 240), *camera.size)
  assert video.x > 10
  assert video.x + video.width / 2 == pytest.approx(278)
  focal = camera.focal_length * video.height / camera.height
  assert road.horizon_y(140, focal, 0.1) == pytest.approx(140 - focal * math.tan(0.1))

  draw_line = mocker.Mock()
  monkeypatch.setattr(rl, "draw_line_ex", draw_line)
  monkeypatch.setattr(rl, "draw_rectangle_rec", mocker.Mock())
  monkeypatch.setattr(road, "gui_label", mocker.Mock())
  road.draw_guide(video, camera, (0, 0.1, 0))
  assert draw_line.call_args_list[0].args[0][0] == pytest.approx(278)
  assert draw_line.call_args.args[0][1] == pytest.approx(road.horizon_y(140, focal, 0.1))


@pytest.mark.parametrize("ignition,fresh,valid,speed,gear", [
  (False, False, False, 0, "unknown"),
  (True, True, True, 0, "park"),
  (True, True, True, 10, "park"),
  (True, True, True, 10, "drive"),
  (False, True, True, 0, "reverse"),
  (True, True, False, 0, "park"),
  (True, False, True, 0, "park"),
])
def test_preview_available_for_all_vehicle_states(monkeypatch, mocker, ignition, fresh, valid, speed, gear):
  sm = Telemetry(gear)
  sm["carState"].vEgo = speed
  sm.valid["carState"] = valid
  sm.alive["carState"] = fresh
  monkeypatch.setattr(road.ui_state, "sm", sm)
  monkeypatch.setattr(road.ui_state, "ignition", ignition)
  monkeypatch.setattr(road.RoadCameraDialog, "__init__", lambda self: None)
  push = mocker.patch.object(road.gui_app, "push_widget")
  road.RoadCameraDialog.open()
  push.assert_called_once()
  dialog = push.call_args.args[0]
  monkeypatch.setattr(road.ui_state, "params_memory", mocker.Mock())
  dialog._toggle_web_pairing()
  assert dialog._web_pairing is not None


@pytest.mark.parametrize("close_first", [False, True])
def test_close_releases_camera_and_resets_param(monkeypatch, mocker, close_first):
  monkeypatch.setattr(road.NavWidget, "show_event", mocker.Mock())
  monkeypatch.setattr(road.NavWidget, "hide_event", mocker.Mock())
  monkeypatch.setattr(road, "device", mocker.Mock())
  monkeypatch.setattr(road, "gui_app", mocker.Mock())
  monkeypatch.setattr(road, "ui_state", mocker.Mock())
  dialog = object.__new__(road.RoadCameraDialog)
  dialog._camera = mocker.Mock()
  dialog.show_event()
  road.ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", True)

  if close_first:
    dialog._stop_preview()
  dialog.hide_event()

  assert road.ui_state.params.put_bool.call_count == 2
  road.ui_state.params.put_bool.assert_called_with("IsDriverViewEnabled", False)
  road.device.set_override_interactive_timeout.assert_called_with(None)
  dialog._camera.close.assert_called_once()


def test_ui_restart_clears_preview_flag(monkeypatch, mocker):
  from openpilot.selfdrive.ui import ui

  class StopAfterReset(Exception):
    pass

  monkeypatch.setattr(ui.ui_state, "params", mocker.Mock())
  monkeypatch.setattr(ui, "set_core_affinity", mocker.Mock(side_effect=StopAfterReset))
  monkeypatch.setattr(ui.gc, "disable", mocker.Mock())
  with pytest.raises(StopAfterReset):
    ui.main()
  ui.ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", False)


class Telemetry(dict):
  def __init__(self, gear="park"):
    super().__init__(
      carState=SimpleNamespace(vEgo=0, gearShifter=gear),
      roadCameraState=SimpleNamespace(sensor="os04c10"),
      liveCalibration=SimpleNamespace(calStatus="calibrated", rpyCalib=(0, 0.09, 0)),
    )
    self.alive = {"carState": True, "liveCalibration": True}
    self.valid = self.alive.copy()
    self.logMonoTime = {"carState": time.monotonic_ns()}


@pytest.fixture
def preview_environment(monkeypatch, mocker):
  from openpilot.selfdrive.ui.mici.onroad import cameraview

  monkeypatch.setattr(cameraview, "TICI", False)
  monkeypatch.setattr(cameraview, "VisionIpcClient", mocker.Mock())
  monkeypatch.setattr(rl, "load_shader_from_memory", lambda *_: SimpleNamespace(id=0))
  monkeypatch.setattr(rl, "get_shader_location", lambda *_: -1)
  monkeypatch.setattr(road, "device", mocker.Mock())
  monkeypatch.setattr(road.ui_state, "params", mocker.Mock(get=lambda _: None))
  monkeypatch.setattr(road.ui_state, "sm", Telemetry())
  monkeypatch.setattr(road.ui_state, "params_memory", mocker.Mock())
  monkeypatch.setattr(road.ui_state, "ignition", True)
  monkeypatch.setattr(road.ui_state, "_offroad_transition_callbacks", [])


@pytest.fixture
def preview(preview_environment):
  dialog = road.RoadCameraDialog()
  dialog.set_rect(rl.Rectangle(0, 0, 536, 240))
  dialog.show_event()
  yield dialog
  dialog.hide_event()


@pytest.mark.parametrize("started", [False, True], ids=["offroad", "onroad"])
def test_road_view_starts_camera_and_respects_onroad_monitoring_disable(preview_environment, monkeypatch, mocker, tmp_path, started):
  from openpilot.common.params import Params
  from openpilot.system.manager.process_config import managed_processes

  params = Params(str(tmp_path))
  monkeypatch.setattr(road.ui_state, "params", params)
  monkeypatch.setattr(road.ui_state, "started", started)
  if started:
    road.ui_state.sm["carState"].gearShifter = "drive"
    road.ui_state.sm["carState"].vEgo = 20
  params.put_bool("DriverMonitoringEnabled", True)
  params.put_bool("DriverMonitoringSessionDisabled", True)
  push = mocker.patch.object(road.gui_app, "push_widget", side_effect=lambda dialog: dialog.show_event())
  road.RoadCameraDialog.open()
  dialog = push.call_args.args[0]
  camera_should_run = managed_processes["camerad"].should_run
  dm_should_run = managed_processes["dmonitoringmodeld"].should_run

  try:
    assert dialog._active
    assert params.get_bool("IsDriverViewEnabled") is (not started)
    assert camera_should_run(started, params, None)
    assert dm_should_run(started, params, None) is (not started)
    # The flag from an offroad preview can still be present as a drive starts.
    assert not dm_should_run(True, params, None)
    params.put_bool("DriverMonitoringSessionDisabled", False)
    assert dm_should_run(started, params, None)
  finally:
    dialog.hide_event()
  assert not params.get_bool("IsDriverViewEnabled")


def test_device_button_allows_drive(monkeypatch, mocker):
  sm = Telemetry("drive")
  monkeypatch.setattr(road.ui_state, "sm", sm)
  monkeypatch.setattr(road.ui_state, "ignition", True)
  monkeypatch.setattr(road.RoadCameraDialog, "__init__", lambda self: None)
  push = mocker.patch.object(road.gui_app, "push_widget")
  road.RoadCameraDialog.open()
  push.assert_called_once()
  sm["carState"].gearShifter = "park"
  road.RoadCameraDialog.open()
  assert push.call_count == 2


def test_mock_preview_and_pairing_allow_motion_and_missing_state(preview, monkeypatch):
  params = road.ui_state.params
  monkeypatch.setattr(road.ui_state, "params", {"CarParams": car.CarParams.new_message(brand="mock").to_bytes()})
  sm = road.ui_state.sm
  sm["carState"].gearShifter = "unknown"
  sm["carState"].vEgo = 0.5
  preview._toggle_web_pairing()
  assert preview._web_pairing is not None
  preview._stop_web_pairing()
  sm["carState"].vEgo = 0.51
  preview._toggle_web_pairing()
  assert preview._web_pairing is not None
  preview._stop_web_pairing()
  sm.logMonoTime["carState"] = time.monotonic_ns() - 300_000_000
  preview._toggle_web_pairing()
  assert preview._web_pairing is not None
  preview._stop_web_pairing()
  monkeypatch.setattr(road.ui_state, "params", {"CarParams": car.CarParams.new_message(brand="hyundai").to_bytes()})
  preview._toggle_web_pairing()
  assert preview._web_pairing is not None
  preview._stop_web_pairing()
  monkeypatch.setattr(road.ui_state, "params", params)


@pytest.mark.parametrize("moving", [False, True])
def test_motion_keeps_preview_open_until_explicit_close(preview, mocker, moving):
  from openpilot.system.ui.widgets import nav_widget

  device_screen = object()
  app = mocker.Mock()
  stack = [device_screen, preview]
  app.get_active_widget.side_effect = lambda: stack[-1]
  app.pop_widget.side_effect = lambda: stack.pop().hide_event()
  mocker.patch.object(road, "gui_app", app)
  mocker.patch.object(nav_widget, "gui_app", app)
  onroad_scroll = mocker.Mock()
  cs = road.ui_state.sm["carState"]
  if moving:
    preview.dismiss(onroad_scroll)
    cs.vEgo = 1
  else:
    cs.gearShifter = "drive"
  preview._update_state()
  assert preview._active
  app.pop_widget.assert_not_called()
  preview._handle_mouse_release(rl.Vector2(505, 20))
  assert onroad_scroll.call_count == int(moving)
  app.pop_widget.assert_called_once()
  assert stack == [device_screen]


def test_ignition_transition_keeps_camera_open_and_close_returns_to_device(preview, monkeypatch, mocker):
  from openpilot.selfdrive.ui.mici.layouts import main
  from openpilot.system.ui.widgets import nav_widget

  device_screen = object()
  stack = [device_screen, preview]
  app = mocker.Mock()
  app.widget_in_stack.return_value = False
  app.get_active_widget.side_effect = lambda: stack[-1]
  app.pop_widget.side_effect = lambda: stack.pop().hide_event()
  # Model the dismissal request while retaining the underlying screen to check the Close pop.
  app.pop_widgets_to.side_effect = lambda _, callback: preview.dismiss(callback)
  for module in (main, road, nav_widget):
    monkeypatch.setattr(module, "gui_app", app)

  clock = mocker.patch.object(rl, "get_time", return_value=10.0)
  layout = SimpleNamespace(_prev_onroad=False, _onroad_time_delay=None, _onboarding_window=object(),
                           _prev_standstill=True, _show_plot_mode=0, _onroad_layout=mocker.Mock(), _scroll_to=mocker.Mock())
  layout._scroller = mocker.Mock()
  layout._scroller.scroll_panel.get_offset.return_value = -1072
  layout._connect_layout = SimpleNamespace(rect=rl.Rectangle(0, 0, 536, 240))
  monkeypatch.setattr(road.ui_state, "started", True)
  road.ui_state.params.get_int.return_value = 0
  road.ui_state.params.get_bool.return_value = False
  road.ui_state.sm["carState"].standstill = True

  main.MiciMainLayout._handle_transitions(layout)
  app.pop_widgets_to.assert_not_called()
  clock.return_value += main.ONROAD_DELAY
  main.MiciMainLayout._handle_transitions(layout)
  app.pop_widgets_to.assert_not_called()
  layout._scroll_to.assert_called_once_with(layout._onroad_layout)
  assert preview._active and not preview.is_dismissing

  preview._handle_mouse_release(rl.Vector2(505, 20))

  layout._scroll_to.assert_called_once_with(layout._onroad_layout)
  app.pop_widget.assert_called_once()
  assert stack == [device_screen]


def test_preview_camera_never_registers_transition_callback(preview):
  preview.hide_event()
  assert road.ui_state._offroad_transition_callbacks == []


def test_live_calibration_moves_horizon_and_tap_hides_guide(preview, mocker):
  preview._saved_rpy = (0, -0.05, 0)
  preview._camera.frame = SimpleNamespace(width=1344, height=760)
  video_draw = mocker.patch.object(preview._camera, "_render")
  draw_line = mocker.patch.object(rl, "draw_line_ex")
  for name in ("begin_scissor_mode", "end_scissor_mode", "draw_rectangle_rec", "draw_rectangle_rounded"):
    mocker.patch.object(rl, name)
  mocker.patch.object(road, "gui_label")

  road.ui_state.sm.valid["liveCalibration"] = False
  preview._render(preview.rect)
  saved_y = draw_line.call_args.args[0][1]
  road.ui_state.sm.valid["liveCalibration"] = True
  preview._render(preview.rect)
  live_y = draw_line.call_args.args[0][1]
  focal = DEVICE_CAMERAS["mici", "os04c10"].fcam.focal_length * 240 / 760
  assert saved_y == pytest.approx(road.horizon_y(120, focal, -0.05))
  assert live_y == pytest.approx(road.horizon_y(120, focal, 0.09))

  draw_line.reset_mock()
  preview._handle_mouse_release(rl.Vector2(268, 120))
  preview._render(preview.rect)
  draw_line.assert_not_called()
  assert video_draw.call_count == 3


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("language, expected", [
  ("ko", {"차량 미선택 — 하이오닉 앱에서 차량을 선택하세요", "웹 앞 카메라 허용"}),
  ("en", {"No vehicle selected. Select your vehicle in the Hioniq app.", "Allow web camera"}),
])
def test_mock_preview_draws_both_notices(preview, monkeypatch, mocker, wide, language, expected):
  translations = Multilang()
  translations.change_language(language, persist=False)
  monkeypatch.setattr(road, "tr", translations.tr)
  preview._wide = wide
  preview._camera.frame = None
  mocker.patch.object(preview._camera, "_render")
  mocker.patch.object(rl, "draw_rectangle_rec")
  mocker.patch.object(rl, "draw_rectangle_rounded")
  draw_label = mocker.patch.object(road, "gui_label")
  with monkeypatch.context() as patch:
    patch.setattr(road.ui_state, "params", {"CarParams": car.CarParams.new_message(brand="mock").to_bytes()})
    preview._render(preview.rect)
  labels = {call.args[1] for call in draw_label.call_args_list}
  assert expected <= labels
  assert translations.tr("Wide" if wide else "Main camera") in labels


@pytest.mark.parametrize("language, template", [("ko", "PIN {} · 끄기"), ("en", "PIN {} - Turn off")])
def test_active_web_pairing_draws_the_current_pin(preview, monkeypatch, mocker, language, template):
  translations = Multilang()
  translations.change_language(language, persist=False)
  monkeypatch.setattr(road, "tr", translations.tr)
  preview._camera.frame = None
  mocker.patch.object(preview._camera, "_render")
  mocker.patch.object(rl, "draw_rectangle_rounded")
  draw_label = mocker.patch.object(road, "gui_label")
  pairing = road.RoadCameraPairing.issue(road.pairing_time_ns(), ignition=True)

  for pin in ("0042", "7319"):
    preview._web_pairing = replace(pairing, pin=pin)
    draw_label.reset_mock()
    preview._render(preview.rect)
    assert template.format(pin) in [call.args[1] for call in draw_label.call_args_list]


def test_web_pairing_device_opt_in_and_revoke(preview, monkeypatch, mocker):
  memory = road.ui_state.params_memory
  assert preview._web_pairing is None
  memory.remove.assert_called_once_with(road.PAIRING_PARAM)
  monkeypatch.setattr(road.NavWidget, "_update_state", mocker.Mock())

  preview._handle_mouse_release(rl.Vector2(30, 20))
  first = memory.put.call_args.args[1]
  assert first["pin"].isascii() and first["pin"].isdecimal() and len(first["pin"]) == 4

  preview._handle_mouse_release(rl.Vector2(30, 20))
  assert preview._web_pairing is None

  road.ui_state.sm.logMonoTime["carState"] = time.monotonic_ns()
  preview._handle_mouse_release(rl.Vector2(30, 20))
  assert memory.put.call_args.args[1]["generation"] != first["generation"]
  road.ui_state.sm["carState"].gearShifter = "drive"
  mocker.patch.object(preview, "_finish_dismissal")
  preview._update_state()
  assert preview._web_pairing is not None
  preview._stop_web_pairing()
  memory.remove.assert_called_with(road.PAIRING_PARAM)
  assert preview._web_pairing is None


def test_web_pairing_rotates_on_session_end_without_renewing_ttl(preview, monkeypatch, mocker):
  from openpilot.common.road_camera_pairing import FAILURES_PARAM

  monkeypatch.setattr(road.NavWidget, "_update_state", mocker.Mock())
  preview._handle_mouse_release(rl.Vector2(30, 20))
  first = preview._web_pairing
  memory = road.ui_state.params_memory
  record = {"generation": first.generation, "session": "viewing"}
  memory.get.side_effect = lambda key: record if key == FAILURES_PARAM else None
  preview._update_state()
  assert preview._web_pairing == first
  memory.put.assert_called_once()

  record["session"] = "finished"
  preview._update_state()
  rotated = preview._web_pairing
  assert rotated.pin != first.pin
  assert rotated.generation != first.generation
  assert rotated.expires_ns == first.expires_ns
  assert memory.put.call_args.args[1]["pin"] == rotated.pin

  preview._update_state()
  assert memory.put.call_count == 2


def test_wide_toggle_releases_camera_and_times_out(preview, mocker):
  clock = mocker.patch.object(road, "monotonic", return_value=100)
  mocker.patch.object(rl, "draw_rectangle_rounded")
  label = mocker.patch.object(road, "gui_label")
  main = preview._camera
  toggle = rl.Vector2(250, 20)
  preview._handle_mouse_release(toggle)
  wide = preview._camera
  assert main.client is None
  assert wide.stream_type == road.VisionStreamType.VISION_STREAM_WIDE_ROAD

  mocker.patch.object(wide, "_render")
  clock.return_value += road.FRAME_TIMEOUT + 0.1
  preview._render(preview.rect)
  assert wide.client is None
  assert road.tr(road.WIDE_UNAVAILABLE) in [call.args[1] for call in label.call_args_list]

  preview._handle_mouse_release(toggle)
  assert preview._camera.stream_type == road.VisionStreamType.VISION_STREAM_ROAD
  assert preview._camera.client is not None


def test_wide_frame_draws_reference_guide(preview, mocker):
  preview._handle_mouse_release(rl.Vector2(250, 20))
  wide = preview._camera
  frame = SimpleNamespace(width=1344, height=760)
  wide.client.recv.return_value = frame
  render_textures = mocker.patch.object(wide, "_render_textures")
  for name in ("begin_scissor_mode", "end_scissor_mode", "draw_rectangle_rec", "draw_rectangle_rounded"):
    mocker.patch.object(rl, name)
  lines = mocker.patch.object(rl, "draw_line_ex")
  label = mocker.patch.object(road, "gui_label")
  road_guide = mocker.patch.object(road, "draw_guide")

  preview._render(preview.rect)

  assert wide.frame is frame
  render_textures.assert_called_once()
  assert road.tr(road.WIDE_NOTICE) in [call.args[1] for call in label.call_args_list]
  road_guide.assert_not_called()
  assert lines.call_count == 2
  assert lines.call_args.args[:2] == ((268, 7), (268, 233))
