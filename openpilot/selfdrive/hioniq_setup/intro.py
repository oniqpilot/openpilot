"""What the phone setup shares with the carrot web's first-run intro (selfdrive/carrot), read from the web's own files so
the two cannot drift: the driving presets, the legal notice, and the record that first setup is done.

  presets      server/features/intro/presets.py, written as the web writes them: clamped to the setting, then put_typed
  legal notice web/src/features/intro/i18n.js, the very strings the web shows (the web records no acknowledgement)
  done         CARROT_STATE_DIR/intro.json, the web's completion file: first setup happens once per device, by either
"""
from __future__ import annotations

import contextlib
import functools
import importlib.util
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openpilot.selfdrive.carrot.server.config import CARROT_STATE_DIR
from openpilot.selfdrive.carrot.server.services.params import clamp_numeric, put_typed
from openpilot.selfdrive.carrot.server.services.settings import get_settings_cached

CARROT = Path(__file__).resolve().parents[1] / "carrot"
PRESETS_PY = CARROT / "server" / "features" / "intro" / "presets.py"
I18N_JS = CARROT / "web" / "src" / "features" / "intro" / "i18n.js"
INTRO_STATE = os.path.join(CARROT_STATE_DIR, "intro.json")
LEGAL_LANGUAGES = ("ko", "en")
DONE_REASON = "hioniq_setup"


def _load_presets() -> Any:
  # By path: importing it as a package module runs server/features/__init__.py, which imports every web route.
  spec = importlib.util.spec_from_file_location("carrot_intro_presets", PRESETS_PY)
  assert spec is not None and spec.loader is not None
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


_presets = _load_presets()
PRESET_NAMES: tuple[str, ...] = _presets.PRESET_NAMES
resolve_connection_preset = _presets.resolve_connection_preset


def _clamped(param: str, value: Any) -> tuple[Any, dict[str, Any] | None]:
  """routes.py `_clamped`: the clamp the settings screen applies, an int when the setting's bounds are ints."""
  p = get_settings_cached()[2].get(param)
  if p is None or not all(isinstance(p.get(k), (int, float)) for k in ("min", "max")):
    return value, p
  clamped = clamp_numeric(float(value), p)
  return (int(round(clamped)) if all(isinstance(p.get(k), int) for k in ("min", "max", "default")) else clamped), p


def preset_writes(name: str) -> list[tuple[str, Any, Callable[[Any, str, Any], None]]]:
  """(param, value, writer) for every param of the preset, in presets.py order."""
  writes = []
  for param, raw in _presets.get_preset(name).items():
    value, p = _clamped(param, raw)
    writes.append((param, value, functools.partial(put_typed, p=p)))
  return writes


_STRING = r'"(?:[^"\\]|\\.)*"'


@functools.cache
def legal_notice() -> dict[str, dict[str, Any]]:
  """{"ko"|"en": {"title", "body": [paragraphs], "ack"}} from the web intro's i18n.js, string for string."""
  text = I18N_JS.read_text(encoding="utf-8")
  blocks = dict(re.findall(r"^  (\w+): \{\n(.*?)^  \},?$", text, re.M | re.S))
  notice = {}
  for lang in LEGAL_LANGUAGES:
    block = blocks[lang]
    title = re.search(rf"^    legalTitle: ({_STRING}),$", block, re.M)
    body = re.search(r"^    legalBody: \[\n(.*?)^    \],$", block, re.M | re.S)
    ack = re.search(rf"^    legalAck: ({_STRING}),$", block, re.M)
    if title is None or body is None or ack is None:
      raise ValueError(f"no legal notice for {lang} in {I18N_JS}")
    notice[lang] = {"title": json.loads(title.group(1)), "body": [json.loads(s) for s in re.findall(_STRING, body.group(1))],
                    "ack": json.loads(ack.group(1))}
  return notice


class IntroRecord:
  """The web intro's completion file (features/intro/state.py). Read as the web reads it: a missing or unreadable file
  means not done. Written in its format, so a device set up from the phone does not show the web intro either."""

  def __init__(self, path: str = INTRO_STATE) -> None:
    self.path = path

  def done(self) -> bool:
    try:
      with open(self.path, encoding="utf-8") as f:
        raw = json.load(f)
    except Exception:
      return False
    return isinstance(raw, dict) and bool(raw.get("completed"))

  def mark(self) -> None:
    """Atomic like the web's write, through a temp file of its own: the web writes intro.json.tmp, never this one."""
    folder = os.path.dirname(self.path)
    os.makedirs(folder, exist_ok=True)
    record = {"version": 1, "completed": True, "completedAt": int(time.time()), "reason": DONE_REASON}  # noqa: TID251 (a wall-clock date, as the web writes)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=os.path.basename(self.path) + ".hioniq.", suffix=".tmp")
    try:
      with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
      os.replace(tmp, self.path)
    except BaseException:
      with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
      raise
