"""The update screens in Korean: every string they draw has a Korean entry, the brief's button words are exact, and every
character they can draw (their Korean strings, the brand, RELEASE.json's notes) is in the font atlas, which stock builds
from app_ko.po's text."""
import json
import os
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.oniq.boot import lang
from openpilot.oniq.update.release_info import RELEASE_PATH
from openpilot.selfdrive.ui.translations.potools import extract_strings
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

UI_DIR = Path(BASEDIR, "openpilot", "oniq", "update", "ui")
PO = TRANSLATIONS_DIR / "app_ko.po"
KO, _ = load_translations(PO)
ATLAS = set(PO.read_text(encoding="utf-8")) | set(map(chr, range(32, 127)))  # application.py loads these codepoints


def ui_msgids() -> list[str]:
  files = sorted(os.path.relpath(p, BASEDIR) for p in UI_DIR.rglob("*.py"))
  return [entry.msgid for entry in extract_strings(files, BASEDIR)]


@pytest.mark.parametrize("msgid", ui_msgids())
def test_every_update_screen_string_is_in_korean(msgid):
  assert KO.get(msgid), f"no Korean for {msgid!r}"
  assert set(KO[msgid]) <= ATLAS


@pytest.mark.parametrize("msgid, ko", [
  ("check now", "지금 확인"),
  ("download", "받기"),
  ("Install update", "재부팅해서 적용"),
  ("update channel", "업데이트 채널"),
  ("No update to download", "받을 업데이트 없음"),  # the channel's ref is missing on the remote
  ("Update now?\nIt takes about {}-{} min", "지금 업데이트할까요?\n약 {}–{}분 걸려요"),
])
def test_the_menu_words(msgid, ko):
  assert KO[msgid] == ko


def test_the_brand_is_the_one_in_lang():
  assert KO["ONIQPILOT"] == lang.BRAND[lang.KO]
  assert set(lang.BRAND[lang.KO]) <= ATLAS


def test_the_local_release_notes_draw():
  release = json.loads(Path(BASEDIR, RELEASE_PATH).read_text(encoding="utf-8"))
  missing = {c for note in release["notes_ko"] for c in note} - ATLAS
  assert not missing, f"RELEASE.json notes use characters the font atlas lacks: {''.join(sorted(missing))}"


def test_regenerating_the_catalog_keeps_these_entries():
  source = Path(TRANSLATIONS_DIR, "update_translations.py").read_text(encoding="utf-8")
  assert '"oniq", "update", "ui"' in source


def test_regenerating_the_catalog_keeps_the_characters_of_release_notes():
  # The comment at the top of app_ko.po holds them; update_translations.py drops it, so put it back when this fails.
  assert set("굽꽉꾼날덜덧둡듣듯뜨뜻뺍손쉽였졌콘퀴튀퍼폭활") <= ATLAS
