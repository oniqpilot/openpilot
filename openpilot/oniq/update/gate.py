"""The manager's side of the update stack: when updated runs, the stale state it leaves, and 재부팅해서 적용.

Ported from the 12.16 release line (system/manager/manager.py and process_config.enable_updated). Stock v1.0 ran updated
only offroad (deviceState.started false). Here it runs:
- offroad with fresh ignition-off evidence and no fresh sample saying the car is out of Park, or
- with the update screen open (its lease, renewed by the UI), so the user's 지금 확인 / 받기 work in Park, or
- in Park with the ignition on, in automatic mode on unmetered Wi-Fi (a download in the garage).
An automatic download (OniqAutoFetch) is not kept alive by the screen: leaving Park stops it.

Every hook is fail-safe: an exception is logged and updated does not run, no reboot is requested, and the manager loop
goes on (stock processes never depend on this file).
"""
import time

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.parked import (APPLY_KEY, AUTO_FETCH_KEY, SCREEN_KEY, accept_apply, clear_stale_updater_state, offroad_source_ready,
                                          offroad_update_allowed, screen_params, unmetered_network, update_allowed,
                                          update_park_status, update_screen_active)
from openpilot.oniq.update.policy import parked_auto_fetch, resolve_pick
from openpilot.oniq.update.staged_record import consume_approval, git_out, installable_record, overlay_fresh

SERVICES = ("deviceState", "pandaStates", "carState")  # the manager's SubMaster needs these (carState added)
REBOOT_WITNESSES = ("pandad", "card")  # publish pandaStates and carState: kept running until the last vehicle check
CONFIRM_TIMEOUT_S = 2.0  # for a fresh sample after the other processes stopped


def enable_updated(started: bool, *, screen_active: bool = False, parked_status: bool | None = None,
                   offroad_source_ok: bool = False, parked_auto: bool = False, auto_fetching: bool = False) -> bool:
  """parked_auto: policy.parked_auto_fetch; with a fresh Park verdict, updated also runs with the ignition on.
  auto_fetching: updated's automatic download is in progress; the update screen does not keep that one alive."""
  if auto_fetching:
    screen_active = False
  parked_on = parked_auto and parked_status is True
  return screen_active or parked_on or offroad_update_allowed(started, parked_status, offroad_source_ok)


class UpdatedGate:
  """One per manager. tick() decides once per loop; should_run() is updated's process_config predicate."""

  def __init__(self):
    self.run_updated = False  # nothing decided yet: the manager's first ensure_running does not start updated
    self._screen: Params | None = None
    self.applied: tuple[str, str] | None = None  # the build whose apply set DoReboot
    self._sm = None

  def init(self) -> None:
    """Manager start: a lease left in shm by an earlier UI never counts."""
    try:
      self._screen = screen_params()
      self._screen.remove(SCREEN_KEY)
    except Exception:
      cloudlog.exception("oniq update: cannot reach the update screen lease")
      self._screen = None

  def tick(self, sm, params: Params, ui_alive: bool) -> None:
    try:
      if self._screen is None:
        self.init()
      started = sm["deviceState"].started
      parked_status = update_park_status(sm, params)
      screen = self._screen is not None and update_screen_active(self._screen, ui_alive)
      self.run_updated = enable_updated(started, screen_active=screen, parked_status=parked_status,
                                        offroad_source_ok=offroad_source_ready(sm),
                                        parked_auto=parked_auto_fetch(params.get_bool("OniqUpdateAuto"),
                                                                      unmetered_network(sm["deviceState"])),
                                        auto_fetching=params.get_bool(AUTO_FETCH_KEY))
    except Exception:
      cloudlog.exception("oniq update: updated gate failed, not running updated")
      self.run_updated = False

  def should_run(self, started, params, CP) -> bool:
    return self.run_updated

  @staticmethod
  def after_ensure(params: Params, updater_alive: bool) -> None:
    try:
      clear_stale_updater_state(params, updater_alive)
    except Exception:
      cloudlog.exception("oniq update: cannot clear the updater state")

  def apply(self, sm, params: Params, finalized: str) -> bool:
    """재부팅해서 적용: DoReboot only for a fresh request, the build staged now, and the car parked or off (checked
    before and after the approval). Returns whether DoReboot was set; confirm_reboot() checks once more after cleanup."""
    try:
      request = params.get(APPLY_KEY)

      def allowed_now() -> bool:
        sm.update(0)
        return update_allowed(sm, params)

      def staged_now() -> dict | None:
        record = installable_record(finalized, resolve_pick(), head=lambda: git_out(finalized, "rev-parse", "HEAD", timeout=1))
        return record if record is not None and overlay_fresh(BASEDIR) else None

      if not accept_apply(params, allowed_now, finalized, staged_now):
        return False
      self.applied, self._sm = (request["branch"], request["commit"]), sm
      return True
    except Exception:
      cloudlog.exception("oniq update: apply request failed, no reboot")
      return False

  def reboot_witnesses(self, params: Params) -> tuple[str, ...]:
    """The processes the manager's cleanup keeps for confirm_reboot (an update reboot only, not uninstall/shutdown)."""
    try:
      if self.applied is not None and not params.get_bool("DoUninstall") and not params.get_bool("DoShutdown"):
        return REBOOT_WITNESSES
    except Exception:
      cloudlog.exception("oniq update: cannot read the exit reason")
    return ()

  def confirm_reboot(self, params: Params, finalized: str) -> bool:
    """Right before HARDWARE.reboot(), after cleanup (which can take seconds): an update reboot goes ahead only on a
    fresh sample saying parked or off. Otherwise the approval is withdrawn (the launcher will not install that build) and
    DoReboot is cleared; the caller restarts the manager instead. A reboot that is not an update apply is stock's."""
    if self.applied is None:
      return True
    try:
      deadline = time.monotonic() + CONFIRM_TIMEOUT_S
      while time.monotonic() < deadline:
        self._sm.update(100)
        if update_allowed(self._sm, params):
          return True
    except Exception:
      cloudlog.exception("oniq update: last vehicle check failed")
    cloudlog.warning("oniq update: the car is not parked or off any more, no reboot")
    for withdraw in (lambda: consume_approval(finalized, *self.applied), lambda: params.remove("DoReboot")):
      try:
        withdraw()
      except Exception:
        cloudlog.exception("oniq update: cannot withdraw the reboot")
    self.applied = None
    return False


manager_gate = UpdatedGate()
