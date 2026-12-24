"""Roadmap 0.2: the comma four (mici) screens have Korean text in the stock catalog, and stay that way.

Stock v1.0 keeps one catalog per language (selfdrive/ui/translations/app_<lang>.po). Its generator walked only the tici
folders, and merge_po keeps only what the generated template lists, so Korean entries for mici strings would be wiped by
the next stock regeneration. These tests pin: every string mici passes to tr()/trn()/tr_noop() has Korean, and the
generator reads the mici folder.
"""
import ast
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.translations import update_translations
from openpilot.selfdrive.ui.translations.potools import extract_strings, parse_po

MICI_DIR = Path(BASEDIR) / "openpilot/selfdrive/ui/mici"
ONIQ_KO_DIR = Path(BASEDIR) / "openpilot/oniq/ko"
ONIQ_SETTINGS_DIR = Path(BASEDIR) / "openpilot/oniq/settings"
KO_PO = Path(BASEDIR) / "openpilot/selfdrive/ui/translations/app_ko.po"


def mici_sources() -> list[str]:
  """The mici UI, our list of selfdrived alert texts (oniq/ko/event_texts.py), which the mici alert renderer draws, and the
  settings the phone lists (oniq/settings/registry.py)."""
  return sorted(os.path.relpath(os.path.join(root, f), BASEDIR)
                for folder in (MICI_DIR, ONIQ_KO_DIR, ONIQ_SETTINGS_DIR) for root, _, files in os.walk(folder)
                for f in files if f.endswith(".py") and "/tests" not in root)


def event_alert_texts(device_type: str) -> set[str]:
  """Every static text selfdrived can put in an onroad alert on this device type."""
  from openpilot.oniq.ko.event_texts import events_on
  events = events_on(device_type)
  return {text for alerts in events.EVENTS.values() for alert in alerts.values() if isinstance(alert, events.Alert)
          for text in (alert.alert_text_1, alert.alert_text_2) if text}


def korean() -> dict:
  _, entries = parse_po(KO_PO)
  return {e.msgid: e for e in entries}


