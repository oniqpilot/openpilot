#!/usr/bin/env python3
"""ionview_setupd: the phone setup window. Offroad only, opened by the device guide, closed by an apply or by idling.

The ionview bridge is read-only and onroad (selfdrive/ionview), so the writes the setup wizard needs live here, in
their own process, which the manager only runs offroad while IonviewBridgeEnabled and IonviewSetupOpen are both set.
The device guide's "set up from phone" tap sets both. This process serves selfdrive/ionview_setup/app.py on wlan0's
IPv4 address only, with the bridge's token, and when the window closes it clears IonviewSetupOpen and exits.

Its only writes: the allow-listed setup keys in app.py, the Ionview* keys, and the web intro's done file (intro.py).
"""
from __future__ import annotations

import asyncio
import errno
import os
import signal
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

try:
  import fcntl
except ImportError:
  fcntl = None

from openpilot.selfdrive.ionview.bridged import IFACE, ensure_token, iface_ipv4, usable_ipv4

if TYPE_CHECKING:
  from openpilot.selfdrive.ionview_setup.app import Record

PORT = 8766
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
  directory = Path(get_path("IonviewBridgeEnabled")).parent.resolve() if get_path is not None else None
  # Keep the lock outside the key directory: Params.clearAll() deletes unknown files there.
  path = directory.parent / ".ionview_bridge.lock" if directory is not None and directory.is_dir() else None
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


def window_id(params: Any) -> tuple[int, int]:
  """Which setup window is open: the IonviewSetupOpen file's inode and mtime. Every Params write replaces the file
  (write to a temp file, then rename), so each tap that opens a window gives a new id, and a window cleared by an onroad
  transition or a close and opened again is a new window even when no manager pass saw it closed."""
  st = os.stat(params.get_param_path("IonviewSetupOpen"))
  return st.st_ino, st.st_mtime_ns


def param_revision(params: Any, key: str) -> tuple[int, int] | None:
  try:
    stat = os.stat(params.get_param_path(key))
  except FileNotFoundError:
    return None
  return stat.st_ino, stat.st_mtime_ns


def set_bridge_without_setup(params: Any, enabled: bool, *, reaffirm: bool = True) -> bool:
  """An ordinary bridge toggle cannot authorize first-run setup."""
  with bridge_state_lock(params):
    was_enabled = params.get_bool("IonviewBridgeEnabled")
    if enabled == was_enabled and (not enabled or not reaffirm):
      return True
    if enabled and not was_enabled:
      params.put_bool("IonviewSetupOpen", False)
      if params.get_bool("IonviewSetupOpen"):
        return False
    before = param_revision(params, "IonviewBridgeEnabled")
    params.put_bool("IonviewBridgeEnabled", enabled)
    return (params.get_bool("IonviewBridgeEnabled") == enabled
            and (not enabled or param_revision(params, "IonviewBridgeEnabled") != before))


def may_run(params: Any, running: bool) -> bool:
  """process_config's gate beyond offroad. `running`: the manager's handle holds a live process that isn't being stopped.

  A launch needs the bridge enabled and the window open, and at most MAX_LAUNCHES per window: a daemon that keeps
  dying would otherwise be relaunched on every manager pass. Past the cap the window is closed, so the device guide
  has to open it again; if that write does not land, the same window stays capped. Runs in the manager loop, so it
  never raises; if Params fail it leaves things as they are.
  """
  global _window
  try:
    if not (params.get_bool("IonviewBridgeEnabled") and params.get_bool("IonviewSetupOpen")):
      return False
    if running:
      return True
    current = window_id(params)
    launches = _window[1] if _window is not None and _window[0] == current else 0
    if launches >= MAX_LAUNCHES:
      _window = (current, launches)
      params.put_bool("IonviewSetupOpen", False)
      return False
    _window = (current, launches + 1)
    return True
  except Exception:
    return running


async def serve(params: Any, token: str, cars_provider: Callable[[], dict[str, list[str]]], record: Record,
                lookup: Callable[[str], str | None] = iface_ipv4, iface: str = IFACE, port: int = PORT,
                clock: Callable[[], float] = time.monotonic, check_s: float = CHECK_S, tick_s: float = TICK_S,
                stop: asyncio.Event | None = None) -> str:
  """Serves until the window closes or `stop` is set; returns why ("applied", "idle" or "stopped")."""
  from aiohttp import web

  from openpilot.selfdrive.ionview_setup.app import WINDOW, make_app

  stop = stop or asyncio.Event()
  reasons: list[str] = []

  def on_close(reason: str) -> None:
    reasons.append(reason)
    stop.set()

  app = make_app(params, cars_provider, clock, on_close, token, record)
  window = app[WINDOW]
  runner: Any = None
  host: str | None = None
  next_check = clock()
  try:
    while not stop.is_set():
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
  from openpilot.selfdrive.ionview_setup.cars import cached
  from openpilot.selfdrive.ionview_setup.intro import IntroRecord

  params = Params()

  async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
      loop.add_signal_handler(sig, stop.set)
    await serve(params, ensure_token(params), cached(params), IntroRecord(), stop=stop)

  try:
    asyncio.run(run())
  except Exception:
    try:
      params.put_bool("IonviewSetupOpen", False)  # else the manager relaunches the crashed daemon on its next pass
    except Exception:
      pass
    raise


if __name__ == "__main__":
  main()
