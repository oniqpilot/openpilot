"""When update operations may run: the vehicle gate, the update screen's short lease and the one-shot apply request.

Ported from the 12.16 release line (selfdrive/hioniq/parked_update.py). Rules (PM, 2026-12-18): nothing reboots while
driving; an install needs the user's tap, confirmed offroad (fresh ignition-off) or in Park at standstill, and the manager
checks the vehicle again around its approval.
"""
import os
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.policy import resolve_pick
from openpilot.oniq.update.staged_record import MARKER, approve, consume_approval, git_out, installable_record, overlay_fresh, read_record
from openpilot.oniq.update.vehicle import (car_is_unrecognized, car_state_fresh, car_state_park_status, ignition_status,
                                          unrecognized_at_standstill, unrecognized_speed_allows_access)

SCREEN_KEY = "OniqUpdateScreen"
APPLY_KEY = "OniqUpdateApplyRequest"
AUTO_FETCH_KEY = "OniqAutoFetch"
LEASE_MS = 2000
RENEW_MS = 500
UPDATER_IDLE = "idle"
UNMETERED_TYPES = ("wifi", "ethernet")


def ignition_is_off(sm) -> bool:
  return ignition_status(sm) is False


def offroad_source_ready(sm) -> bool:
  """Fresh ignition-off evidence. NOBOARD deliberately lacks both publishers; a source seen once ends that exception."""
  if os.getenv("NOBOARD") is not None and not (sm.seen["pandaStates"] or sm.seen["carState"]):
    return True
  return ignition_is_off(sm)


def offroad_update_allowed(started: bool, parked_status: bool | None, offroad_source_ok: bool) -> bool:
  return not started and parked_status is not False and offroad_source_ok


def unmetered_network(device_state) -> bool:
  """Wi-Fi or ethernet that NetworkManager does not mark metered (a phone hotspot usually is); never cellular."""
  return str(device_state.networkType) in UNMETERED_TYPES and not device_state.networkMetered


def clear_stale_updater_state(params: Params, updater_alive: bool) -> None:
  """updated resets UpdaterState only at its own start and after a pass. Stopped mid-download (the car left Park, the
  update screen closed), it would leave 「받는 중…」 on screen until it ran again."""
  if updater_alive:
    return
  if params.get("UpdaterState") not in (None, UPDATER_IDLE):
    params.put("UpdaterState", UPDATER_IDLE, block=True)
  if params.get_bool(AUTO_FETCH_KEY):  # its flag too, or the screen could never keep updated alive again
    params.remove(AUTO_FETCH_KEY)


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
    now = time.monotonic_ns()
    if ignition_is_off(sm):  # key off (also a thermal stop): a missing carState is normal, a fresh one must be still
      return unrecognized_speed_allows_access(sm, now)
    # Ignition on or unknown: only a fresh standstill sample. Stale, missing or invalid carState fails closed.
    return sm["deviceState"].started and unrecognized_at_standstill(sm, now)
  return car_state_park_status(sm)


def update_allowed(sm, params: Params) -> bool:
  """Parked now (fresh carState in P at standstill), or offroad with fresh ignition-off evidence."""
  parked_status = update_park_status(sm, params)
  return parked_status is True or offroad_update_allowed(sm["deviceState"].started, parked_status, offroad_source_ready(sm))


SCREEN_PARAMS_DIR: str | None = None  # tests point this at a temporary directory


def screen_params() -> Params:
  """The lease lives in shm (tmpfs): it never survives a reboot. /dev/shm/params on the device."""
  if SCREEN_PARAMS_DIR is not None:
    return Params(SCREEN_PARAMS_DIR)
  from openpilot.common.hardware.hw import Paths
  return Params(os.path.join(Paths.shm_path(), "params"))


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
  """Renewed every RENEW_MS while the update screen is visible; the manager honours it for LEASE_MS."""

  def __init__(self, params: Params):
    self.params = params
    self.last_write: int | None = None

  def update(self, visible: bool, now: int) -> None:
    if visible:
      if self.last_write is None or now - self.last_write >= RENEW_MS:
        self.params.put(SCREEN_KEY, now, block=True)
        self.last_write = now
    elif self.last_write is not None:
      self.params.remove(SCREEN_KEY)
      self.last_write = None


def accept_apply(params: Params, allowed: Callable[[], bool], finalized: str, check: Callable[[], dict | None]) -> bool:
  identity = approve_apply_request(params, params.get(APPLY_KEY), allowed, finalized, check)
  return identity is not None and set_reboot_request(params, finalized, identity)


def approve_apply_request(params: Params, request: object, allowed: Callable[[], bool], finalized: str,
                          check: Callable[[], dict | None]) -> tuple[str, str] | None:
  """Approve one request snapshot, then verify it is consumed before returning its identity."""
  if request is None:
    return None
  identity: tuple[str, str] | None = None
  approval_written = False
  try:
    if not isinstance(request, dict) or not recent(request.get("time"), monotonic_ms()) or not allowed():
      return None
    record = check()
    if record is None or (request.get("branch"), request.get("commit")) != (record["branch"], record["commit"]):
      return None
    branch, commit = record["branch"], record["commit"]
    identity = branch, commit
    if not allowed():
      return None
    try:
      approve(finalized, branch, commit)
      approval_written = True
    except OSError:
      consume_approval(finalized, branch, commit)
      cloudlog.exception("oniq update: failed to record the update approval")
      return None
    current = read_record(finalized)
    if (not Path(finalized, MARKER).is_file() or current is None
        or (current["branch"], current["commit"]) != identity or not allowed()):
      consume_approval(finalized, branch, commit)
      return None
    return identity
  except Exception:
    if approval_written and identity is not None:
      consume_approval(finalized, *identity)
    raise
  finally:
    try:
      params.remove(APPLY_KEY)
      if params.get(APPLY_KEY) is not None:
        raise OSError("update request remained after consumption")
    except Exception:
      if identity is not None:
        consume_approval(finalized, *identity)
      raise


def set_reboot_request(params: Params, finalized: str, identity: tuple[str, str]) -> bool:
  try:
    params.put_bool("DoReboot", True, block=True)
    if not params.get_bool("DoReboot"):
      raise OSError("reboot request was not persisted")
  except Exception:
    cloudlog.exception("oniq update: cannot request the reboot, withdrawing the approval")
    consume_approval(finalized, *identity)
    return False
  return True


def staged_now(finalized: str) -> dict | None:
  """The staged build the launcher would install now: its record (the channel, the staged HEAD) and a fresh overlay."""
  record = installable_record(finalized, resolve_pick(), head=lambda: git_out(finalized, "rev-parse", "HEAD", timeout=1))
  return record if record is not None and overlay_fresh(BASEDIR) else None


def request_apply(params: Params, finalized: str | None = None) -> bool:
  """Stock's large-screen Install and Reboot and Update: the same request as 재부팅해서 적용, for the build staged now.
  The manager approves exactly that build, checks the car (parked or off) and only then reboots."""
  try:
    if finalized is None:
      from openpilot.system.updated import updated  # read at call time: the finalized overlay updated writes
      finalized = updated.FINALIZED
    record = staged_now(finalized)
    if record is None:
      return False
    params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": record["branch"], "commit": record["commit"]}, block=True)
    return True
  except Exception:
    cloudlog.exception("oniq update: cannot request the install")
    return False
