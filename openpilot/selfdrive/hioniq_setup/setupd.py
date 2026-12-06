#!/usr/bin/env python3
"""Serve first-run setup and an expiring, read-only Settings pairing window on wlan0."""
from __future__ import annotations

import asyncio
import errno
import os
import signal
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

try:
  import fcntl
except ImportError:
  fcntl = None

from openpilot.selfdrive.hioniq.bridged import IFACE, ensure_token, iface_ipv4, usable_ipv4

if TYPE_CHECKING:
  from openpilot.selfdrive.hioniq_setup.app import Record

PORT = 8766
SETUP_WINDOW = "HioniqSetupOpen"
PAIRING_WINDOW = "HioniqPairingUntil"
PAIRING_WINDOW_S = 15 * 60
CHECK_S = 5.0  # wlan0 address
TICK_S = 1.0  # idle timer
SHUTDOWN_TIMEOUT_S = 0.5


MAX_LAUNCHES = 3
# (window id, launches in it). The gate runs in the long-lived manager process, so this resets with the manager like
# CLEAR_ON_MANAGER_START.
_window: tuple[Any, int] | None = None


_bridge_locks: dict[str | int, threading.RLock] = {}
_bridge_locks_guard = threading.Lock()
_bridge_locks_held = threading.local()


@contextmanager
def bridge_state_lock(params: Any):
  """Serialize setup consent, Settings changes and backup restore for this Params store."""
  get_path = getattr(params, "get_param_path", None)
  directory = Path(get_path("HioniqBridgeEnabled")).parent.resolve() if get_path is not None else None
  # Keep the lock outside the key directory: Params.clearAll() deletes unknown files there.
  path = directory.parent / ".hioniq_bridge.lock" if directory is not None and directory.is_dir() else None
  key = str(path) if path is not None else id(params)
  with _bridge_locks_guard:
    lock = _bridge_locks.setdefault(key, threading.RLock())
  with lock:
    if path is None or fcntl is None:
      yield
      return

    held = getattr(_bridge_locks_held, "paths", set())
    _bridge_locks_held.paths = held
    if path in held:
      yield
      return

    with path.open("ab") as fd:
      try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX)
      except OSError as exc:
        if exc.errno not in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP):
          raise
      held.add(path)
      try:
        yield
      finally:
        held.remove(path)


def param_revision(params: Any, key: str) -> tuple[int, int] | None:
  try:
    stat = os.stat(params.get_param_path(key))
  except FileNotFoundError:
    return None
  return stat.st_ino, stat.st_mtime_ns


def set_bridge_without_setup(params: Any, enabled: bool, *, reaffirm: bool = True) -> bool:
  """An ordinary bridge toggle cannot authorize first-run setup."""
  with bridge_state_lock(params):
    was_enabled = params.get_bool("HioniqBridgeEnabled")
    if enabled == was_enabled and (not enabled or not reaffirm):
      return True
    if enabled and not was_enabled:
      params.put_bool("HioniqSetupOpen", False)
      if params.get_bool("HioniqSetupOpen"):
        return False
    before = param_revision(params, "HioniqBridgeEnabled")
    params.put_bool("HioniqBridgeEnabled", enabled)
    return (params.get_bool("HioniqBridgeEnabled") == enabled
            and (not enabled or param_revision(params, "HioniqBridgeEnabled") != before))


def pairing_open(params: Any) -> bool:
  return (params.get(PAIRING_WINDOW) or 0) > time.monotonic()


def active_window(params: Any) -> str | None:
  if pairing_open(params):
    return PAIRING_WINDOW
  if params.get_bool(SETUP_WINDOW) and params.get_bool("HioniqBridgeEnabled"):
    return SETUP_WINDOW
  return None


def close_window(params: Any, key: str, revision: tuple[int, int]) -> None:
  with bridge_state_lock(params):
    if param_revision(params, key) == revision:
      if key == PAIRING_WINDOW:
        params.remove(key)
      else:
        params.put_bool(key, False)


def may_run(params: Any, running: bool) -> bool:
  """Cap daemon launches per window, while allowing a running daemon to finish."""
  global _window
  try:
    key = active_window(params)
    if key is None:
      return False
    if running:
      return True
    revision = param_revision(params, key)
    if revision is None:
      return False
    current = (key, revision)
    launches = _window[1] if _window is not None and _window[0] == current else 0
    if launches >= MAX_LAUNCHES:
      close_window(params, key, revision)
      return False
    _window = (current, launches + 1)
    return True
  except Exception:
    return running


async def serve(params: Any, token: str | Callable[[], str | None], cars_provider: Callable[[], dict[str, list[str]]], record: Record,
                lookup: Callable[[str], str | None] = iface_ipv4, iface: str = IFACE, port: int = PORT,
                clock: Callable[[], float] = time.monotonic, check_s: float = CHECK_S, tick_s: float = TICK_S,
                stop: asyncio.Event | None = None, *, pairing_only: bool = False,
                window_open: Callable[[], bool] | None = None, close: Callable[[], None] | None = None) -> str:
  """Serves until the window closes or `stop` is set; returns why ("applied", "idle" or "stopped")."""
  from aiohttp import web

  from openpilot.selfdrive.hioniq_setup.app import WINDOW, make_app

  stop = stop or asyncio.Event()
  reasons: list[str] = []

  def on_close(reason: str) -> None:
    reasons.append(reason)
    stop.set()

  # Use this daemon instance's lock for both apply and its nested close callback.
  def write_lock():
    return bridge_state_lock(params) if window_open is not None else nullcontext()

  app = make_app(params, cars_provider, clock, on_close, token, record,
                 pairing_only=pairing_only, window_open=window_open, close=close, write_lock=write_lock)
  window = app[WINDOW]
  runner: Any = None
  host: str | None = None
  next_check = clock()
  try:
    while not stop.is_set() and (window_open is None or window_open()):
      now = clock()
      if now >= next_check:
        next_check = now + check_s
        addr = usable_ipv4(lookup(iface))
        if addr != host:
          if runner is not None:
            await runner.cleanup()
            runner = None
          host = addr
          if addr is not None:
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=SHUTDOWN_TIMEOUT_S)  # access log would print request lines
            await runner.setup()
            try:
              await web.TCPSite(runner, addr, port).start()
            except OSError:
              await runner.cleanup()
              runner, host = None, None
      window.tick()
      try:
        await asyncio.wait_for(stop.wait(), tick_s)
      except TimeoutError:
        pass
  finally:
    if runner is not None:
      await runner.cleanup()
  return reasons[0] if reasons else "stopped"


def main() -> None:
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import cached
  from openpilot.selfdrive.hioniq_setup.intro import IntroRecord

  params = Params()
  with bridge_state_lock(params):
    key = active_window(params)
    revision = param_revision(params, key) if key else None
    if key is None or revision is None:
      return
    ensure_token(params)

  def window_open():
    return active_window(params) == key and param_revision(params, key) == revision

  def close():
    close_window(params, key, revision)

  async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
      loop.add_signal_handler(sig, stop.set)
    await serve(params, lambda: params.get("HioniqBridgeToken"), cached(params), IntroRecord(), stop=stop,
                pairing_only=key == PAIRING_WINDOW, window_open=window_open, close=close)

  try:
    asyncio.run(run())
  except Exception:
    try:
      close()
    except Exception:
      pass
    raise


if __name__ == "__main__":
  main()
