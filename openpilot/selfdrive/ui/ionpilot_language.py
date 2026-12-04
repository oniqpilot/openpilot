"""The language picker's logic: what a pick writes, when the screen restarts, and following a write from outside (the phone wizard).

The mici widgets build their text once and the font atlas is chosen at start, so a language change takes a UI restart:
the manager restarts a UI that exits (restart_if_crash).
"""
import time
from collections.abc import Callable

from openpilot.system.ui.lib import ionpilot_lang as lang

POLL_S = 1.0


def choose(params, language: str, loaded: str, offroad: bool, restart: Callable[[], None]) -> bool:
  """Store the picked language (always an explicit main_ko / main_en); restart the UI when the screen shows another one."""
  if not offroad or language not in lang.CHOICES:
    return False
  lang.write(params, language)
  if lang.code_of(language) != loaded:
    restart()
  return True


class LanguageWatcher:
  """True once, when LanguageSetting names a language other than the one the screen was started in (and the car is off)."""

  def __init__(self, params, loaded: str, clock: Callable[[], float] = time.monotonic):
    self._params = params
    self._loaded = loaded
    self._clock = clock
    self._next = 0.0

  def changed(self, offroad: bool) -> bool:
    now = self._clock()
    if not offroad or now < self._next:
      return False
    self._next = now + POLL_S
    return lang.code_of(lang.read(self._params)) != self._loaded
