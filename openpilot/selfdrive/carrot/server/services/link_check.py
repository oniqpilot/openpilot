"""Read-only adapter for the local Ioniq 9 link-check broker."""
from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9_PLATFORM, VEHICLE_DEFAULTS

from ..config import CARROT_STATE_DIR

RESULT_KEY = "Ioniq9LinkCheckResult"
MAX_MESSAGE = 8192
FRESH_MS = 300_000
ADAS_SETTINGS = {
  "HyundaiCameraSCC": 1,
  **VEHICLE_DEFAULTS[IONIQ9_PLATFORM],
  "EnableRadarTracks": 0,
}
CAPTURE_SETTINGS = frozenset(ADAS_SETTINGS) | {
  "EnableCornerRadar", "CcncClusterDisplay", "CcncTrafficBackground", "HDPuse",
}
CONNECTION_KEYS = CAPTURE_SETTINGS | {"CarSelected3", CONNECTION_METHOD_PARAM}
settings_lock = RLock()
_superseded_result = None
_settings_file_locked = False


def read_result(params=None) -> dict | None:
  try:
    if params is None:
      from .params import Params
      if Params is None:
        return None
      params = Params()
    result = params.get(RESULT_KEY)
    if isinstance(result, (str, bytes)) and len(result) <= MAX_MESSAGE:
      result = json.loads(result)
    if not isinstance(result, dict) or type(result.get("schemaVersion")) is not int or result["schemaVersion"] != 1:
      return None
    return result
  except Exception:
    # The native registry may not have this broker-owned key yet.
    return None


_STATES = {"idle": "idle", "waiting": "waiting", "capturing": "running",
           "complete": "result", "stale": "stale", "error": "incomplete"}


def _request(operation: str) -> dict:
  # The UI worktree can run without the core package while developing on a Mac.
  try:
    from openpilot.selfdrive.ioniq9_link_check.client import request
    reply = request(operation, timeout=0.5)
    state = _STATES.get(reply.get("state"))
    if state is not None:
      result = reply.get("result")
      progress = reply.get("progress") or {}
      elapsed = progress.get("elapsedMs", 0)
      return {
        "ok": True, "state": state, "result": result,
        "resultId": result.get("resultId") if isinstance(result, dict) else None,
        "progress": min(100, max(0, elapsed / 100)),
        "reason": progress.get("reason"),
        "retryAfterMs": reply.get("retryAfterMs", 0),
        "eligible": reply.get("eligible", []),
      }
  except (ImportError, OSError, ValueError, TypeError, AttributeError):
    pass
  return {"ok": False, "state": "unavailable"}


def request_check() -> dict:
  return _request("start")


def check_state() -> dict:
  return _request("status")


def verify_apply(result_id: str, name: str, expected_old: int) -> bool:
  # Apply remains off until the trusted broker implements on-car attestation.
  try:
    from openpilot.selfdrive.ioniq9_link_check.client import verify_apply as verify
    return verify(result_id, name, expected_old, timeout=0.15) is True
  except (ImportError, OSError, ValueError):
    return False


def superseded(result: dict) -> bool:
  return result.get("resultId") == _superseded_result


@contextmanager
def connection_settings_lock():
  """Serialize settings transactions and history across the web and phone servers."""
  global _settings_file_locked
  with settings_lock:
    if _settings_file_locked:
      yield
      return
    path = Path(CARROT_STATE_DIR) / ".connection_settings.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as lock_file:
      fcntl.flock(lock_file, fcntl.LOCK_EX)
      _settings_file_locked = True
      try:
        yield
      finally:
        _settings_file_locked = False


@contextmanager
def connection_settings_write(names):
  """Serialize connection writes and invalidate any displayed web check."""
  global _superseded_result
  names = set(names)
  affects_link_check = not CONNECTION_KEYS.isdisjoint(names)
  if not affects_link_check and "LanguageSetting" not in names:
    yield
    return
  with connection_settings_lock():
    if affects_link_check:
      result = read_result()
      if result is not None:
        _superseded_result = result.get("resultId")
    yield