class TestKoreanCatalog(unittest.TestCase):
  def test_bump_camera_source_has_distinct_translation(self):
    ko = korean()
    self.assertEqual(ko["camera detection"].msgstr, "카메라")
    self.assertEqual(ko["camera"].msgstr, "단속 카메라")
    tree = ast.parse((MICI_DIR / "onroad/oniq_navi_hud.py").read_text())
    bump_draw = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_draw_bump")
    labels = {node.args[0].value for node in ast.walk(bump_draw)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr"
              and node.args and isinstance(node.args[0], ast.Constant)}
    self.assertIn("camera detection", labels)
    self.assertNotIn("camera", labels)

  def test_speed_camera_setting_has_korean(self):
    ko = korean()
    self.assertEqual(ko["speed camera slowdown"].msgstr, "과속카메라 감속")
    description = ("With openpilot longitudinal, slow down gently for speed cameras reported by the stock navigation.\n"  # noqa: ISC002
                   "Keep watching the road and control speed when needed.")
    self.assertIn("순정 내비게이션", ko[description].msgstr)
    self.assertIn("직접 속도를 조절", ko[description].msgstr)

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

  def test_catalog_names_the_files_that_translate_each_string(self):
    # A string put back as a plain literal (its tr() dropped) still has its file in the catalog's "#:" lines, so this
    # fails until the catalog is regenerated; a render check sees only the screens it draws.
    sources = set(mici_sources())
    used: dict[str, set[str]] = {}
    for entry in extract_strings(sorted(sources), BASEDIR):
      used[entry.msgid] = {ref.rsplit(":", 1)[0] for ref in entry.source_refs}
    listed = {msgid: {ref for line in e.source_refs for ref in line.split() if ref in sources} for msgid, e in korean().items()}
    differ = {msgid: (sorted(listed.get(msgid, set())), sorted(used.get(msgid, set())))
              for msgid in set(listed) | set(used) if listed.get(msgid, set()) != used.get(msgid, set())}
    self.assertEqual(differ, {}, "catalog files (left) differ from the files calling tr() (right)")

  def test_no_catalog_string_is_left_as_a_plain_literal(self):
    # The "#:" check above is per file: a file that still calls tr() on a string once keeps its line even when a second
    # use of the same string lost its tr(). So no literal outside tr()/trn()/tr_noop() may equal a string the catalog
    # lists for that file, except data the file compares against.
    data = {("openpilot/selfdrive/ui/mici/layouts/offroad_alerts.py", "dismiss"),  # the notification menu's button key
            ("openpilot/selfdrive/ui/mici/onroad/oniq_navi_hud.py", "camera")}  # BumpDisplay.source, never drawn
    listed: dict[str, set[str]] = {}
    for msgid, e in korean().items():
      for line in e.source_refs:
        for ref in line.split():
          listed.setdefault(ref, set()).add(msgid)
    bare = []
    for source in mici_sources():
      tree = ast.parse((Path(BASEDIR) / source).read_text(encoding="utf-8"))
      translated = {id(arg) for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and getattr(node.func, "id", getattr(node.func, "attr", None)) in ("tr", "trn", "tr_noop") for arg in node.args}
      bare += [f"{source}:{node.lineno} {node.value!r}" for node in ast.walk(tree)
               if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in translated
               and node.value in listed.get(source, ()) and (source, node.value) not in data]
    self.assertEqual(bare, [])

  def test_korean_keeps_each_placeholder(self):
    # str.format() fills "{}" in order: a Korean text with fewer drops a value, with more raises at draw time
    differ = [msgid for msgid, e in korean().items() if e.msgstr and msgid.count("{}") != e.msgstr.count("{}")]
    self.assertEqual(differ, [])

  def test_korean_does_not_rename_the_product(self):
    # 0.2 is translation only: the stock catalog keeps "openpilot" as is; branding is roadmap 0.4
    renamed = [e.msgid for e in korean().values() if "openpilot" in e.msgid and e.msgstr and "openpilot" not in e.msgstr]
    self.assertEqual(renamed, [])

  def test_the_device_is_written_comma(self):
    # user decision 2026-12-23: Comma, not 컴마 or 콤마; its particle follows the reading 콤마 (Comma를, Comma는)
    texts = [t for e in korean().values() for t in (e.msgstr, *e.msgstr_plural.values())]
    self.assertEqual([t for t in texts if re.search(r"컴마|콤마|Comma(을|은|이 |과|으로)", t)], [])
    self.assertTrue(any("Comma" in t for t in texts))

  def test_underlined_phrase_is_inside_its_korean_sentence(self):
    # a label underlines its phrase by finding it in the text, so the Korean phrase must be part of the Korean sentence
    def tr_value(node):
      if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "tr" and node.args and isinstance(node.args[0], ast.Constant):
        return node.args[0].value
      return None

    ko, pairs = korean(), []
    for source in mici_sources():
      for node in ast.walk(ast.parse((Path(BASEDIR) / source).read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
          continue
        phrase = next((tr_value(k.value) for k in node.keywords if k.arg == "underline"), None)
        if phrase is not None:
          pairs += [(phrase, text) for text in map(tr_value, node.args) if text and phrase in text]
    self.assertTrue(pairs, "no underlined phrase found in mici")
    broken = [(phrase, text) for phrase, text in pairs if ko[phrase].msgstr not in ko[text].msgstr]
    self.assertEqual(broken, [])

  def test_event_text_list_follows_selfdrived(self):
    # the list the catalog reads must be exactly selfdrived's static alert texts on a PC and on a comma four, so an
  # upstream rewording shows up here
    from openpilot.oniq.ko.event_texts import DEVICE_TYPES, EVENT_TEXTS
    tables = {device: event_alert_texts(device) for device in DEVICE_TYPES}
    self.assertNotEqual(tables["pc"], tables["mici"], "the comma four table is read as the PC one")
    self.assertEqual(set(EVENT_TEXTS), set().union(*tables.values()))
    self.assertEqual(len(EVENT_TEXTS), len(set(EVENT_TEXTS)))

  def test_runtime_alert_texts_follow_the_car(self):
    # belowSteerSpeed is built at runtime from the Ioniq 9's minSteerSpeed. Since 2026-12-19 it has none (no lateral floor:
    # it steers down to 0.3 m/s), so selfdrived builds no such text for it and the catalog keeps none: the list is empty,
    # the builder returns nothing, and no "Steer Assist Unavailable Below" entry is left. A minSteerSpeed coming back fails
    # here, so its texts get Korean again instead of showing English.
    from opendbc.car import gen_empty_fingerprint
    from opendbc.car.hyundai.interface import CarInterface
    from opendbc.car.hyundai.values import CAR
    from openpilot.oniq.ko.event_texts import DEVICE_TYPES, RUNTIME_EVENT_TEXTS, events_on, runtime_alerts
    CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, gen_empty_fingerprint(), [], alpha_long=False, is_release=False, docs=False)
    self.assertEqual(CP.minSteerSpeed, 0.)
    self.assertEqual(RUNTIME_EVENT_TEXTS, ())
    for device in DEVICE_TYPES:
      self.assertEqual(runtime_alerts(events_on(device)), [], device)
    self.assertEqual([msgid for msgid in korean() if msgid.startswith("Steer Assist Unavailable Below")], [])

  def test_offroad_alert_text_list_follows_the_json(self):
    # the comma four offroad alerts screen translates the text set_offroad_alert stored from alerts_offroad.json, so the
    # list the catalog reads must be exactly the JSON's texts (one that is only "%1" draws its extra)
    from openpilot.oniq.ko.offroad_alert_texts import OFFROAD_ALERT_TEXTS
    from openpilot.selfdrive.selfdrived.alertmanager import OFFROAD_ALERTS
    self.assertEqual(set(OFFROAD_ALERT_TEXTS), {a["text"] for a in OFFROAD_ALERTS.values() if a["text"] != "%1"})
    self.assertEqual(len(OFFROAD_ALERT_TEXTS), len(set(OFFROAD_ALERT_TEXTS)))

  def test_offroad_alert_extras_follow_their_sources(self):
    # the fixed values put in "%1": selfdrived's excessive actuation types and chestnut/status.py's PCIe alert texts
    from openpilot.oniq.ko.offroad_alert_texts import CHESTNUT_PCIE_EXTRAS, EXCESSIVE_ACTUATION_EXTRAS
    from openpilot.selfdrive.selfdrived.helpers import ExcessiveActuationType
    self.assertEqual(set(EXCESSIVE_ACTUATION_EXTRAS), {str(t) for t in ExcessiveActuationType})
    status = Path(BASEDIR) / "openpilot/system/hardware/chestnut/status.py"
    tree = ast.parse(status.read_text(encoding="utf-8"))
    pcie = {node.value for assign in ast.walk(tree) if isinstance(assign, ast.Assign)
            and any(getattr(t, "id", None) == "pcie_alert" for t in assign.targets)
            for node in ast.walk(assign.value) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    self.assertEqual(set(CHESTNUT_PCIE_EXTRAS), pcie)

  def test_korean_keeps_each_offroad_placeholder(self):
    # the offroad alerts screen fills "%1" with its extra after translating, so the Korean must keep it
    differ = [msgid for msgid, e in korean().items() if e.msgstr and msgid.count("%1") != e.msgstr.count("%1")]
    self.assertEqual(differ, [])

  def test_calibration_is_one_word(self):
    # user decision 2026-12-17: calibration reads 캘리브레이션 everywhere, never 보정. The steering lag and torque
    # response estimates (tici device panel) are learned corrections, left as 보정.
    learned = re.compile(r"steering (lag|torque response) calibration", re.IGNORECASE)
    entries = [e for e in korean().values() if re.search(r"calibrat", e.msgid, re.IGNORECASE) and not learned.search(e.msgid)]
    self.assertGreaterEqual(len(entries), 9)
    wrong = [(e.msgid, e.msgstr) for e in entries if "보정" in e.msgstr or "캘리브레이션" not in e.msgstr]
    self.assertEqual(wrong, [])

  def test_regeneration_reads_mici(self):
    seen = {}

    def capture(files, basedir):
      seen["files"] = list(files)
      raise StopIteration

    with mock.patch.object(update_translations, "extract_strings", side_effect=capture), self.assertRaises(StopIteration):
      update_translations.update_translations()
    mici = set(mici_sources())
    self.assertTrue(mici and mici <= set(seen["files"]), "update_translations does not walk selfdrive/ui/mici and oniq/ko")
