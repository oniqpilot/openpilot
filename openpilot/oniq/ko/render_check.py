#!/usr/bin/env python3
"""Render comma four (mici) screens in English and Korean at 536x240 and report every string drawn.

  python -m openpilot.oniq.ko.render_check <screen> --out result.json [--png DIR]

Run it in a fresh process (tests/test_ko_render.py does): on a PC, stock's GuiApplication opens and closes a probe window
at import to pick a scale, and on macOS creating the real window after that crashes about one run in three. SCALE=1
skips the probe, and is also the device's own pixel size.

Per language it builds the real stock screen after switching the catalog (tr() runs at construction), then renders
each card on its own at the card's real size, plus every card of the long-press description dialog a card opens.
It writes one JSON object to --out: {language: [{"key", "card": name, "rect": [x, y, w, h], "drawn": [...]}]} where each
drawn string
carries its measured box, whether it was drawn inside a scissor (a scrolling label) and the characters the font it was
drawn with has no glyph for.
"""
import argparse
import importlib
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

os.environ["SCALE"] = "1"
os.environ["OFFSCREEN"] = "1"

import raylib_nb as rl

WIDTH, HEIGHT = 536, 240
LANGUAGES = ("en", "ko")


def use_language(code: str) -> None:
  """Switch the catalog without persisting it (multilang.change_language writes the LanguageSetting param)."""
  from openpilot.system.ui.lib.multilang import multilang
  multilang._language = code
  multilang.setup()


def font_coverage() -> dict[int, set[str]]:
  """texture id -> characters the loaded atlas really has: in the atlas charset and in the font file."""
  from fontTools.ttLib import TTFont
  from openpilot.system.ui.lib.application import EXTRA_FONT_CHARS, FONT_DIR, NOTO_FONTS, FontWeight, gui_app
  from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR

  def cmap(name: str) -> set[int]:
    return set(TTFont(str(FONT_DIR.joinpath(name)), fontNumber=0).getBestCmap())

  out = {}
  for weight, font in gui_app._fonts.items():
    if weight != FontWeight.UNIFONT:
      have = cmap(weight.value)
      out[font.texture.id] = {c for c in gui_app.font_chars if ord(c) in have}
  for language, font in gui_app._fallback_fonts.items():
    chars = set(map(chr, range(32, 127))) | set(EXTRA_FONT_CHARS)
    chars.update(TRANSLATIONS_DIR.joinpath(f"app_{language}.po").read_text(encoding="utf-8"))
    have = cmap(NOTO_FONTS[language])
    out[font.texture.id] = {c for c in chars if ord(c) in have}
  return out


class Recorder:
  """Wraps the patched draw_text_ex (it applies the font fallback and FONT_SCALE) and the scissor calls."""

  def __init__(self):
    self.drawn: list[dict] = []
    self._scissor = 0

  def __enter__(self):
    from openpilot.system.ui.lib.application import FONT_SCALE, font_fallback
    coverage = font_coverage()
    inner_draw, inner_begin, inner_end = rl.draw_text_ex, rl.begin_scissor_mode, rl.end_scissor_mode

    def draw(font, text, position, font_size, spacing, tint):
      used = font_fallback(font)
      size = rl.measure_text_ex(used, text, font_size * FONT_SCALE, spacing)  # noqa: TID251
      if used.texture.id not in coverage:  # the Korean fallback atlas loads at its first draw
        coverage.update(font_coverage())
      have = coverage.get(used.texture.id)
      if have is None:  # a font this check does not know: report it rather than pass it unchecked
        missing = f"<unknown font texture {used.texture.id}>"
      else:
        missing = "".join(sorted({ch for ch in text if not ch.isspace() and ch not in have}))
      self.drawn.append({"text": text, "box": [position.x, position.y, size.x, size.y], "missing": missing,
                         "scissored": self._scissor > 0})
      return inner_draw(font, text, position, font_size, spacing, tint)

    def begin(*args):
      self._scissor += 1
      return inner_begin(*args)

    def end():
      self._scissor = max(0, self._scissor - 1)
      return inner_end()

    self._saved = {"draw_text_ex": inner_draw, "begin_scissor_mode": inner_begin, "end_scissor_mode": inner_end}
    vars(rl).update(draw_text_ex=draw, begin_scissor_mode=begin, end_scissor_mode=end)
    return self

  def __exit__(self, *exc):
    vars(rl).update(self._saved)


