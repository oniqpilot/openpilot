#!/usr/bin/env python3
"""Rebuild the Korean fallback font that stock draws all Korean text with.

Stock v1.0 ships NotoSansCJKkr-Regular.otf cut down to the 405 characters of its own Korean catalog (272 Hangul
syllables), so any other syllable draws as nothing. This rebuilds the same face (Noto Sans CJK KR Regular 2.004, the
version stock cut from) with every Hangul syllable and the punctuation Korean text uses, so new catalog entries never
need another cut for Hangul. The stock characters keep their glyphs and metrics (checked in tests/test_ko_font.py).

  curl -L -o /tmp/NotoSansCJKkr-Regular.otf "$SOURCE_URL"     # 16 MB, sha256 below
  python -m openpilot.oniq.ko.font_subset /tmp/NotoSansCJKkr-Regular.otf

The result is committed as a plain blob, not an LFS pointer (no LFS server of ours; the device installer copies it).
"""
import hashlib
import sys
from pathlib import Path

from openpilot.common.basedir import BASEDIR

SOURCE_URL = "https://github.com/notofonts/noto-cjk/raw/main/Sans/OTF/Korean/NotoSansCJKkr-Regular.otf"
SOURCE_SHA256 = "6bcb2a0703aa137e874fc2dffa85f6c21ba9a67fa329e81b8c801663af7e992a"
SOURCE_VERSION = "Version 2.004;hotconv 1.0.118;makeotfexe 2.5.65603"
TARGET = Path(BASEDIR) / "openpilot/selfdrive/assets/fonts/NotoSansCJKkr-Regular.otf"

RANGES = (
  (0x0020, 0x007E),  # ASCII
  (0x00A0, 0x00FF),  # Latin-1: degree, middle dot and the like
  (0x2010, 0x2027),  # dashes, quotes, bullet, ellipsis
  (0x2030, 0x203B),  # per mille, primes, reference mark
  (0x2190, 0x2199),  # arrows
  (0x2212, 0x2212),  # mathematical minus for signed speed offsets
  (0x3000, 0x303F),  # CJK symbols: 「」『』〈〉 and ideographic punctuation
  (0x3131, 0x318E),  # Hangul compatibility jamo
  (0xAC00, 0xD7A3),  # every Hangul syllable
  (0xFF01, 0xFF5E),  # fullwidth forms
)


def codepoints(stock_cmap: set[int]) -> list[int]:
  """The stock subset's characters (kept whatever they are) plus RANGES."""
  out = set(stock_cmap)
  for lo, hi in RANGES:
    out.update(range(lo, hi + 1))
  return sorted(out)


def build(source: Path, stock_cmap: set[int], target: Path) -> None:
  from fontTools import subset
  from fontTools.ttLib import TTFont
  digest = hashlib.sha256(source.read_bytes()).hexdigest()
  if digest != SOURCE_SHA256:
    raise SystemExit(f"{source}: sha256 {digest}, expected {SOURCE_SHA256} ({SOURCE_URL})")
  font = TTFont(str(source))
  if font["name"].getDebugName(5) != SOURCE_VERSION:
    raise SystemExit(f"{source}: version {font['name'].getDebugName(5)!r}, expected {SOURCE_VERSION!r}")
  options = subset.Options()
  options.drop_tables += ["DSIG"]  # stock's cut has no DSIG either
  options.name_IDs = ["*"]
  options.notdef_outline = True
  subsetter = subset.Subsetter(options)
  subsetter.populate(unicodes=codepoints(stock_cmap))
  subsetter.subset(font)
  font.save(str(target))


def main(argv: list[str]) -> None:
  from fontTools.ttLib import TTFont
  if len(argv) != 1:
    raise SystemExit(__doc__)
  build(Path(argv[0]), set(TTFont(str(TARGET)).getBestCmap()), TARGET)
  print(f"wrote {TARGET} ({TARGET.stat().st_size} bytes)")


if __name__ == "__main__":
  main(sys.argv[1:])
