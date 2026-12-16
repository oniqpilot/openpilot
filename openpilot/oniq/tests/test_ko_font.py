"""Roadmap 0.2: the Korean fallback font has a glyph for every character Korean text uses.

Stock draws all Korean text with NotoSansCJKkr-Regular.otf, and stock's copy is cut down to its own catalog's 272
syllables: a syllable outside them draws as nothing. oniq/ko/font_subset.py rebuilds it from the same face with every
syllable; these tests hold that, and that the stock characters keep their metrics so stock layout does not move.
"""
import unittest
from pathlib import Path

from fontTools.ttLib import TTFont

from openpilot.common.basedir import BASEDIR
from openpilot.oniq.ko.font_subset import SOURCE_VERSION, TARGET

KO_PO = Path(BASEDIR) / "openpilot/selfdrive/ui/translations/app_ko.po"
STOCK_ADVANCES = Path(BASEDIR) / "openpilot/oniq/ko/stock_font_advances.tsv"


class TestKoreanFont(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.font = TTFont(str(TARGET))
    cls.cmap = cls.font.getBestCmap()

  def test_every_hangul_syllable(self):
    missing = [chr(cp) for cp in range(0xAC00, 0xD7A4) if cp not in self.cmap]
    self.assertEqual(len(missing), 0, f"{len(missing)} syllables without a glyph, e.g. {''.join(missing[:20])}")

  def test_every_character_of_the_korean_catalog(self):
    text = KO_PO.read_text(encoding="utf-8")
    missing = sorted({ch for ch in text if not ch.isspace() and ord(ch) not in self.cmap})
    self.assertEqual(missing, [], "app_ko.po uses characters the Korean font cannot draw: add them to RANGES")

  def test_same_face_and_vertical_metrics_as_stock(self):
    f = self.font
    self.assertEqual(f["name"].getDebugName(5), SOURCE_VERSION)
    self.assertEqual(f["name"].getDebugName(4), "Noto Sans CJK KR")
    self.assertEqual((f["head"].unitsPerEm, f["hhea"].ascent, f["hhea"].descent, f["hhea"].lineGap), (1000, 1160, -288, 0))
    self.assertEqual((f["OS/2"].sTypoAscender, f["OS/2"].sTypoDescender, f["OS/2"].usWinAscent, f["OS/2"].usWinDescent),
                     (880, -120, 1160, 288))

  def test_stock_characters_keep_their_advance(self):
    metrics = self.font["hmtx"].metrics
    changed = []
    for line in STOCK_ADVANCES.read_text().splitlines():
      if line.startswith("#"):
        continue
      cp, advance = line.split("\t")
      glyph = self.cmap.get(int(cp, 16))
      if glyph is None or metrics[glyph][0] != int(advance):
        changed.append(cp)
    self.assertEqual(changed, [])
