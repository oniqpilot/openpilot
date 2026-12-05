"""Render real spinner frames at deterministic times in a hidden window."""
import json
import os
import statistics
import time
from pathlib import Path

os.environ.setdefault("SCALE", "1")
import pyray as rl

from openpilot.system.ui import spinner as sp
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.spinner_animation import BODY, EYES, HEIGHT, WIDTH, ZOOM_FRAMES, Stage
from openpilot.system.ui.spinner_status import BOOT_MOTTOS, MOTTOS, MOTTOS_EN

CACHE_LOCK = "SCons cache lock failed; cache preserved. Reboot to let the launcher repair /data/scons_cache, or check for another running build."


def main() -> dict:
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("Spinner", font_weights=(FontWeight.NORMAL, FontWeight.PRETENDARD))
  sp._read_language = lambda: sp.lang.KO
  sp.label_with_port = lambda port: f"192.0.2.1:{port}"
  target = rl.load_render_texture(WIDTH, HEIGHT)
  output = os.environ.get("SPINNER_FRAME_DIR")
  rect = rl.Rectangle(0, 0, WIDTH, HEIGHT)
  samples = []
  texts = []
  typography = []
  real_text = getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex)

  def spy_text(font, text, position, size, spacing, tint):
    texts.append(text)
    width = rl.measure_text_ex(font, text, size, spacing).x  # noqa: TID251
    typography.append({"x": position.x, "y": position.y, "width": width, "size": size,
                       "rgb": [tint.r, tint.g, tint.b]})
    return real_text(font, text, position, size, spacing, tint)

  rl._orig_draw_text_ex = spy_text
  spinner = sp.Spinner()

  def draw(ms, name=None):
    texts.clear()
    typography.clear()
    spinner.time = ms / 1000
    start = time.perf_counter_ns()
    rl.begin_texture_mode(target)
    spinner.render(rect)
    rl.end_texture_mode()
    samples.append((time.perf_counter_ns() - start) / 1e6)
    if name is None:
      return None
    image = rl.load_image_from_texture(target.texture)
    rl.image_flip_vertical(image)
    if output:
      assert rl.export_image(image, str(Path(output) / f"{name}.png"))

    def pixel(x, y):
      color = rl.get_image_color(image, x, y)
      return (color.r, color.g, color.b)

    result = {"texts": texts.copy(), "bar": [pixel(x, 239) for x in (0, 497, 498, 535)],
              "eyes": [pixel(x + 6, y + 6) for x, y in EYES], "corner": pixel(0, 0),
              "center": pixel(WIDTH // 2, HEIGHT // 2), "body": pixel(BODY[0][0] + 6, BODY[0][1] + 6)}
    if name == "zoom-1":
      mark_colors = set(ZOOM_FRAMES[1][3:])
      result["mark_bottom"] = next(y + 1 for y in range(HEIGHT - 1, -1, -1)
                                   if any(pixel(x, y) in mark_colors for x in range(WIDTH)))
      result["caption_top"] = typography[0]["y"]
    rl.unload_image(image)
    return result

  glyphs = {char for phrase in MOTTOS + MOTTOS_EN + BOOT_MOTTOS for char in phrase}
  missing = sorted(char for char in glyphs if rl.get_glyph_info(spinner._font, ord(char)).value != ord(char))
  spinner.set_text("93")
  out = {"missing": missing}
  for ms in range(0, 1040, 40):
    draw(ms)
  out["fill"] = draw(1040, "fill")
  out["fill-type"] = typography.copy()
  for ms in range(1080, 2040, 40):
    draw(ms)
  out["scan"] = draw(2040, "scan")
  for ms in range(2080, 3600, 40):
    draw(ms)
  out["lit"] = draw(3600, "lit")
  spinner.set_text("100")
  assert spinner.animation.finish_ms is None
  spinner.set_text(sp.FINISH)
  seen = set()
  for ms in range(3640, 5200, 40):
    draw(ms)
    stage, level = spinner.animation.stage, spinner.animation.level
    if stage is Stage.BLACK:
      out["black"] = draw(ms, "black")
      break
    if stage is Stage.FINALE and level not in seen:
      seen.add(level)
      out[f"zoom-{level}"] = draw(ms, f"zoom-{level}")

  spinner = sp.Spinner()
  spinner.set_text(CACHE_LOCK)
  out["error"] = draw(0, "error")
  spinner = sp.Spinner(boot=True)
  out["boot-start"] = draw(0, "boot-scan")
  spinner.set_text("spinner:camera")
  spinner.set_text("spinner:sensors")
  out["boot-camera"] = draw(400, "boot-camera")
  spinner.set_text(sp.FINISH)
  for ms in range(440, 1450, 40):
    draw(ms)
  out["boot-lit"] = draw(1440, "boot-lit")
  out["boot-fade"] = draw(1520, "boot-fade")
  for ms in (1600, 1680):
    draw(ms)
  out["boot-black"] = draw(1760, "boot-black")
  for language in (sp.lang.KO, sp.lang.EN):
    sp._read_language = lambda language=language: language
    spinner = sp.Spinner()
    spinner.set_text("93")
    draw(0)
    out[f"{language}-motto"] = texts.copy()
    for second in (12, 13):
      spinner.set_text(f"Compiling · 03:{second} · keep ignition on")
      draw(second * 1000)
      out[f"{language}-compile-{second}"] = texts.copy()
    spinner.set_text(sp.FINISH)
    draw(14000)
    out[f"{language}-ready"] = texts.copy()
    spinner = sp.Spinner(boot=True)
    spinner.set_text("spinner:camera")
    draw(400)
    out[f"{language}-boot-camera"] = texts.copy()
  for language, mottos in ((sp.lang.KO, MOTTOS), (sp.lang.EN, MOTTOS_EN)):
    sp._read_language = lambda language=language: language
    spinner = sp.Spinner()
    rank = max(range(len(mottos)), key=lambda i: rl.measure_text_ex(spinner._font, mottos[i], 24, 0.0).x)  # noqa: TID251
    spinner.status.motto_rank = rank
    for ms in range(0, 2040, 40):
      draw(ms)
    out[f"{language}-widest"] = draw(2040, f"widest-{language}")
    out[f"{language}-widest-type"] = typography.copy()
  spinner = sp.Spinner()
  spinner.set_text(f"Compiling · {'1' * 48}:59 · keep ignition on")
  draw(0, "wide-caption")
  out["wide-type"] = typography[0]
  out["perf"] = {"samples": len(samples), "median_ms": statistics.median(samples), "max_ms": max(samples)}
  return out


if __name__ == "__main__":
  print("RESULT " + json.dumps(main()))
