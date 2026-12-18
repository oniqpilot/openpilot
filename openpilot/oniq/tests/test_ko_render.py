"""Roadmap 0.2: the comma four (mici) screens render whole in English and Korean at 536x240.

oniq/ko/render_check.py renders every card of a real stock screen, and every card of the long-press description it
opens, in both languages (in a fresh process, see there why) and reports each drawn string. Checks:
  - glyphs: every drawn character has a glyph in the font it is drawn with (stock's Korean font was cut to its own
    catalog, so a new syllable would draw as nothing)
  - bounds: Korean text stays inside its card by as much as English does (a few stock cards draw their title a little
    above their rect in English too; scrolling labels draw through a scissor and are skipped)
  - elision: Korean may not cut a card's text with "..." where English shows it whole
  - untranslated: Korean draws no English text written in the mici sources or sent by selfdrived (a string left outside
    tr()), or an English mici format string with its values filled in, compared without case or spacing, per drawn
    string and per card (a description card draws one sentence in
    several lines, a slider one character at a time, an alert lowercased)
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.ko.render_check import SCREENS
from openpilot.system.ui.lib.multilang import UI_DIR

BOUNDS_SLACK = 2  # px: antialiasing and rounding at the box edge
# px a screen draws above its top edge by design. The alert renderer lifts a title 11 px when its font is 70 px or
# more (text1_y_offset), 4 px below that; Korean titles are short, so they get the big font and the full lift.
TOP_LIFT = {"alerts": 11}
# screens whose textures are icons beside text (the alert renderer's turn signal and blind spot icons), where Korean may
# not draw over an icon more than English does; elsewhere textures are also backgrounds under text
ICON_SCREENS = {"alerts"}
ELLIPSIS = "..."
MICI_DIR = Path(UI_DIR) / "mici"
KEEP_ENGLISH = {"connect.comma.ai", "openpilot"}  # an address, and the product name (kept as is until roadmap 0.4)
ENGLISH_LABEL = re.compile(r"[A-Za-z]{3,}")


def squash(text: str) -> str:
  return re.sub(r"\s+", "", text).lower()


def pieces(text: str) -> list[str]:
  """A source string as a screen may draw it: whole, per line, per sentence."""
  parts = [text, *text.split("\n"), *re.split(r"(?<=[.!?])\s+", text)]
  return [squash(p) for p in parts if ENGLISH_LABEL.search(p) and p.strip() not in KEEP_ENGLISH]


def english_texts() -> set[str]:
  """Every string literal in the mici sources (tests aside), every selfdrived alert text we list and every offroad alert
  text and fixed extra, squashed: what a Korean screen may not draw."""
  from openpilot.oniq.ko.event_texts import EVENT_TEXTS, RUNTIME_EVENT_TEXTS
  from openpilot.oniq.ko.offroad_alert_texts import OFFROAD_ALERT_EXTRAS, OFFROAD_ALERT_TEXTS
  found = set(EVENT_TEXTS) | set(RUNTIME_EVENT_TEXTS) | set(OFFROAD_ALERT_TEXTS) | set(OFFROAD_ALERT_EXTRAS)
  for path in MICI_DIR.rglob("*.py"):
    if "tests" in path.relative_to(MICI_DIR).parts:
      continue
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
      if isinstance(node, ast.Constant) and isinstance(node.value, str):
        found.add(node.value)
  return {piece for text in found for piece in pieces(text)}


PLACEHOLDER = re.compile(r"\{[^{}]*\}")


def english_templates() -> list[re.Pattern]:
  """The mici format strings ("{} min / {}") as patterns over a squashed drawn string, the values in place of their "{}":
  a formatted text has no literal of its own to compare with. Only those with an English word outside the placeholders."""
  found = set()
  for path in MICI_DIR.rglob("*.py"):
    if "tests" in path.relative_to(MICI_DIR).parts:
      continue
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
      if isinstance(node, ast.Constant) and isinstance(node.value, str) and PLACEHOLDER.search(node.value):
        found.add(node.value)
  return [re.compile(".+?".join(map(re.escape, PLACEHOLDER.split(squash(text))))) for text in sorted(found)
          if ENGLISH_LABEL.search(PLACEHOLDER.sub(" ", text))]


def korean_entries() -> set[str]:
  """Korean texts that differ from their English: a Latin one ("eSIM" for "esim") is the translation, not a miss."""
  from openpilot.selfdrive.ui.translations.potools import parse_po
  from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR
  _, entries = parse_po(str(TRANSLATIONS_DIR.joinpath("app_ko.po")))
  return {e.msgstr.strip() for e in entries if e.msgstr and e.msgstr != e.msgid}


def check(screen: str) -> dict:
  with tempfile.TemporaryDirectory() as tmp:
    result = Path(tmp) / "result.json"
    out = subprocess.run([sys.executable, "-m", "openpilot.oniq.ko.render_check", screen, "--out", str(result)],
                         capture_output=True, text=True, env=dict(os.environ), timeout=300)
    if out.returncode != 0:
      raise AssertionError(f"render_check {screen} exited {out.returncode}:\n{out.stderr[-3000:]}")
    return json.loads(result.read_text(encoding="utf-8"))


def overflow(card: dict, top_lift: float = 0) -> float:
  """How far, in px, the furthest unscissored text box reaches outside its card (above it, beyond top_lift)."""
  x, y, w, h = card["rect"]
  worst = 0.0
  for d in card["drawn"]:
    if d["scissored"]:
      continue
    bx, by, bw, bh = d["box"]
    worst = max(worst, x - bx, bx + bw - (x + w), y - by - top_lift, by + bh - (y + h))
  return worst


def over_icon(card: dict) -> float:
  """How far, in px, text reaches into an icon: the shorter side of the largest text and icon overlap."""
  worst = 0.0
  for d in card["drawn"]:
    bx, by, bw, bh = d["box"]
    for ix, iy, iw, ih in card["images"]:
      w = min(bx + bw, ix + iw) - max(bx, ix)
      h = min(by + bh, iy + ih) - max(by, iy)
      worst = max(worst, min(w, h))
  return worst


def by_key(cards: list[dict]) -> dict[str, list[dict]]:
  out = defaultdict(list)
  for card in cards:
    out[card["key"]].append(card)
  return out


def texts(cards: list[dict]) -> list[str]:
  return [d["text"] for c in cards for d in c["drawn"]]


def problems(result: dict, literals: set[str], top_lift: float = 0, korean: frozenset[str] = frozenset(),
             icons: bool = False, templates: tuple[re.Pattern, ...] = ()) -> list[str]:
  # a Korean text written in Latin letters ("SIM (...{})" for "sim (...{})") is the translation, filled in or not
  korean_formats = [re.compile(".+?".join(map(re.escape, PLACEHOLDER.split(k)))) for k in korean if PLACEHOLDER.search(k)]

  def translated(text: str) -> bool:
    return text.strip() in korean or any(k.fullmatch(text.strip()) for k in korean_formats)

  bad = []
  for card in result["ko"]:
    drawn = [d["text"] for d in card["drawn"]] + ["".join(d["text"] for d in card["drawn"])]
    bad += [f"ko {card['key']} {card['card']}: English {text!r}" for text in dict.fromkeys(drawn)
            if (squash(text) in literals or any(t.fullmatch(squash(text)) for t in templates)) and not translated(text)]
  for language, cards in result.items():
    for card in cards:
      bad += [f"{language} {card['key']} {card['card']}: no glyph for {d['missing']!r} in {d['text']!r}"
              for d in card["drawn"] if d["missing"]]
  en, ko = by_key(result["en"]), by_key(result["ko"])
  if set(en) != set(ko):
    bad.append(f"the two languages built different cards: {sorted(set(en) ^ set(ko))}")
  for key in sorted(set(en) & set(ko)):
    en_over = max(overflow(c, top_lift) for c in en[key])
    ko_over = max(overflow(c, top_lift) for c in ko[key])
    if ko_over > max(en_over, 0) + BOUNDS_SLACK:
      bad.append(f"ko {key} {ko[key][0]['card']}: text {ko_over:.0f} px outside the card (English {en_over:.0f}): {texts(ko[key])}")
    if icons:
      en_icon, ko_icon = max(map(over_icon, en[key])), max(map(over_icon, ko[key]))
      if ko_icon > max(en_icon, 0) + BOUNDS_SLACK:
        bad.append(f"ko {key} {ko[key][0]['card']}: text {ko_icon:.0f} px over an icon (English {en_icon:.0f}): {texts(ko[key])}")
    if any(t.endswith(ELLIPSIS) for t in texts(ko[key])) and not any(t.endswith(ELLIPSIS) for t in texts(en[key])):
      bad.append(f"ko {key} {ko[key][0]['card']}: elided {texts(ko[key])}")
  return bad


class TestKoreanRender(OpenpilotTestCase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    cls.literals = english_texts()
    cls.korean = frozenset(korean_entries())
    cls.templates = tuple(english_templates())

  @parameterized.expand(sorted(SCREENS))
  def test_screen(self, screen: str):
    result = check(screen)
    self.assertTrue(any(ord(ch) >= 0xAC00 for c in result["ko"] for d in c["drawn"] for ch in d["text"]),
                    f"{screen}: no Hangul drawn in Korean")
    self.assertEqual(problems(result, self.literals, TOP_LIFT.get(screen, 0), self.korean, screen in ICON_SCREENS,
                              self.templates), [], screen)
    if screen in ICON_SCREENS:
      self.assertTrue(any(c["images"] for c in result["ko"]), f"{screen}: no icon drawn")

  def test_runtime_alerts_are_drawn(self):
    # the runtime texts selfdrived builds for our car (event_texts.RUNTIME_EVENT_TEXTS) each get an alerts card, drawn in
    # English and in Korean (both lines of the translation). Since 2026-12-19 there are none: the Ioniq 9's low-speed
    # warning is gone with its minSteerSpeed, so no card draws "Steer Assist Unavailable Below"
    from openpilot.oniq.ko.event_texts import RUNTIME_EVENT_TEXTS
    from openpilot.selfdrive.ui.translations.potools import parse_po
    from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR
    _, entries = parse_po(str(TRANSLATIONS_DIR.joinpath("app_ko.po")))
    ko_text = {e.msgid: e.msgstr for e in entries}
    result = check("alerts")
    en, ko = by_key(result["en"]), by_key(result["ko"])
    self.assertTrue(en)
    self.assertEqual([key for key, cards in en.items() if "steerassistunavailablebelow" in squash("".join(texts(cards)))], [])
    for text in RUNTIME_EVENT_TEXTS:
      keys = [key for key, cards in en.items() if squash("".join(texts(cards))) == squash(text)]
      self.assertEqual(len(keys), 1, f"{text!r}: English cards {keys}")
      lines = ko_text[text].lower().split("\n")
      self.assertEqual(len(lines), 2, lines)
      self.assertEqual(texts(ko[keys[0]]), lines, text)


def hangul(text: str) -> bool:
  return any(0xAC00 <= ord(ch) <= 0xD7A3 for ch in text)


class TestProblems(OpenpilotTestCase):
  def test_text_over_an_icon(self):
    def card(text_x: float) -> dict:
      return {"key": "0", "card": "Alert", "rect": [0, 0, 536, 240], "images": [[2, 5, 104, 96]],
              "drawn": [{"text": "x", "box": [text_x, 0, 300, 50], "missing": "", "scissored": False}]}
    result = {"en": [card(110)], "ko": [card(60)]}
    self.assertEqual(len(problems(result, set(), icons=True)), 1)
    self.assertEqual(problems(result, set(), icons=False), [])


class TestKoreanActions(OpenpilotTestCase):
  """Screens that compare a translated label to decide what to do act the same in Korean as in English."""

  def test_metered_selector_sets_what_its_label_says(self):
    result = check("metered-selector")
    expected = None
    for language, r in result.items():
      chosen = dict(r["taps"])
      types = [chosen[option] for option in r["options"]]
      expected = expected or types
      self.assertEqual(types, expected, f"{language}: each label in order selects {types}, English {expected}")
      self.assertEqual(sorted(types), [0, 1, 2], language)
      self.assertEqual([[metered, chosen[label]] for metered, label in r["shown"]], [[m, m] for m, _ in r["shown"]],
                       f"{language}: the label shown for a type does not select it")
    self.assertEqual(expected, [0, 1, 2])  # default, metered, unmetered: MeteredType.UNKNOWN, YES, NO
    self.assertTrue(all(map(hangul, result["ko"]["options"])), result["ko"]["options"])

  def test_download_button_downloads(self):
    result = check("download-button")
    for language, r in result.items():
      self.assertEqual(r["signals"], [r["download"]], f"{language}: tapping {r['label']!r} did not ask for the download")
    self.assertTrue(hangul(result["ko"]["label"]), result["ko"]["label"])


class TestRenderCheckIsolation(OpenpilotTestCase):
  """The diagnostic reads none of this machine's params and leaves the importing process alone."""
  # what the device, prime, developer and firehose screens would show or send: the device ID, the serial, the user name
  IDENTIFIERS = {"DongleId": "0f1e2d3c4b5a6978", "HardwareSerial": "oniqserial7731", "GithubUsername": "oniq-sentinel-user"}

  def test_screens_do_not_show_this_machines_identifiers(self):
    params = Params()
    for key, value in self.IDENTIFIERS.items():
      params.put(key, value)
    for screen in ("device", "developer", "prime", "firehose"):
      dump = json.dumps(check(screen), ensure_ascii=False)
      leaked = [value for value in self.IDENTIFIERS.values() if value in dump]
      self.assertEqual(leaked, [], screen)

  def test_imported_main_refuses_to_run(self):
    # run from an import, an action would write to the importing process's params (the updater's fetch flag)
    code = "\n".join(["import sys", "from openpilot.oniq.ko import render_check",
                       "render_check.main(['download-button', '--out', sys.argv[1]])"])
    with tempfile.TemporaryDirectory() as tmp:
      out = subprocess.run([sys.executable, "-c", code, str(Path(tmp) / "r.json")], capture_output=True, text=True,
                           env=dict(os.environ), timeout=120)
    self.assertNotEqual(out.returncode, 0)
    self.assertIn("own process", out.stderr)
    self.assertFalse(Params().get_bool("UpdaterFetchAvailable"))

  def test_import_keeps_the_environment(self):
    code = "\n".join(["import os", "os.environ['SCALE'] = '2'", "os.environ['OFFSCREEN'] = '0'",
                       "import openpilot.oniq.ko.render_check", "print(os.environ['SCALE'], os.environ['OFFSCREEN'])"])
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=dict(os.environ), timeout=120)
    self.assertEqual(out.returncode, 0, out.stderr[-3000:])
    self.assertEqual(out.stdout.split(), ["2", "0"])
