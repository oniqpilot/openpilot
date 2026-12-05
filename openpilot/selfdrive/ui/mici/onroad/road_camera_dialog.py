import capnp
import pyray as rl
from msgq.visionipc import VisionStreamType

from openpilot.cereal import log
from openpilot.common.road_camera_preview import calibrated_rpy, camera_guide_geometry
from openpilot.common.road_camera_preview import horizon_y as horizon_y
from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.common.vehicle_parked import preview_allowed as preview_allowed
from openpilot.selfdrive.locationd.calibrationd import PITCH_LIMITS
from openpilot.selfdrive.ui.mici.onroad.cameraview import CameraView
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.nav_widget import NavWidget


def video_rect(rect, width, height):
  scale = min(rect.width / width, rect.height / height)
  return rl.Rectangle(rect.x + (rect.width - width * scale) / 2, rect.y + (rect.height - height * scale) / 2,
                      width * scale, height * scale)


def draw_guide(rect, camera, rpy, pitch_limits=PITCH_LIMITS):
  center_x = rect.x + rect.width / 2
  guide = camera_guide_geometry(camera, rpy, pitch_limits, rect.width / rect.height)
  top = rect.y + rect.height * guide["top"]
  bottom = rect.y + rect.height * guide["bottom"]
  target = rect.y + rect.height * guide["target"]
  yellow = rl.Color(255, 224, 112, 255)
  cyan = rl.Color(110, 235, 255, 255)

  def line(start, end, color):
    rl.draw_line_ex(start, end, 4, rl.Color(0, 0, 0, 200))
    rl.draw_line_ex(start, end, 2, color)

  rl.draw_rectangle_rec(rl.Rectangle(rect.x, top, rect.width, bottom - top), rl.Color(255, 224, 112, 36))
  line((center_x, rect.y + 7), (center_x, rect.y + rect.height - 7), rl.WHITE)
  line((rect.x, target), (rect.x + rect.width, target), yellow)
  for x in (rect.x + 5, rect.x + rect.width - 24):
    rl.draw_line_ex((x, target), (x + 19, target), 6, yellow)

  if guide["horizon"] is not None:
    left, right = guide["horizon"]
    line((rect.x, rect.y + rect.height * left), (rect.x + rect.width, rect.y + rect.height * right), cyan)

  box = rl.Rectangle(rect.x, rect.y + rect.height - 44, rect.width, 44)
  rl.draw_rectangle_rec(box, rl.Color(0, 0, 0, 200))
  if rpy is not None:
    box.height /= 2
  gui_label(box, tr("Center: vehicle center   ·   Yellow: target horizon"), font_size=14, alignment=TextAlignment.CENTER)
  if rpy is not None:
    box.y += box.height
    gui_label(box, tr("Blue: calibrated horizon"), font_size=14, color=cyan, alignment=TextAlignment.CENTER)


class RoadCameraDialog(NavWidget):
  @staticmethod
  def can_open():
    sm = ui_state.sm
    cs = sm["carState"]
    return preview_allowed(ui_state.ignition or ui_state.started, sm.alive["carState"], sm.valid["carState"],
                           cs.vEgo, cs.gearShifter)

  @classmethod
  def open(cls):
    if cls.can_open():
      gui_app.push_widget(cls())

  def __init__(self):
    super().__init__()
    self._camera = CameraView("camerad", VisionStreamType.VISION_STREAM_ROAD, track_offroad_transition=False)
    self._guide_visible = True
    self._active = False
    self._saved_rpy = None
    if saved := ui_state.params.get("CalibrationParams"):
      try:
        with log.Event.from_bytes(saved) as event:
          self._saved_rpy = calibrated_rpy(event.liveCalibration)
      except capnp.KjException:
        pass

  def show_event(self):
    super().show_event()
    ui_state.params.put_bool("IsDriverViewEnabled", True)
    device.set_override_interactive_timeout(300)
    self._active = True

  def hide_event(self):
    super().hide_event()
    self._stop_preview()

  def _stop_preview(self):
    if self._active:
      self._active = False
      ui_state.params.put_bool("IsDriverViewEnabled", False)
      device.set_override_interactive_timeout(None)
      self._camera.close()

  def _update_state(self):
    if not self.can_open():
      self._stop_preview()
    if not self._active:
      if gui_app.get_active_widget() is self:
        self._finish_dismissal()
      return
    super()._update_state()

  def _handle_mouse_release(self, mouse_pos):
    if not self._active:
      return
    if mouse_pos.x >= self._rect.x + self._rect.width - 72 and mouse_pos.y <= self._rect.y + 44:
      if gui_app.get_active_widget() is self:
        self._finish_dismissal()
    else:
      self._guide_visible = not self._guide_visible

  def _render(self, rect):
    if not self._active:
      return

    self._camera._render(rect)
    if frame := self._camera.frame:
      sm = ui_state.sm
      sensor = str(sm["roadCameraState"].sensor)
      camera = DEVICE_CAMERAS.get(("mici", sensor), DEVICE_CAMERAS["mici", "os04c10"]).fcam
      if self._guide_visible:
        rpy = self._saved_rpy
        if sm.alive["liveCalibration"] and sm.valid["liveCalibration"]:
          rpy = calibrated_rpy(sm["liveCalibration"])
        video = video_rect(rect, frame.width, frame.height)
        rl.begin_scissor_mode(int(video.x), int(video.y), int(video.width), int(video.height))
        draw_guide(video, camera, rpy)
        rl.end_scissor_mode()
    else:
      gui_label(rect, tr("camera starting"), font_size=28, font_weight=FontWeight.BOLD, alignment=TextAlignment.CENTER)

    close = rl.Rectangle(rect.x + rect.width - 72, rect.y + 2, 68, 40)
    rl.draw_rectangle_rounded(close, 0.45, 8, rl.Color(0, 0, 0, 200))
    gui_label(close, tr("Close"), font_size=16, alignment=TextAlignment.CENTER)
