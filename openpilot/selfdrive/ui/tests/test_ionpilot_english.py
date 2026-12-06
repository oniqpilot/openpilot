"""Every IonPilot string has an English version. Strings other branches add later fail here until they are translated.

Device text is English msgids with Korean in app_ko.po (multilang), so English coverage means: no Hangul literal hides in
the code, every msgid is ASCII (the English atlas has no middle dot, arrow or ellipsis) and has a Korean msgstr, and
a msgid that names the product reads ONIQPILOT in English (app_en.po).
"""
import ast
import re
from pathlib import Path
from string import Formatter

import pytest

from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

OPENPILOT = Path(__file__).resolve().parents[3]
HANGUL = re.compile("[가-힣]")

# Every file that holds IonPilot screen text. New ionpilot_* / hioniq* files under the UI dirs join by name.
OWNED = ["selfdrive/ui/layouts/home.py", "selfdrive/ui/mici/layouts/home.py", "selfdrive/ui/mici/layouts/update_prompt.py",
         "system/ui/spinner.py", "system/ui/spinner_status.py", "selfdrive/ui/mici/onroad/traffic_light.py"]
STOCK_TEXT = {"selfdrive/ui/layouts/home.py"}  # openpilot's own tr() strings live here too: only the brand is ours
OWNED_GLOBS = ["**/ionpilot*.py", "**/hioniq*.py"]
# Korean on purpose: each language in its own words, the brand names, and the spinner's rule table (checked against its English pair).
KOREAN_ALLOWED = {"system/ui/lib/ionpilot_lang.py", "system/ui/spinner_status.py"}
BRAND_MSGID = re.compile(r"ionpilot", re.IGNORECASE)


def owned_files() -> list[Path]:
  found = {OPENPILOT / name for name in OWNED}
  for base in ("selfdrive/ui", "system/ui"):
    for pattern in OWNED_GLOBS:
      found |= {p for p in (OPENPILOT / base).glob(pattern) if "tests" not in p.parts}
  return sorted(found)


def relative(path: Path) -> str:
  return path.relative_to(OPENPILOT).as_posix()


def docstrings(tree: ast.AST) -> set[int]:
  ids = set()
  for node in ast.walk(tree):
    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
      first = node.body[0]
      if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        ids.add(id(first.value))
  return ids


def literals(path: Path) -> list[tuple[str, str, int]]:
  """(kind, text, line): "tr" for the msgid of tr()/tr_noop()/trn(), "plural" for trn()'s plural form (ASCII only),
  "text" for any other string that is not a docstring."""
  tree = ast.parse(path.read_text(encoding="utf-8"))
  skip = docstrings(tree)
  translated: set[int] = set()
  out = []
  for node in ast.walk(tree):
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("tr", "_tr", "tr_noop", "trn") and node.args:
      for i, arg in enumerate(node.args[:2 if node.func.id == "trn" else 1]):
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
          translated.add(id(arg))
          out.append(("tr" if i == 0 else "plural", arg.value, arg.lineno))
  for node in ast.walk(tree):
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip | translated:
      out.append(("text", node.value, node.lineno))
  return out


KO, KO_PLURALS = load_translations(TRANSLATIONS_DIR / "app_ko.po")
EN, _ = load_translations(TRANSLATIONS_DIR / "app_en.po")


def test_the_scan_finds_the_ionpilot_files():
  names = {relative(p) for p in owned_files()}
  assert {"selfdrive/ui/ionpilot_update.py", "selfdrive/ui/mici/layouts/settings/ionpilot_update.py",
          "selfdrive/ui/mici/layouts/settings/hioniq.py", "system/ui/spinner_status.py"} <= names


@pytest.mark.parametrize("path", [p for p in owned_files() if relative(p) not in KOREAN_ALLOWED], ids=relative)
def test_no_korean_hides_in_the_code(path):
  korean = [(line, text) for kind, text, line in literals(path) if HANGUL.search(text)]
  assert korean == [], "a Korean literal needs an English pair: make it a tr() msgid or read ionpilot_lang"


