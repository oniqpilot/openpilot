"""Settings a running process follows without a restart. No UI imports: plannerd and card load this."""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

from openpilot.common.realtime import drop_realtime
from openpilot.common.swaglog import cloudlog

MAX_RAW = 32  # bytes; longer than any value followed here


class Watch:
  """Notices changes of param files by their stamps, so an unchanged file is never read. poll() returns the changed keys."""

  def __init__(self, params: Any, keys: tuple[str, ...]) -> None:
    self._paths = {key: params.get_param_path(key) for key in keys}
    self._stamps: dict[str, tuple[int, int, int] | None] = {}

  @staticmethod
  def _stamp(path: str) -> tuple[int, int, int] | None:
    try:
      st = os.stat(path)
    except OSError:
      return None
    return st.st_ino, st.st_mtime_ns, st.st_size

  def poll(self) -> set[str]:
    stamps = {key: self._stamp(path) for key, path in self._paths.items()}
    changed = {key for key, stamp in stamps.items() if key not in self._stamps or self._stamps[key] != stamp}
    self._stamps = stamps
    return changed


def parse_bool(raw: bytes) -> bool:
  if raw not in (b"0", b"1"):
    raise ValueError("invalid boolean encoding")
  return raw == b"1"


class LiveSettings:
  """The last good value of each setting. `values` is replaced as a whole and never changed in place, so a control loop
  takes the reference once per frame and touches no file. A file that is missing or cannot be read keeps the last value.

  settings: for each key, how it is read at start (what the process always did) and how a changed file is parsed.
  absent: keys that normally have no file, each with its value then; also when the file goes away while running.
  """

  def __init__(self, params: Any, settings: dict[str, tuple[Callable[[], Any], Callable[[bytes], Any]]],
               absent: dict[str, Any] | None = None) -> None:
    self._params = params
    self._absent = absent or {}
    self._parse = {key: parse for key, (_, parse) in settings.items()}
    self._watch = Watch(params, tuple(settings))
    self._watch.poll()  # before the first read, so a change in between is seen by the next poll
    self._unread = set(settings)  # the first poll reads all again: a start value may stand for a read that failed
    self._failed: set[str] = set()
    self.values: dict[str, Any] = {key: start() for key, (start, _) in settings.items()}

  def poll(self) -> None:
    new: dict[str, Any] = {}
    self._unread |= self._watch.poll()
    for _ in range(3):
      self._read_changed(new)
      # Two files written together must not be published half old, half new: look again before handing over.
      if not (again := self._watch.poll()):
        break
      self._unread |= again
    if any(self.values[key] != value for key, value in new.items()):
      cloudlog.info(f"settings applied while running: { {k: v for k, v in new.items() if self.values[k] != v} }")
      self.values = {**self.values, **new}

  def _read_changed(self, new: dict[str, Any]) -> None:
    for key in tuple(self._unread):
      try:
        with open(self._params.get_param_path(key), "rb") as f:
          raw = f.read(MAX_RAW + 1)
        if len(raw) > MAX_RAW:
          raise ValueError("too long")
        new[key] = self._parse[key](raw)
      except (OSError, ValueError) as e:  # tried again on the next poll
        if key in self._absent and isinstance(e, FileNotFoundError):
          new[key] = self._absent[key]
          self._unread.discard(key)  # its stamp changes when it appears
          continue
        if key not in self._failed:
          cloudlog.warning(f"{key}: re-read failed, keeping {self.values[key]} ({type(e).__name__}): {e}")
          self._failed.add(key)
        continue
      self._unread.discard(key)
      self._failed.discard(key)

  def start(self, period: float = 0.5) -> None:
    threading.Thread(target=self._run, args=(period,), name="live_settings", daemon=True).start()

  def _run(self, period: float) -> None:
    drop_realtime()
    while True:
      time.sleep(period)
      try:
        self.poll()
      except Exception:
        cloudlog.exception("live settings stopped, keeping the last values")
        return
