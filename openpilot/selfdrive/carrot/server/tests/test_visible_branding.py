"""Guard display text while preserving legacy protocol and configuration names."""

from collections import Counter
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[5]
CATALOGS = (
  "openpilot/selfdrive/carrot_settings.json",
  "tools/carrot_assistant/catalog.json",
)
# These catalog fields carry stable setting/menu identifiers, including param lists.
CATALOG_ID_FIELDS = {"id", "name", "params"}
SOURCE_PATHS = (
  "openpilot/selfdrive/carrot",
  "openpilot/selfdrive/ui/mici",
  "openpilot/selfdrive/ui/translations",
  "openpilot/selfdrive/hioniq_setup",
  "openpilot/selfdrive/hioniq/RELEASE.json",
  "openpilot/selfdrive/hioniq/RELEASE.md",
  "openpilot/system/webrtc",
  "tools/carrot_assistant",
  "RELEASES.md",
)
SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".html", ".json", ".po", ".md"}
# Built bundles are checked via their authored sources. Tests, operator docs,
# third-party assets, and dependency metadata aren't product display sources.
EXCLUDED_DIRS = {"tests", "generated", "assets", "node_modules", "__pycache__", "vendor"}
RUNTIME_MARKDOWN = {"RELEASES.md", "RELEASE.md", "VOICE_RULES.md"}
DEPENDENCY_METADATA = {"package-lock.json", "package.json"}
BRAND = re.compile(
  r"""
  캐럿 | 당근 | 胡[萝蘿][卜蔔] |
  (?<![a-z0-9_./-])carrot(?:
    [-_](?:backup|settings|params|export|terminal)(?![a-z0-9_/-]) |
    (?:[ -]?(?:pilot|vision|cruise|navi|web|assist|dashcam)|2-v9)?
    (?![a-z0-9_/-]|\.[a-z0-9])
  )
  """,
  re.IGNORECASE | re.VERBOSE,
)
# Namespaced DOM events are machine-readable, including where listed in arrays.
DOM_EVENT = re.compile(r"""['"`]carrot:[a-z][a-z0-9-]+(?=['"`])""")
CATALOG_BRAND = re.compile(r"carrot|캐럿|당근|胡[萝蘿][卜蔔]", re.IGNORECASE)


def catalog_strings(value, path=()):
  if isinstance(value, dict):
    for key, child in value.items():
      if key not in CATALOG_ID_FIELDS:
        yield from catalog_strings(child, (*path, key))
  elif isinstance(value, list):
    for index, child in enumerate(value):
      yield from catalog_strings(child, (*path, index))
  elif isinstance(value, str):
    yield path, value


def test_catalog_display_strings():
  violations = [
    f"{filename} {path}: {value}"
    for filename in CATALOGS
    for path, value in catalog_strings(json.loads((ROOT / filename).read_text(encoding="utf-8")))
    if CATALOG_BRAND.search(value)
  ]
  assert not violations, "\n".join(violations)


def authored_sources():
  for name in SOURCE_PATHS:
    root = ROOT / name
    for path in sorted(root.rglob("*")) if root.is_dir() else [root]:
      relative = path.relative_to(ROOT)
      if (path.suffix not in SOURCE_SUFFIXES or not path.is_file()
          or EXCLUDED_DIRS.intersection(relative.parts)
          or relative.as_posix() in CATALOGS
          or path.name in DEPENDENCY_METADATA
          or path.name == "test.mjs"
          or path.name.endswith(".test.mjs")
          or (path.suffix == ".md" and path.name not in RUNTIME_MARKDOWN)):
        continue
      yield path


def source_branding_hits():
  for path in authored_sources():
    for line in path.read_text(encoding="utf-8").splitlines():
      line = line.strip()
      searchable = DOM_EVENT.sub("", line) if path.suffix == ".js" else line
      if BRAND.search(searchable):
        yield path.relative_to(ROOT).as_posix() + "\t" + line


def test_authored_display_sources():
  # Compare counts as well as literals so an existing internal line cannot be
  # copied into a new surface without review. Line numbers may move freely.
  allowlist = Path(__file__).with_name("visible_branding_allowlist.txt")
  allowed = Counter(line for line in allowlist.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#"))
  found = Counter(source_branding_hits())
  assert found == allowed, (
    "Review legacy branding in display sources.\nNew matches:\n"
    + "\n".join((found - allowed).elements())
    + "\nStale exceptions:\n"
    + "\n".join((allowed - found).elements())
  )
