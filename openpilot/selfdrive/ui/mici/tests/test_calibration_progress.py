from types import SimpleNamespace

import pyray as rl
import pytest

from openpilot.cereal import messaging
from openpilot.selfdrive.ui.mici.onroad import calibration_progress as progress, driving_overlay
from openpilot.selfdrive.ui.mici.onroad.alert_renderer import Alert


@pytest.mark.parametrize("status,percent,live,valid,frame,onroad,engaged,alert_type,expected", [
  ("uncalibrated", 0, True, True, 5, True, False, "", 0),
  ("uncalibrated", 42, True, True, 6, True, False, "calibrationIncomplete/permanent", 42),
  ("recalibrating", 100, True, True, 6, True, False, "calibrationRecalibrating/permanent", 100),
  ("uncalibrated", 101, True, True, 6, True, False, "", None),
  ("calibrated", 100, True, True, 6, True, False, "", None),
  ("invalid", 100, True, True, 6, True, False, "", None),
  ("uncalibrated", 42, False, True, 6, True, False, "", None),
  ("uncalibrated", 42, True, False, 6, True, False, "", None),
  ("uncalibrated", 42, True, True, 4, True, False, "", None),
  ("uncalibrated", 42, True, True, 6, False, False, "", None),
  ("uncalibrated", 42, True, True, 6, True, True, "", None),
  ("uncalibrated", 42, True, True, 6, True, False, "calibrationIncomplete/softDisable", None),
  ("uncalibrated", 42, True, True, 6, True, False, "canError/permanent", None),
])
def test_driving_overlay_uses_live_calibration(mocker, status, percent, live, valid, frame, onroad, engaged, alert_type, expected):
  msg = messaging.new_message("liveCalibration", valid=valid)
  msg.liveCalibration.calStatus = status
  msg.liveCalibration.calPerc = percent
  sm = mocker.MagicMock()
  sm.__getitem__.return_value = msg.liveCalibration
  sm.alive = {"liveCalibration": live}
  sm.valid = {"liveCalibration": msg.valid}
  sm.recv_frame = {"liveCalibration": frame}
  mocker.patch.object(driving_overlay, "ui_state", SimpleNamespace(sm=sm, started_frame=5, started=onroad, engaged=engaged))

  for name in ("HudRenderer", "AlertRenderer", "TrafficLight", "DriverPreview"):
    mocker.patch.object(driving_overlay, name)
  overlay = driving_overlay.DrivingOverlay()
  overlay.set_pairing_hint(None)
  overlay._alerts.will_render.return_value = (Alert(alert_type=alert_type) if alert_type else None, False)
  draw = mocker.patch.object(driving_overlay, "draw_calibration_progress")
  rect = rl.Rectangle(0, 0, 536, 240)

  overlay._render(rect)

  if expected is None:
    draw.assert_not_called()
    overlay._hud.render.assert_called_once()
    overlay._alerts.render.assert_called_once()
  else:
    draw.assert_called_once_with(rect, expected)
    overlay._hud.render.assert_not_called()


@pytest.mark.parametrize("percent,fill_height,lit_pixels", [(0, 0, 0), (42, 101, 22), (100, 240, 54)])
def test_both_progress_indicators_use_the_same_percentage(mocker, percent, fill_height, lit_pixels):
  rectangles = mocker.patch.object(rl, "draw_rectangle_rec")
  gradient = mocker.patch.object(rl, "draw_rectangle_gradient_v")
  label = mocker.patch.object(progress, "gui_label")

  progress.draw_calibration_progress(rl.Rectangle(0, 0, 536, 240), percent)

  if 0 < percent < 100:
    assert gradient.call_args.args[:4] == (0, 240 - fill_height, 536, 12)
  else:
    gradient.assert_not_called()
  fill = [rect.height for rect, color in (call.args for call in rectangles.call_args_list) if color is progress.FILL]
  assert sum(fill) + (12 if gradient.called else 0) == fill_height
  assert sum(call.args[1] is progress.INK or call.args[1] is progress.BLUE_PIXEL
             for call in rectangles.call_args_list) == lit_pixels
  assert label.call_args_list[0].args[1] == f"{percent}%"
