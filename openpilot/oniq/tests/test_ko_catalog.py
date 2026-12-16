"""Roadmap 0.2: the comma four (mici) screens have Korean text in the stock catalog, and stay that way.

Stock v1.0 keeps one catalog per language (selfdrive/ui/translations/app_<lang>.po). Its generator walked only the tici
folders, and merge_po keeps only what the generated template lists, so Korean entries for mici strings would be wiped by
the next stock regeneration. These tests pin: every string mici passes to tr()/trn()/tr_noop() has Korean, and the
generator reads the mici folder.
"""
import os
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.translations import update_translations
from openpilot.selfdrive.ui.translations.potools import extract_strings, parse_po

MICI_DIR = Path(BASEDIR) / "openpilot/selfdrive/ui/mici"
KO_PO = Path(BASEDIR) / "openpilot/selfdrive/ui/translations/app_ko.po"


def mici_sources() -> list[str]:
  return sorted(os.path.relpath(os.path.join(root, f), BASEDIR)
                for root, _, files in os.walk(MICI_DIR) for f in files if f.endswith(".py") and "/tests" not in root)


def korean() -> dict:
  _, entries = parse_po(KO_PO)
  return {e.msgid: e for e in entries}


class TestKoreanCatalog(unittest.TestCase):
  def test_every_mici_string_has_korean(self):
    ko = korean()
    missing = []
    for entry in extract_strings(mici_sources(), BASEDIR):
      found = ko.get(entry.msgid)
      if found is None:
        missing.append(entry.msgid)
      elif entry.is_plural:
        if not found.msgstr_plural or not all(found.msgstr_plural.values()):
          missing.append(entry.msgid)
      elif not found.msgstr.strip():
        missing.append(entry.msgid)
    self.assertEqual(missing, [], f"{len(missing)} mici strings without Korean")

  def test_korean_does_not_rename_the_product(self):
    # 0.2 is translation only: the stock catalog keeps "openpilot" as is; branding is roadmap 0.4
    renamed = [e.msgid for e in korean().values() if "openpilot" in e.msgid and e.msgstr and "openpilot" not in e.msgstr]
    self.assertEqual(renamed, [])

  def test_regeneration_reads_mici(self):
    seen = {}

    def capture(files, basedir):
      seen["files"] = list(files)
      raise StopIteration

    with mock.patch.object(update_translations, "extract_strings", side_effect=capture), self.assertRaises(StopIteration):
      update_translations.update_translations()
    mici = set(mici_sources())
    self.assertTrue(mici and mici <= set(seen["files"]), "update_translations does not walk selfdrive/ui/mici")
