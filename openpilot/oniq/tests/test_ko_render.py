"""Roadmap 0.2: the comma four (mici) screens render whole in English and Korean at 536x240.

oniq/ko/render_check.py renders every card of a real stock screen in both languages (in a fresh process, see there
why) and reports each drawn string. Per string this checks:
  - glyphs: every character has a glyph in the font it is drawn with (stock's Korean font was cut to its own catalog,
    so a new syllable would draw as nothing)
  - bounds: the measured text box stays inside its card (scrolling labels draw through a scissor and are skipped)
  - elision: Korean may not cut a card's text with "..." where English shows it whole
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.ko.render_check import SCREENS

BOUNDS_SLACK = 2  # px: antialiasing and rounding at the box edge
ELLIPSIS = "..."


def check(screen: str) -> dict:
  with tempfile.TemporaryDirectory() as tmp:
    result = Path(tmp) / "result.json"
    out = subprocess.run([sys.executable, "-m", "openpilot.oniq.ko.render_check", screen, "--out", str(result)],
                         capture_output=True, text=True, env=dict(os.environ), timeout=300)
    if out.returncode != 0:
      raise AssertionError(f"render_check {screen} exited {out.returncode}:\n{out.stderr[-3000:]}")
    return json.loads(result.read_text(encoding="utf-8"))


def problems(card: dict) -> list[str]:
  x, y, w, h = card["rect"]
  out = []
  for d in card["drawn"]:
    if d["missing"]:
      out.append(f"no glyph for {d['missing']!r} in {d['text']!r}")
    if d["scissored"]:
      continue
    bx, by, bw, bh = d["box"]
    if bx < x - BOUNDS_SLACK or bx + bw > x + w + BOUNDS_SLACK or by < y - BOUNDS_SLACK or by + bh > y + h + BOUNDS_SLACK:
      out.append(f"{d['text']!r} box ({bx:.0f},{by:.0f},{bw:.0f}x{bh:.0f}) outside card ({x:.0f},{y:.0f},{w:.0f}x{h:.0f})")
  return out


def elided(card: dict) -> bool:
  return any(d["text"].endswith(ELLIPSIS) for d in card["drawn"])


class TestKoreanRender(OpenpilotTestCase):
  @parameterized.expand(sorted(SCREENS))
  def test_screen(self, screen: str):
    result = check(screen)
    en, ko = result["en"], result["ko"]
    self.assertEqual([c["card"] for c in en], [c["card"] for c in ko], "the two languages built different cards")
    self.assertTrue(any(ord(ch) >= 0xAC00 for c in ko for d in c["drawn"] for ch in d["text"]), "no Hangul drawn in Korean")
    bad = []
    for language, cards in result.items():
      for i, card in enumerate(cards):
        bad += [f"{language} {screen}[{i}] {card['card']}: {p}" for p in problems(card)]
    for i, (e, k) in enumerate(zip(en, ko, strict=True)):
      if elided(k) and not elided(e):
        whole = [d["text"] for d in e["drawn"]]
        bad.append(f"ko {screen}[{i}] {k['card']}: elided {[d['text'] for d in k['drawn']]}, English whole {whole}")
    self.assertEqual(bad, [])
