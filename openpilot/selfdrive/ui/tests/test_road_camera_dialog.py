import math

import pyray as rl
import pytest

from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.selfdrive.ui.mici.onroad import road_camera_dialog as road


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


@pytest.mark.parametrize("ignition,fresh,valid,speed,gear,allowed", [
  (False, False, False, 0, "unknown", True),
  (True, True, True, 0, "park", True),
  (True, True, True, 0.01, "park", False),
  (True, True, True, 0, "drive", False),
  (False, True, True, 0, "reverse", False),
  (True, True, False, 0, "park", False),
  (True, False, True, 0, "park", False),
])
def test_preview_safety(ignition, fresh, valid, speed, gear, allowed):
  assert road.preview_allowed(ignition, fresh, valid, speed, gear) is allowed


@pytest.mark.parametrize("unsafe", [False, True])
def test_close_releases_camera_and_resets_param(monkeypatch, mocker, unsafe):
  monkeypatch.setattr(road.NavWidget, "show_event", mocker.Mock())
  monkeypatch.setattr(road.NavWidget, "hide_event", mocker.Mock())
  monkeypatch.setattr(road, "device", mocker.Mock())
  monkeypatch.setattr(road, "gui_app", mocker.Mock())
  monkeypatch.setattr(road, "ui_state", mocker.Mock())
  dialog = object.__new__(road.RoadCameraDialog)
  dialog._camera = mocker.Mock()
  dialog.show_event()
  road.ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", True)

  if unsafe:
    monkeypatch.setattr(dialog, "can_open", lambda: False)
    road.gui_app.get_active_widget.return_value = dialog
    dialog._update_state()
    road.gui_app.pop_widget.assert_called_once()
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
