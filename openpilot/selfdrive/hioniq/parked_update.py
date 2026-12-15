"""Short-lived update-screen permission and a one-shot apply request."""
import os
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.vehicle_parked import (car_is_unrecognized, car_state_fresh, car_state_park_status,
                                             unrecognized_speed_allows_access)
from openpilot.selfdrive.hioniq.ignition import ignition_status
from openpilot.selfdrive.hioniq.staged_record import MARKER, approve, consume_approval, read_record

SCREEN_KEY = "IonpilotParkedUpdate"
APPLY_KEY = "IonpilotUpdateApplyRequest"
LEASE_MS = 2000
RENEW_MS = 500


def ignition_is_off(sm) -> bool:
  return ignition_status(sm) is False


def offroad_source_ready(sm) -> bool:
  # NOBOARD deliberately lacks both publishers. A previously observed source can never use this exception.
  if os.getenv("NOBOARD") is not None and not (sm.seen["pandaStates"] or sm.seen["carState"]):
    return True
  return ignition_is_off(sm)


def offroad_update_allowed(started: bool, parked_status: bool | None, offroad_source_ok: bool) -> bool:
  return not started and parked_status is not False and offroad_source_ok


UNMETERED_TYPES = ("wifi", "ethernet")


def unmetered_network(device_state) -> bool:
  """Wi-Fi or ethernet that NetworkManager does not mark metered (a phone hotspot usually is); never cellular."""
  return str(device_state.networkType) in UNMETERED_TYPES and not device_state.networkMetered


UPDATER_IDLE = "idle"


def clear_stale_updater_state(params: Params, updater_alive: bool) -> None:
  """updated writes UpdaterState and resets it only at its own start and after a pass. Stopped mid-download (the car left
  Park, Wi-Fi dropped, the update screen closed), it would leave 「받는 중…」 on the home screen until it ran again."""
  if updater_alive:
    return
  if params.get("UpdaterState") not in (None, UPDATER_IDLE):
    params.put("UpdaterState", UPDATER_IDLE)
  if params.get_bool("IonpilotAutoFetch"):  # its flag too, or the screen could never start updated again
    params.remove("IonpilotAutoFetch")


def unrecognized_gear_not_park(sm) -> bool:
  """An unrecognized (mock) car reports no gear ("unknown"); one it does report, fresh and valid, is believed: stopped
  in Drive is not Park. A device alone on a desk has no carState at all, so this never blocks it."""
  if not car_state_fresh(sm, time.monotonic_ns()) or not sm.valid["carState"]:
    return False
  return str(sm["carState"].gearShifter) not in ("park", "unknown")


def update_park_status(sm, params: Params) -> bool | None:
  if car_is_unrecognized(params):
    if unrecognized_gear_not_park(sm):
      return False
    # A thermal stop can mark the device offroad while ignition is still on.
    return ((sm["deviceState"].started or ignition_is_off(sm))
            and unrecognized_speed_allows_access(sm, time.monotonic_ns()))
  return car_state_park_status(sm)


def update_allowed(sm, params: Params) -> bool:
  parked_status = update_park_status(sm, params)
  return parked_status is True or offroad_update_allowed(sm["deviceState"].started, parked_status, offroad_source_ready(sm))


def screen_params() -> Params:
  return Params("/dev/shm/params")


def monotonic_ms() -> int:
  return time.monotonic_ns() // 1_000_000


def recent(stamp, now: int) -> bool:
  return type(stamp) is int and 0 <= now - stamp < LEASE_MS


def update_screen_active(params: Params, ui_running: bool) -> bool:
  stamp = params.get(SCREEN_KEY)
  if not ui_running:
    if stamp is not None:
      params.remove(SCREEN_KEY)
    return False
  # A live screen permits checking and staging onroad. Apply has its own fresh vehicle checks.
  return recent(stamp, monotonic_ms())


class UpdateScreenLease:
  def __init__(self, params: Params):
    self.params = params
    self.last_write: int | None = None

  def update(self, visible: bool, now: int) -> None:
    if visible:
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
  try:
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
  finally:
    # The UI uses the request to show progress until rejection or DoReboot.
    params.remove(APPLY_KEY)
