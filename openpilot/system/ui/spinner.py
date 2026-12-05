#!/usr/bin/env python3
import argparse
import math
import os
import sys
import time
from pathlib import Path

import pyray as rl

from openpilot.common.spinner import FINISH
from openpilot.common.network_info import start_ip_monitor, label_with_port
from openpilot.system.hardware import PC
from openpilot.system.hardware.hw import Paths
from openpilot.system.ui.lib import ionpilot_brand as brand, ionpilot_lang as lang
from openpilot.system.ui.lib.application import FONT_DIR, FontWeight, gui_app
from openpilot.system.ui.spinner_animation import (BACKGROUND, BODY, BODY_COLOR, EYES, HEIGHT, WIDTH,
                                                  ZOOM_FRAMES, Stage, WelcomeLight)
from openpilot.system.ui.spinner_status import BOOT_CHECKPOINTS, BOOT_MOTTOS, GLYPHS, SpinnerStatus, wrap_words
from openpilot.system.ui.widgets import Widget

BG = rl.Color(*brand.BG, 255)
INK = rl.Color(*brand.INK, 255)
INK_2 = rl.Color(*brand.INK_2, 255)
TRACK = rl.Color(26, 41, 57, 255)
FILL = rl.Color(101, 159, 255, 255)
CAPTION = rl.Color(235, 243, 255, 255)
CLOCK = rl.Color(194, 214, 240, 255)
MARK_X, MARK_Y, MARK_W, MARK_H = 170, 45, 196, 140
TILE_SIZE = 12
CAPTION_MARGIN = 16
FONT_ASCENT = 1950 / 2048  # Pretendard SemiBold hhea ascent / units per em
ERROR_INK = rl.Color(*brand.ERROR, 255)

if gui_app.big_ui():
  ERROR_SYMBOL_SIZE = 160
  LABEL_SIZE = 60
  IP_SIZE = 60
  IP_TOP = 36
  ERROR_SIZES = (52, 44, 38, 32)
  MARGIN = 100
else:
  ERROR_SYMBOL_SIZE = 48
  LABEL_SIZE = 26
  IP_SIZE = 26
  IP_TOP = 10
  ERROR_SIZES = (20, 18, 16, 14)
  MARGIN = 16
FONT_LOAD_SIZE = max(LABEL_SIZE, IP_SIZE) * 2
RECOVERY_PORT = 6999

# The approved 136-unit canvas contains a 96 x 66 silhouette.
MARK_TOP = (68.0 - 35.0) / 136.0
MARK_BOTTOM = (101.0 - 68.0) / 136.0
MARK_HEIGHT = 66.0 / 136.0


def load_font() -> rl.Font:
  """Pretendard with only the glyphs the spinner can show. It starts before SCons builds the Korean atlas."""
  codepoints = sorted(map(ord, GLYPHS))
  buffer = rl.ffi.new("int[]", codepoints)
  font = rl.load_font_ex(str(FONT_DIR / "Pretendard-SemiBold.ttf"), FONT_LOAD_SIZE, rl.ffi.cast("int *", buffer),
                         len(codepoints))
  rl.gen_texture_mipmaps(font.texture)
  rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
  return font


def _read_language() -> str:
  """LanguageSetting. The source-build spinner can start before the params library is built: then Korean."""
  try:
    from openpilot.common.params import Params
    return lang.read(Params())
  except Exception:  # The Params extension may be unavailable before the build.
    return lang.KO


def _show_elapsed() -> bool:
  # Read the saved boolean before SCons has built the Params extension.
  default_root = Path(Paths.comma_home()) / "params" if PC else Path("/data/params")
  root = Path(os.environ.get("PARAMS_ROOT", default_root))
  prefix = os.environ.get("OPENPILOT_PREFIX", "d")
  try:
    return (root / prefix / "BootSpinnerShowElapsed").read_bytes() == b"1"
  except FileNotFoundError:
    return os.environ.get("BOOT_SPINNER_SHOW_ELAPSED") == "1"
  except OSError:
    return False


