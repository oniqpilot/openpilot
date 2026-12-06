"""Read-only adapter for the local Ioniq 9 link-check broker."""
from __future__ import annotations

import json
from contextlib import contextmanager
from threading import RLock

from openpilot.selfdrive.hioniq_setup.cars import IONIQ9_PLATFORM, VEHICLE_DEFAULTS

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
CONNECTION_KEYS = CAPTURE_SETTINGS | {"CarSelected3"}
settings_lock = RLock()
_superseded_result = None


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
def connection_settings_write(names):
  """Keep web writes to the connection settings from interleaving with apply."""
  global _superseded_result
  if CONNECTION_KEYS.isdisjoint(names):
    yield
    return
  with settings_lock:
    result = read_result()
    if result is not None:
      _superseded_result = result.get("resultId")
    yield
