"""Short-lived update-screen permission and a one-shot apply request."""
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ionview.staged_record import MARKER, approve, consume_approval, read_record

SCREEN_KEY = "IonpilotParkedUpdate"
APPLY_KEY = "IonpilotUpdateApplyRequest"
LEASE_MS = 2000
RENEW_MS = 500


def screen_params() -> Params:
  return Params("/dev/shm/params")


def monotonic_ms() -> int:
  return time.monotonic_ns() // 1_000_000


def recent(stamp, now: int) -> bool:
  return type(stamp) is int and 0 <= now - stamp < LEASE_MS


def parked_screen_active(params: Params, ui_running: bool, parked: bool) -> bool:
  stamp = params.get(SCREEN_KEY)
  if not ui_running:
    if stamp is not None:
      params.remove(SCREEN_KEY)
    return False
  return parked and recent(stamp, monotonic_ms())


class UpdateScreenLease:
  def __init__(self, params: Params):
    self.params = params
    self.last_write: int | None = None

  def update(self, parked: bool, now: int) -> None:
    if parked:
      if self.last_write is None or now - self.last_write >= RENEW_MS:
        self.params.put(SCREEN_KEY, now)
        self.last_write = now
    elif self.last_write is not None:
      self.params.remove(SCREEN_KEY)
      self.last_write = None


def accept_apply(params: Params, allowed: Callable[[], bool], finalized: str, check: Callable[[], dict | None]) -> bool:
  request = params.get(APPLY_KEY)
  if request is None:
    return False
  params.remove(APPLY_KEY)
  if not isinstance(request, dict) or not recent(request.get("time"), monotonic_ms()) or not allowed():
    return False
  record = check()
  if record is None or (request.get("branch"), request.get("commit")) != (record["branch"], record["commit"]):
    return False
  branch, commit = record["branch"], record["commit"]
  if not allowed():
    return False
  try:
    approve(finalized, branch, commit)
  except OSError:
    cloudlog.exception("Failed to record ONIQPILOT update approval")
    return False
  current = read_record(finalized)
  if (not Path(finalized, MARKER).is_file() or current is None
      or (current["branch"], current["commit"]) != (branch, commit) or not allowed()):
    consume_approval(finalized, branch, commit)
    return False
  params.put_bool("DoReboot", True)
  return True
