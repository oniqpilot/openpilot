"""Renders the real build spinner in a hidden window and prints what it drew as one JSON line (test_spinner_render.py)."""
import json
import os

os.environ.setdefault("SCALE", "1")
import pyray as rl

from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.spinner_status import SpinnerStatus

CACHE_LOCK = "SCons cache lock failed; cache preserved. Reboot to let the launcher repair /data/scons_cache, or check for another running build."


def main() -> dict:
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("Spinner", font_weights=(FontWeight.NORMAL, FontWeight.PRETENDARD))  # the spinner's real fonts
  from openpilot.system.ui import spinner as sp
  spinner = sp.Spinner()
  spinner.time = 0.3
  target = rl.load_render_texture(gui_app.width, gui_app.height)
  out = {}
  for name, lines in (("progress", ["40"]), ("complete", ["100"]), ("error", ["30", CACHE_LOCK])):
    spinner.status = SpinnerStatus()
    for line in lines:
      spinner.set_text(line)
    texts: list[str] = []
    bars: list[float] = []
    animated = []
    real_symbol = spinner._draw_symbol
    real_text, real_bar = getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex), rl.draw_rectangle_rounded

    def spy_text(font, text, position, size, spacing, tint, real_text=real_text, texts=texts):
      texts.append(text)
      return real_text(font, text, position, size, spacing, tint)

    def spy_bar(rect, roundness, segments, color, real_bar=real_bar, bars=bars):
      if rect.height == sp.BAR_HEIGHT:
        bars.append(rect.width)
      return real_bar(rect, roundness, segments, color)
    def spy_symbol(size, x, y, seconds, animate, animated=animated, real_symbol=real_symbol):
      animated.append(animate)
      return real_symbol(size, x, y, seconds, animate)

    spinner._draw_symbol = spy_symbol
    rl._orig_draw_text_ex, rl.draw_rectangle_rounded = spy_text, spy_bar
    rl.begin_texture_mode(target)
    spinner.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    rl.end_texture_mode()
    rl._orig_draw_text_ex, rl.draw_rectangle_rounded = real_text, real_bar
    spinner._draw_symbol = real_symbol
    out[name] = {"texts": texts, "bars": len(bars), "animated": animated}
  out["pixels"] = {}
  real_pixel = rl.draw_rectangle_rounded
  for name, seconds, animate in (("rest", 0.0, True), ("inner", .220, True), ("center", .420, True),
                                 ("outer", .620, True), ("static", .220, False)):
    pixels = []

    def spy_pixel(rect, roundness, segments, color, pixels=pixels):
      pixels.append([rect.x, rect.y, rect.width, rect.height, color.r, color.g, color.b])
      return real_pixel(rect, roundness, segments, color)

    rl.draw_rectangle_rounded = spy_pixel
    rl.begin_texture_mode(target)
    spinner._draw_symbol(sp.SYMBOL_SIZE, gui_app.width / 2, gui_app.height / 2, seconds, animate)
    rl.end_texture_mode()
    rl.draw_rectangle_rounded = real_pixel
    out["pixels"][name] = pixels
  return out


if __name__ == "__main__":
  print("RESULT " + json.dumps(main()))