class Spinner(Widget):
  def __init__(self, *, boot: bool = False):
    super().__init__()
    self._font = load_font()
    self.status = SpinnerStatus(language=_read_language())
    self._started = time.monotonic()
    self.show_elapsed = _show_elapsed()
    self.time: float | None = None  # fixed time for screenshots; None follows the clock
    self.animation = WelcomeLight(boot=boot)
    self._mark = None
    self._revealed = 0
    self._eyes = (BACKGROUND,) * len(EYES)
    self._zoom = None
    self._zoom_level = -1
    self._tile_pixels = {}

  def set_text(self, text: str) -> None:
    if text == FINISH:
      if not self.status.error:
        self.animation.finish(self._elapsed_ms())
    elif self.animation.boot and text in BOOT_CHECKPOINTS:
      self.status.boot_rank = max(self.status.boot_rank, BOOT_CHECKPOINTS.index(text) + 1)
    else:
      self.status.feed(text)

  def _elapsed_ms(self) -> int:
    return round(1000 * (time.monotonic() - self._started if self.time is None else self.time))

  def _text(self, text: str, x: float, y: float, size: float, color: rl.Color, center: bool = True) -> float:
    draw_text_ex = getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex)
    # Exact pixel sizes with the spinner's own font: no FONT_SCALE or locale fallback.
    width = rl.measure_text_ex(self._font, text, size, 0.0).x  # noqa: TID251
    draw_text_ex(self._font, text, rl.Vector2(round(x - width / 2 if center else x), round(y)), size, 0.0, color)
    return y + size

  def _caption(self, text: str, rect: rl.Rectangle, baseline: int, size: int, color: rl.Color) -> None:
    height_scale = rect.height / HEIGHT
    size_px = size * height_scale
    max_width = rect.width * (WIDTH - 2 * CAPTION_MARGIN) / WIDTH
    width = rl.measure_text_ex(self._font, text, size_px, 0.0).x  # noqa: TID251
    if width > max_width:
      size_px *= max_width / width
    self._text(text, rect.x + rect.width / 2, rect.y + baseline * height_scale - size_px * FONT_ASCENT, size_px, color)

  def _draw_symbol(self, size: float, center_x: float, center_y: float, t: float, animate: bool) -> None:
    scale = size / brand.PIXEL_CANVAS
    left, top = center_x - size / 2, center_y - size / 2
    for x, y, color in brand.pixel_cells(t, animate=animate):
      pixel = rl.Rectangle(left + x * scale, top + y * scale, brand.PIXEL_SIZE * scale, brand.PIXEL_SIZE * scale)
      rl.draw_rectangle_rounded(pixel, 0.12, 4, rl.Color(*color, 255))

  @staticmethod
  def _mark_texture(background, body=None, eyes=None, rim=None):
    image = rl.gen_image_color(MARK_W, MARK_H, rl.Color(*background, 255))
    if body is not None:
      for x, y in BODY:
        rl.image_draw_rectangle(image, x - MARK_X, y - MARK_Y, TILE_SIZE, TILE_SIZE, rl.Color(*body, 255))
      for x, y in EYES:
        if rim is not None:
          rl.image_draw_rectangle(image, x - MARK_X - 1, y - MARK_Y - 1, 14, 14, rl.Color(*rim, 255))
        rl.image_draw_rectangle(image, x - MARK_X, y - MARK_Y, TILE_SIZE, TILE_SIZE, rl.Color(*eyes, 255))
    texture = rl.load_texture_from_image(image)
    rl.unload_image(image)
    rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_POINT)
    return texture

  def _paint_tile(self, x: int, y: int, color) -> None:
    if color not in self._tile_pixels:
      self._tile_pixels[color] = rl.ffi.new("unsigned char[]", bytes((*color, 255)) * (TILE_SIZE ** 2))
    rl.update_texture_rec(self._mark, rl.Rectangle(x - MARK_X, y - MARK_Y, TILE_SIZE, TILE_SIZE), self._tile_pixels[color])

  def _cycle_texture(self):
    if self._mark is None:
      self._mark = self._mark_texture(BACKGROUND)
    revealed = self.animation.level if self.animation.stage is Stage.INTRO else len(BODY)
    if revealed < self._revealed:
      for x, y in BODY[revealed:self._revealed]:
        self._paint_tile(x, y, BACKGROUND)
    else:
      for x, y in BODY[self._revealed:revealed]:
        self._paint_tile(x, y, BODY_COLOR)
    self._revealed = revealed
    eyes = self.animation.eyes()
    for (x, y), before, after in zip(EYES, self._eyes, eyes, strict=True):
      if before != after:
        self._paint_tile(x, y, after)
    self._eyes = eyes
    return self._mark

  def _render(self, rect: rl.Rectangle):
    now = self._elapsed_ms()
    if self.status.error:
      rl.draw_rectangle_rec(rect, BG)
      center_x = rect.x + rect.width / 2
      start_ip_monitor()
      ip_bottom = self._text(label_with_port(RECOVERY_PORT), center_x, rect.y + IP_TOP, IP_SIZE, INK_2)
      self._render_error(rect, center_x, ip_bottom)
      return

    self.animation.advance(now)
    stage, level = self.animation.stage, self.animation.level
    if stage is Stage.BLACK:
      rl.draw_rectangle_rec(rect, rl.BLACK)
      return

    def screen(x, y, width, height):
      return rl.Rectangle(rect.x + x * rect.width / WIDTH, rect.y + y * rect.height / HEIGHT,
                          width * rect.width / WIDTH, height * rect.height / HEIGHT)

    scale, background = 1, BACKGROUND
    if stage is Stage.FINALE:
      _, scale, background, body, eyes, rim = ZOOM_FRAMES[level]
      if level != self._zoom_level:
        if self._zoom is not None:
          rl.unload_texture(self._zoom)
        self._zoom = self._mark_texture(background, body, eyes, rim)
        self._zoom_level = level
      texture = self._zoom
    else:
      texture = self._cycle_texture()

    def zoomed(x, y, width, height):
      left = math.floor(268 + (x - 268) * scale + 0.5)
      top = math.floor(127 + (y - 127) * scale + 0.5)
      right = math.floor(268 + (x + width - 268) * scale + 0.5)
      bottom = math.floor(127 + (y + height - 127) * scale + 0.5)
      # The 1.5× frame still shows captions. Leave space below the enlarged mark.
      return screen(left, top - (14 if scale == 1.5 else 0), right - left, bottom - top)

    rl.draw_rectangle_rec(rect, rl.Color(*background, 255))
    rl.draw_texture_pro(texture, rl.Rectangle(0, 0, MARK_W, MARK_H),
                        zoomed(MARK_X, MARK_Y, MARK_W, MARK_H), rl.Vector2(0, 0), 0, rl.WHITE)

    finish = self.animation.finish_ms
    if scale == 1 and not self.animation.boot:
      rl.draw_rectangle_rec(screen(0, HEIGHT - 1, WIDTH, 1), TRACK)
      progress = 100 if finish is not None else self.status.progress or 0
      if progress:
        rl.draw_rectangle_rec(screen(0, HEIGHT - 1, WIDTH * progress // 100, 1), FILL)

    if scale < 2.5:
      if self.animation.boot:
        motto = BOOT_MOTTOS[-1] if finish is not None else BOOT_MOTTOS[self.status.boot_rank]
      else:
        motto = self.status.build_caption(finished=finish is not None)
      self._caption(motto, rect, 208, 24, CAPTION)
      if self.show_elapsed:
        minutes, seconds = divmod((now if finish is None else finish) // 1000, 60)
        self._caption(f"{minutes:02d}:{seconds:02d}", rect, 231, 18, CLOCK)

    if stage is Stage.FADE:
      rl.draw_rectangle_rec(rect, rl.Color(0, 0, 0, 64 * (level + 1)))

  def _render_error(self, rect: rl.Rectangle, center_x: float, ip_bottom: float) -> None:
    # Stopped, upright symbol; the error text is shown in full (smaller font if needed), never as a bar.
    clear = 0.25 * MARK_HEIGHT * ERROR_SYMBOL_SIZE
    head = MARK_HEIGHT * ERROR_SYMBOL_SIZE + clear + LABEL_SIZE
    text = "\n".join(self.status.error)
    max_width = rect.width - 2 * MARGIN
    available = rect.y + rect.height - MARGIN / 2 - (ip_bottom + clear + head)
    for size in ERROR_SIZES:
      lines = wrap_words(text, lambda s, size=size: rl.measure_text_ex(self._font, s, size, 0.0).x, max_width)  # noqa: TID251
      body = size * 0.3 + len(lines) * size * 1.15
      if body <= available:
        break

    top = max(rect.y + (rect.height - head - body) / 2, ip_bottom + clear)
    wheel_y = top + MARK_TOP * ERROR_SYMBOL_SIZE
    self._draw_symbol(ERROR_SYMBOL_SIZE, center_x, wheel_y, 0.0, False)
    y = self._text(self.status.label, center_x, wheel_y + MARK_BOTTOM * ERROR_SYMBOL_SIZE + clear, LABEL_SIZE, ERROR_INK)
    y += size * 0.3
    for line in lines:
      y = self._text(line, center_x, y, size, INK) + size * 0.15


def _stdin_lines(fd: int):
  """Read complete protocol messages even when multiple lines arrive in one write."""
  os.set_blocking(fd, False)
  pending = b""
  while True:
    try:
      chunk = os.read(fd, 65536)
    except BlockingIOError:
      yield ()
      continue
    if not chunk:
      return
    *lines, pending = (pending + chunk).split(b"\n")
    yield tuple(line.decode("utf-8", errors="replace") for line in lines)


def main():
  """Run the build spinner. The standalone --boot mode is dormant in production."""
  parser = argparse.ArgumentParser()
  parser.add_argument("--boot", action="store_true", help="show the normal-boot light sweep and accept UI readiness on stdin")
  options = parser.parse_args()
  # The source-build spinner starts before SCons has generated every font atlas.
  # Loading only these fonts avoids generating the large CJK atlases in parallel
  # with the build.
  gui_app.init_window("Spinner", fps=25, font_weights=(FontWeight.NORMAL, FontWeight.PRETENDARD))
  spinner = Spinner(boot=options.boot)
  messages = _stdin_lines(sys.stdin.fileno())
  for _ in gui_app.render():
    for text in next(messages, ()):
      spinner.set_text(text)

    spinner.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    if spinner.animation.stage is Stage.BLACK:
      gui_app.request_close()


if __name__ == "__main__":
  main()
