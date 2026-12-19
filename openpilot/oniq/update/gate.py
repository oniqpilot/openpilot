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
import threading
import time

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.parked import (APPLY_KEY, AUTO_FETCH_KEY, SCREEN_KEY, approve_apply_request, set_reboot_request,
                                          clear_stale_updater_state, offroad_source_ready,
                                          offroad_update_allowed, screen_params, unmetered_network, update_allowed,
                                          staged_now, update_park_status, update_screen_active)
from openpilot.oniq.update.policy import parked_auto_fetch
from openpilot.oniq.update.vehicle import native_park_allowed
from openpilot.oniq.update.staged_record import consume_approval

PARK_REBOOT_INTERLOCK = 2
SERVICES = ("deviceState", "pandaStates", "carState", "carControl", "selfdriveState")  # reuse the manager subscriptions, no second reader
REBOOT_WITNESSES = ("pandad", "card", "controlsd", "selfdrived", "hardwared")  # keep both vehicle and disabled-control evidence live through final check
CONFIRM_TIMEOUT_S = 2.0  # compatibility constant; the final check no longer retries after a veto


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
    self._park_apply = False
    self._veto = threading.Event()
    self._stop_observer = threading.Event()
    self._observer: threading.Thread | None = None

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
      started_mode: list[bool] = []

      def allowed_now() -> bool:
        sm.update(0)
        started = bool(sm["deviceState"].started)
        if started_mode and started != started_mode[0]:
          return False
        if not started_mode:
          started_mode.append(started)
        return native_park_allowed(sm) if started else update_allowed(sm, params)

      approved = approve_apply_request(params, request, allowed_now, finalized, lambda: staged_now(finalized))
      if approved is None:
        return False
      self.applied, self._sm = approved, sm
      self._park_apply = started_mode[0]
      self._veto.clear()
      self._stop_observer.clear()
      if not set_reboot_request(params, finalized, approved):
        self.withdraw_reboot(params, finalized)
        return False
      return True
    except Exception:
      self._veto.set()
      if self.applied is not None:
        self.withdraw_reboot(params, finalized)
      cloudlog.exception("oniq update: apply request failed, no reboot")
      return False

  def reboot_witnesses(self, params: Params) -> tuple[str, ...]:
    """The processes the manager's cleanup keeps for confirm_reboot (an update reboot only, not uninstall/shutdown)."""
    try:
      if self.applied is not None and not params.get_bool("DoUninstall") and not params.get_bool("DoShutdown"):
        if self._park_apply and self._observer is None:
          self._observer_started_ns = time.monotonic_ns()
          self._observer = threading.Thread(target=self._observe_park, name="update-park", daemon=True)
          try:
            self._observer.start()
          except Exception:
            self._observer = None
            raise
        return REBOOT_WITNESSES if self._park_apply else ("pandad", "card")
    except Exception:
      self._veto.set()
      cloudlog.exception("oniq update: cannot preserve reboot witnesses, reboot vetoed")
    return ()

  def confirm_reboot(self, params: Params, finalized: str) -> bool:
    """Right before HARDWARE.reboot(), after cleanup (which can take seconds): an update reboot goes ahead only on a
    fresh sample saying parked or off. Otherwise the approval is withdrawn (the launcher will not install that build) and
    DoReboot is cleared; the caller restarts the manager instead. A reboot that is not an update apply is stock's."""
    if self.applied is None:
      return not self._veto.is_set()
    self._stop_observer.set()
    if self._observer is not None:
      self._observer.join(timeout=1.0)
      if self._observer.is_alive():
        self._veto.set()
      self._observer = None
    try:
      if not self._veto.is_set() and self._sm is not None:
        self._sm.update(100)
        allowed = (native_park_allowed(self._sm) if self._park_apply else
                   not self._sm["deviceState"].started and update_allowed(self._sm, params))
        if allowed:
          return True
    except Exception:
      cloudlog.exception("oniq update: last vehicle check failed")
    cloudlog.warning("oniq update: the car is not parked or off any more, no reboot")
    self.withdraw_reboot(params, finalized)
    return False

  def _observe_park(self) -> None:
    """Own the manager's existing SubMaster during cleanup, latching any loss of P."""
    try:
      sm = self._sm
      if sm is None:
        self._veto.set()
        return
      previous_ns = self._observer_started_ns
      previous_stamps = dict(sm.logMonoTime)
      while not self._stop_observer.is_set():
        sm.update(0)
        now_ns = time.monotonic_ns()
        regressed = any(sm.logMonoTime.get(k, 0) < v for k, v in previous_stamps.items())
        if now_ns < previous_ns or now_ns - previous_ns > 200_000_000 or regressed or not native_park_allowed(sm):
          self._veto.set()
          return
        previous_ns, previous_stamps = now_ns, dict(sm.logMonoTime)
        self._stop_observer.wait(0.05)
    except Exception:
      self._veto.set()
      cloudlog.exception("oniq update: Park witness failed during cleanup")

  def withdraw_reboot(self, params: Params, finalized: str) -> None:
    self._veto.set()
    self._stop_observer.set()
    applied = self.applied
    if applied is None:
      return
    for withdraw in (lambda: consume_approval(finalized, *applied), lambda: params.remove("DoReboot")):
      try:
        withdraw()
      except Exception:
        cloudlog.exception("oniq update: cannot withdraw the reboot")
    self.applied = None


manager_gate = UpdatedGate()
