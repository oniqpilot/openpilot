#!/usr/bin/env python3
import pyray as rl
import select
import sys

from openpilot.common.network_info import start_ip_monitor, label_with_port
from openpilot.system.ui.lib import ionpilot_brand as brand, ionpilot_lang as lang
from openpilot.system.ui.lib.application import FONT_DIR, FontWeight, gui_app
from openpilot.system.ui.spinner_status import (GLYPHS, SpinnerStatus, indeterminate_span,
                                                wrap_words)
from openpilot.system.ui.widgets import Widget

BG = rl.Color(*brand.BG, 255)
INK = rl.Color(*brand.INK, 255)
INK_2 = rl.Color(*brand.INK_2, 255)
TRACK = rl.Color(*brand.LINE, 255)
ACCENT = rl.Color(*brand.ACCENT, 255)
ERROR_INK = rl.Color(*brand.ERROR, 255)

if gui_app.big_ui():
  SYMBOL_SIZE = 360
  ERROR_SYMBOL_SIZE = 160
  BAR_WIDTH = 1000
  BAR_HEIGHT = 20
  LABEL_SIZE = 60
  DETAIL_SIZE = 44
  IP_SIZE = 60
  IP_TOP = 36
  ERROR_SIZES = (52, 44, 38, 32)
  MARGIN = 100
else:
  SYMBOL_SIZE = 100
  ERROR_SYMBOL_SIZE = 48
  BAR_WIDTH = 260
  BAR_HEIGHT = 8
  LABEL_SIZE = 26
  DETAIL_SIZE = 18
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
  except Exception:  # noqa: BROAD_EXCEPT_OK - no params library yet
    return lang.KO


class Spinner(Widget):
  def __init__(self):
    super().__init__()
    self._font = load_font()
    self.status = SpinnerStatus(language=_read_language())
    self.time: float | None = None  # fixed time for screenshots; None follows the clock
    start_ip_monitor()

  def set_text(self, text: str) -> None:
    self.status.feed(text)

  def _text(self, text: str, x: float, y: float, size: float, color: rl.Color, center: bool = True) -> float:
    draw_text_ex = getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex)
    # Exact pixel sizes with the spinner's own font: no FONT_SCALE or locale fallback.
    width = rl.measure_text_ex(self._font, text, size, 0.0).x  # noqa: TID251
    draw_text_ex(self._font, text, rl.Vector2(round(x - width / 2 if center else x), round(y)), size, 0.0, color)
    return y + size

  def _draw_symbol(self, size: float, center_x: float, center_y: float, t: float, animate: bool) -> None:
    scale = size / brand.PIXEL_CANVAS
    left, top = center_x - size / 2, center_y - size / 2
    for x, y, color in brand.pixel_cells(t, animate=animate):
      pixel = rl.Rectangle(left + x * scale, top + y * scale, brand.PIXEL_SIZE * scale, brand.PIXEL_SIZE * scale)
      rl.draw_rectangle_rounded(pixel, 0.12, 4, rl.Color(*color, 255))

  def _draw_bar(self, x: float, y: float, t: float) -> None:
    track = rl.Rectangle(x, y, BAR_WIDTH, BAR_HEIGHT)
    rl.draw_rectangle_rounded(track, 1.0, 16, TRACK)
    if self.status.progress is None:
      start, end = indeterminate_span(t)
    else:
      start, end = 0.0, self.status.progress / 100.0
    width = (end - start) * BAR_WIDTH
    if width > 0:
      width = max(width, BAR_HEIGHT)
      rl.draw_rectangle_rounded(rl.Rectangle(x + start * BAR_WIDTH, y, width, BAR_HEIGHT), 1.0, 16, ACCENT)

  def _render(self, rect: rl.Rectangle):
    t = rl.get_time() if self.time is None else self.time
    rl.draw_rectangle_rec(rect, BG)
    center_x = rect.x + rect.width / 2
    ip_bottom = self._text(label_with_port(RECOVERY_PORT), center_x, rect.y + IP_TOP, IP_SIZE, INK_2)

    if self.status.error:
      self._render_error(rect, center_x, ip_bottom)
      return

    # Symbol, clear space, bar, label: centred, but never inside the symbol's clear space from the IP line.
    clear = 0.25 * MARK_HEIGHT * SYMBOL_SIZE
    label_gap = BAR_HEIGHT + LABEL_SIZE * 0.5
    group = MARK_HEIGHT * SYMBOL_SIZE + clear + label_gap + LABEL_SIZE + (DETAIL_SIZE * 1.3 if self.status.detail else 0)
    top = max(rect.y + (rect.height - group) / 2, ip_bottom + clear)
    wheel_y = top + MARK_TOP * SYMBOL_SIZE
    self._draw_symbol(SYMBOL_SIZE, center_x, wheel_y, t, self.status.progress != 100)

    bar_y = wheel_y + MARK_BOTTOM * SYMBOL_SIZE + clear
    self._draw_bar(center_x - BAR_WIDTH / 2, bar_y, t)

    label = self.status.label
    if self.status.progress is not None:
      label += f" · {self.status.progress}%"
    y = self._text(label, center_x, bar_y + label_gap, LABEL_SIZE, INK_2)
    if self.status.detail:
      self._text(self.status.detail, center_x, y + DETAIL_SIZE * 0.3, DETAIL_SIZE, INK_2)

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

def _read_stdin():
  """Non-blocking read of available lines from stdin."""
  lines = []
  while True:
    rlist, _, _ = select.select([sys.stdin], [], [], 0.0)
    if not rlist:
      break
    line = sys.stdin.readline().strip()
    if line == "":
      break
    lines.append(line)
  return lines


def main():
  # The source-build spinner starts before SCons has generated every font atlas.
  # Loading only these fonts avoids generating the large CJK atlases in parallel
  # with the build.
  gui_app.init_window("Spinner", font_weights=(FontWeight.NORMAL, FontWeight.PRETENDARD))
  spinner = Spinner()
  for _ in gui_app.render():
    text_list = _read_stdin()
    for text in text_list:
      spinner.set_text(text)

    spinner.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))


if __name__ == "__main__":
  main()
