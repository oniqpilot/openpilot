"""Render a synthetic C4 road-camera preview. Pass an output directory and optionally --unrecognized."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pyray as rl
from PIL import Image, ImageChops
from pytest import MonkeyPatch

os.environ["SCALE"] = "1"
os.environ["BIG"] = "0"


def capture(dialog, rect, path):
  rl.begin_drawing()
  rl.clear_background(rl.BLACK)
  dialog._render(rect)
  rl.rl_draw_render_batch_active()
  image = rl.load_image_from_screen()
  rl.end_drawing()
  try:
    if not rl.export_image(image, str(path)):
      raise RuntimeError(f"Could not export {path.name}")
  finally:
    rl.unload_image(image)


def main(output: Path, unrecognized: bool = False):
  from openpilot.common.prefix import OpenpilotPrefix

  with OpenpilotPrefix():
    from openpilot.system.hardware import HARDWARE

    with MonkeyPatch.context() as patch:
      patch.setattr(HARDWARE, "get_device_type", lambda: "mici")
      from openpilot.selfdrive.ui.mici.onroad import road_camera_dialog as road
    from openpilot.cereal import car
    from openpilot.system.ui.lib.multilang import multilang

    class SampleCamera:
      frame = SimpleNamespace(width=1344, height=760)

      def _render(self, rect):
        r = road.video_rect(rect, self.frame.width, self.frame.height)
        rl.draw_rectangle_gradient_v(int(r.x), int(r.y), int(r.width), 118, rl.Color(38, 69, 107, 255),
                                     rl.Color(126, 155, 170, 255))
        rl.draw_rectangle_gradient_v(int(r.x), int(r.y + 118), int(r.width), 122, rl.Color(85, 92, 80, 255),
                                     rl.Color(30, 33, 38, 255))
        road.gui_label(rl.Rectangle(r.x + 12, 12, 145, 28), "합성 영상", font_size=16)

    output.mkdir(parents=True, exist_ok=True)
    multilang.change_language("main_ko", persist=False)
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    road.gui_app.init_window("Road camera guide")
    try:
      dialog = road.RoadCameraDialog()
      dialog._camera.close()
      dialog._camera = SampleCamera()
      rect = rl.Rectangle(0, 0, road.gui_app.width, road.gui_app.height)
      dialog.set_rect(rect)
      dialog._active = True
      if unrecognized:
        road.ui_state.params.put("CarParams", car.CarParams.new_message(brand="mock").to_bytes())
        road.ui_state.ignition = True
        assert dialog.can_open() and dialog.can_pair()
      cases = (("preview-unrecognized", None), ("wide-preview-unrecognized", None)) if unrecognized else (
        ("guide-on-target", None), ("guide-on-calibrated", (0, 0.09, 0)), ("guide-off", None))
      for name, rpy in cases:
        dialog._wide = name.startswith("wide-")
        dialog._saved_rpy = rpy
        if name == "guide-off":
          dialog._handle_mouse_release(rl.Vector2(268, 120))
        shot = output / f"{name}.png"
        capture(dialog, rect, shot)
        if unrecognized:
          with TemporaryDirectory() as tmp:
            without_label = Path(tmp) / "preview.png"
            draw_label = road.gui_label
            for msgid in (road.UNRECOGNIZED_NOTICE, road.CAR_SELECTION_HINT):
              notice = road.tr(msgid)
              def hide_notice(box, text, *args, hidden=notice, draw=draw_label, **kwargs):
                if text != hidden:
                  return draw(box, text, *args, **kwargs)

              with MonkeyPatch.context() as patch:
                patch.setattr(road, "gui_label", hide_notice)
                capture(dialog, rect, without_label)
              with Image.open(shot) as original, Image.open(without_label) as masked:
                changed = ImageChops.difference(original.convert("RGB"), masked.convert("RGB")).getbbox()
                if changed is None:
                  raise RuntimeError(f"{name} is missing notice: {notice}")
      first, last = (cases[0][0], cases[-1][0])
      with Image.open(output / f"{first}.png") as guide_on, Image.open(output / f"{last}.png") as guide_off:
        if ImageChops.difference(guide_on.convert("RGB"), guide_off.convert("RGB")).getbbox() is None:
          raise RuntimeError(f"{first} and {last} match")
    finally:
      rl.close_window()


if __name__ == "__main__":
  main(Path(sys.argv[1]).resolve(), "--unrecognized" in sys.argv[2:])