@pytest.mark.parametrize("path", [p for p in owned_files() if relative(p) not in STOCK_TEXT], ids=relative)
def test_every_msgid_is_ascii_and_translated_to_korean(path):
  for kind, text, line in literals(path):
    if kind == "text":
      continue
    assert text.isascii(), f"{relative(path)}:{line} {text!r}: English msgids stay ASCII"
    if kind == "tr":
      assert KO.get(text) or any(KO_PLURALS.get(text, [])), f"{relative(path)}:{line} {text!r} has no Korean in app_ko.po"


def test_ionpilot_msgids_in_the_korean_file_are_english_ascii():
  po = (TRANSLATIONS_DIR / "app_ko.po").read_text(encoding="utf-8")
  owned = {relative(p) for p in owned_files()}
  checked = 0
  for block in po.split("\n\n"):
    if any(f"#: openpilot/{name}" in block for name in owned):
      msgid = re.search(r'^msgid "(.*)"$', block, re.MULTILINE)
      assert msgid and msgid.group(1).isascii(), block
      checked += 1
  assert checked >= 20


def test_the_product_reads_ionpilot_in_english():
  named = [msgid for msgid in KO if BRAND_MSGID.search(msgid)]
  assert "ionpilot update" in named
  for msgid in named:
    assert "ONIQPILOT" in EN.get(msgid, ""), f"{msgid!r}: the English file must say ONIQPILOT"


def test_the_brand_in_each_language():
  from openpilot.system.ui.lib import ionpilot_lang as lang
  assert (lang.brand_name("main_ko"), lang.brand_name("main_en")) == ("오닉파일럿", "ONIQPILOT")


# Korean-only text that is not IonPilot's own (carrot's S3 badge, day names, HUD labels, the bilingual startup
# recovery screen, a mojibake setup string). A new file with Korean in it must get an English pair, not join this list.
KOREAN_KNOWN = {
  "selfdrive/ui/b1_badge.py", "selfdrive/ui/onroad/hud_renderer.py", "selfdrive/ui/onroad/model_renderer.py",
  "selfdrive/ui/mici/onroad/hud_renderer.py", "system/ui/startup_recovery.py", "system/ui/tici_setup.py",
}


def test_no_other_ui_file_has_korean_text_without_an_english_pair():
  found = set()
  for base in ("selfdrive/ui", "system/ui"):
    for path in (OPENPILOT / base).rglob("*.py"):
      if "tests" in path.parts or path.name.startswith("test_"):
        continue
      if any(HANGUL.search(text) for kind, text, _ in literals(path)):
        found.add(relative(path))
  assert found - KOREAN_KNOWN - KOREAN_ALLOWED == set()


def test_every_korean_spinner_caption_has_an_english_pair():
  from openpilot.system.ui import spinner_status
  path = OPENPILOT / "system/ui/spinner_status.py"
  korean = {text for _, text, _ in literals(path) if HANGUL.search(text)}
  pairs = [(spinner_status.DEFAULT_LABEL, spinner_status.DEFAULT_LABEL_EN)]
  pairs.extend((ko, en) for _, _, ko, en in spinner_status._RULES)
  pairs.extend(zip(spinner_status.MOTTOS, spinner_status.MOTTOS_EN, strict=True))
  pairs.extend(zip(spinner_status.BOOT_MOTTOS, spinner_status.BOOT_MOTTOS_EN, strict=True))
  assert korean == {ko for ko, _ in pairs}
  for ko, en in pairs:
    assert en.strip() and en.isascii()
    assert {field for _, field, _, _ in Formatter().parse(ko)} == {field for _, field, _, _ in Formatter().parse(en)}

  for status, mottos in ((spinner_status.SpinnerStatus(), spinner_status.BOOT_MOTTOS),
                         (spinner_status.SpinnerStatus(language="main_en"), spinner_status.BOOT_MOTTOS_EN)):
    for rank, motto in enumerate(mottos[:-1]):
      status.boot_rank = rank
      assert status.boot_caption() == motto
    assert status.boot_caption(finished=True) == mottos[-1]


def test_the_device_info_software_card_has_korean_and_an_english_msgid():
  assert KO.get("Software") and HANGUL.search(KO["Software"])
  assert "Software".isascii()
