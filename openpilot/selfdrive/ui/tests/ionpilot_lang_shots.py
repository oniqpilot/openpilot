"""Screenshots of the device screens in one language, for the language picker's review.

  python ionpilot_lang_shots.py main_ko|main_en <out dir>

The language is read when the UI starts, so each language is its own process (hidden window, throwaway params prefix).
Spinner shots are taken by `spinner` mode because the spinner loads only two font weights.
Use `update-versions` for the update version comparisons and the device settings capture.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pyray as rl

os.environ.setdefault("SCALE", "1")

from openpilot.common.prefix import OpenpilotPrefix


def main(language: str, out_dir: Path, mode: str) -> None:
  from openpilot.common.params import Params  # after the prefix is made, as the tests do
  params = Params()
  params.put("LanguageSetting", language)
  out_dir.mkdir(parents=True, exist_ok=True)
  tag = "ko" if language == "main_ko" else "en"
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  from openpilot.system.ui.lib.application import FontWeight, gui_app
  if mode == "spinner":
    gui_app.init_window("lang shots", font_weights=(FontWeight.NORMAL, FontWeight.PRETENDARD))
  else:
    gui_app.init_window("lang shots")
  frames = gui_app.render()

  def run(seconds: float = 0.4) -> None:
    end = time.monotonic() + seconds
    for _ in range(4):
      next(frames)
    while time.monotonic() < end:
      next(frames)

  def shot(name: str) -> None:
    rl.rl_draw_render_batch_active()  # raylib batches draws until end_drawing; we read in the middle of the frame
    image = rl.load_image_from_screen()
    rl.export_image(image, str(out_dir / f"{name}-{tag}.png"))
    rl.unload_image(image)

  if mode == "spinner":
    from openpilot.system.ui.spinner import Spinner
    spinner = Spinner()
    spinner.time = 0.5
    spinner.set_rect(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    gui_app.push_widget(spinner)  # drawn inside the frame, which a render() after next(frames) would miss
    for name, messages in (("spinner-progress", ["USB eGPU big model", "Downloading precompiled model 40%"]),
                           ("spinner-compiling", ["USB eGPU big model", "Compiling · 03:12 · keep ignition on"]),
                           ("spinner-default", [])):
      spinner.status = type(spinner.status)(language=language)
      for message in messages:
        spinner.set_text(message)
      run(0.3)
      shot(name)
    return

  staging = Path(tempfile.mkdtemp())
  os.environ["UPDATER_STAGING_ROOT"] = str(staging)
  os.sync = lambda: None
  from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
  from openpilot.selfdrive.ionview.release_info import Release
  from openpilot.selfdrive.ui.mici.layouts.settings import ionpilot_update as update_screen
  from openpilot.selfdrive.ui.mici.layouts.settings.device import DeviceLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.ionpilot_language import IonpilotLanguageBigButton
  from openpilot.selfdrive.ui.mici.layouts.settings.ionview import IonviewConnectLayout

  for key, value in (("Version", "0.11.1"), ("GitBranch", "ionpilot"), ("GitCommit", "14e868f0"),
                     ("GitCommitDate", "'1764288000 2026-11-28'")):
    params.put(key, value)
  if mode != "update-versions":
    home = MiciHomeLayout()
    home.set_rect(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    gui_app.push_widget(home)
    home.show_event()
    run()
    shot("home")
    gui_app.pop_widget()

  params.put("GitBranch", "release")
  params.put("IonpilotUpdaterPass", {"done": 1, "pick": "release", "ok": True, "remote": "c" * 40})
  panel = DeviceLayoutMici()
  gui_app.push_widget(panel)
  run()
  update_entry = next(w for w in panel._scroller.items if isinstance(w, update_screen.IonpilotUpdateBigButton))
  panel._scroller.scroll_to(update_entry.rect.x - 20)
  run(0.8)
  shot("device-info")

  original_release = update_screen.local_release
  original_update_allowed = update_screen.update_allowed
  if mode == "update-versions":
    update_screen.update_allowed = lambda: True  # the captured actions page models a parked device
  cases = (("update-normal", "2026.12.1", "2026.12.2"),
           ("update-equal", "2026.12.1", "2026.12.1"),
           ("update-dev", "0.0.0-dev", "0.0.0-dev")) if mode == "update-versions" else (("update-card", None, "2026.12.2"),)
  for name, installed, target in cases:
    if installed is not None:
      update_screen.local_release = lambda installed=installed: Release(installed, "release", "0.11.1", ())
    params.put("IonpilotNewRelease", {"branch": "release", "commit": "c" * 40, "version": target,
                                      "notes": ["후방 차량을 더 빨리 보여줘요", "핫스팟에서는 자동으로 받지 않아요"],
                                      "notes_en": ["Rear vehicles appear sooner", "No automatic downloads on a hotspot"]})
    card = update_screen.IonpilotUpdateLayout()
    gui_app.push_widget(card)
    run()
    shot(name)
    if name == "update-normal":
      card._scroller.scroll_to(card._card.rect.width + 4)
      run(0.8)
      shot("update-actions")
    gui_app.pop_widget()
    run()
  update_screen.local_release = original_release
  update_screen.update_allowed = original_update_allowed
  if mode == "update-versions":
    return

  entry = next(w for w in panel._scroller.items if isinstance(w, IonpilotLanguageBigButton))
  panel._scroller.scroll_to(entry.rect.x - 20) if hasattr(panel._scroller, "scroll_to") else None
  run(1.2)
  shot("device-panel-language")
  entry._click_callback()
  run(0.8)
  shot("language-picker")
  picker = gui_app._nav_stack[-1]
  second = picker._scroller.items[1]
  picker._scroller.scroll_to(second.rect.x - 20)
  run(1.2)
  shot("language-picker-english")
  gui_app.pop_widget()
  gui_app.pop_widget()

  params.put_bool("IonviewBridgeEnabled", True)
  params.put("IonviewBridgeToken", "Qm3x-T9pL_aZ2kVw")
  layout = IonviewConnectLayout()
  layout._state._lookup = lambda iface: "10.0.0.5"
  gui_app.push_widget(layout)
  run(0.6)
  shot("pairing")
  print("RESULT " + json.dumps({"language": language}))


if __name__ == "__main__":
  with OpenpilotPrefix():
    main(sys.argv[1], Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else "ui")