def render(widget, rect: rl.Rectangle, png: Path | None, frames: int = 3) -> list[dict]:
  with Recorder() as rec:
    for _ in range(frames):
      rec.drawn.clear()
      rl.begin_drawing()
      rl.clear_background(rl.BLACK)
      widget.render(rect)
      rl.end_drawing()
  if png is not None:
    from PIL import Image
    Image.fromarray(rl.cpu.screen()[::-1, :, :3]).save(png)
  return rec.drawn


def card_rect(widget) -> rl.Rectangle:
  w, h = widget.rect.width or WIDTH, widget.rect.height or HEIGHT
  return rl.Rectangle((WIDTH - w) / 2, (HEIGHT - h) / 2, w, h)


def description_dialog(widget):
  """The dialog a long press opens, if the card has a description."""
  from openpilot.selfdrive.ui.mici.widgets.dialog import SettingDescriptionDialog
  from openpilot.system.ui.lib.application import gui_app
  callback = getattr(widget, "_long_press_callback", None)
  if callback is None or getattr(callback, "__self__", None) is widget:  # trigger_shake: no description
    return None
  pushed: list = []
  original = gui_app.push_widget
  gui_app.push_widget = pushed.append
  try:
    callback()
  finally:
    gui_app.push_widget = original
  return pushed[0] if pushed and isinstance(pushed[0], SettingDescriptionDialog) else None


def scroller_cards(layout) -> list:
  return list(layout._scroller.items)


def expand(cards: list) -> list[tuple[str, object]]:
  """(key, card) for the cards and every card of their description dialogs. The key names the top-level card, so the
  two languages can be matched even when a translated description splits into a different number of cards."""
  out = []
  for i, card in enumerate(cards):
    out.append((f"{i}", card))
    dialog = description_dialog(card)
    if dialog is not None:
      out.extend((f"{i}/description", c) for c in scroller_cards(dialog))
  return out


def _layout(module: str, cls: str) -> Callable[[], list]:
  def build():
    return scroller_cards(getattr(importlib.import_module(module), cls)())
  return build


SETTINGS = "openpilot.selfdrive.ui.mici.layouts.settings"
SCREENS: dict[str, Callable[[], list]] = {
  "settings": _layout(f"{SETTINGS}.settings", "SettingsLayout"),
  "driving": _layout(f"{SETTINGS}.driving", "DrivingLayoutMici"),
  "device": _layout(f"{SETTINGS}.device.device_layout", "DeviceLayoutMici"),
  "prime": _layout(f"{SETTINGS}.device.prime", "PrimeScroller"),
  "developer": _layout(f"{SETTINGS}.developer", "DeveloperLayoutMici"),
  "software": _layout(f"{SETTINGS}.software", "SoftwareLayoutMici"),
  "firehose": _layout(f"{SETTINGS}.firehose", "FirehoseLayout"),
}


def run(screen: str, png_dir: Path | None) -> dict:
  from openpilot.system.ui.lib.application import gui_app
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("oniq ko render check")
  out = {}
  for language in LANGUAGES:
    use_language(language)
    cards = []
    for i, (key, card) in enumerate(expand(SCREENS[screen]())):
      if not card.is_visible:
        continue
      rect = card_rect(card)
      png = png_dir / f"{screen}-{i:02d}-{language}.png" if png_dir else None
      cards.append({"key": key, "card": type(card).__name__, "rect": [rect.x, rect.y, rect.width, rect.height],
                    "drawn": render(card, rect, png)})
    out[language] = cards
  return out


def main(argv: list[str]) -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument("screen", choices=sorted(SCREENS))
  parser.add_argument("--out", type=Path, required=True, help="write the result here as JSON")
  parser.add_argument("--png", type=Path, help="also save each rendered card as a PNG here")
  args = parser.parse_args(argv)
  if args.png:
    args.png.mkdir(parents=True, exist_ok=True)
  result = run(args.screen, args.png)
  args.out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
  main(sys.argv[1:])
