"""How the manager runs lanecenterd: as a process openpilot never depends on.

A stock managed process that should run but is not running makes selfdrived raise processNotRunning (no entry, and a
soft disable while engaged; selfdrived.py, `not p.running and p.shouldBeRunning`), and the manager never restarts it
(ManagerProcess.start returns while proc is set). Neither may follow from a diagnostics log dying, however it dies
(an exception, SIGKILL, the OOM killer). So an OptionalProcess
  - never reports shouldBeRunning in managerState: running still says whether it is alive, but nothing requires it,
  - restarts itself RESTART_AFTER_S after the manager's loop finds it dead, so a crash loop costs one start per period,
  - never raises into the manager: the manager loop calls start/stop, and an exception there (a fork failing with
    EAGAIN, say) would end manager_thread and take every driving process down in manager_cleanup. A failed start
    is logged and retried after RESTART_AFTER_S.
"""
import time

from openpilot.common.swaglog import cloudlog
from openpilot.system.manager.process import PythonProcess


class OptionalProcess(PythonProcess):
  RESTART_AFTER_S = 10.0

  def __init__(self, name, module, should_run, enabled=True):
    super().__init__(name, module, should_run, enabled)
    self.dead_since: float | None = None
    self.retry_after = 0.0  # monotonic time before which a failed start is not retried
    self.restarts = 0

  def start(self) -> None:
    try:
      self._start()
    except Exception:
      cloudlog.exception(f"{self.name}: start failed; optional, retrying in {self.RESTART_AFTER_S:.0f} s")
      self.proc, self.shutting_down = None, False  # a Process that never started cannot be joined or signalled
      self.retry_after = time.monotonic() + self.RESTART_AFTER_S

  def _start(self) -> None:
    if self.proc is None and time.monotonic() < self.retry_after:
      return
    proc = self.proc
    if proc is not None and proc.exitcode is not None and not self.shutting_down:
      now = time.monotonic()
      if self.dead_since is None:
        self.dead_since = now
        cloudlog.warning(f"{self.name} exited with {proc.exitcode}; optional, restarting in {self.RESTART_AFTER_S:.0f} s")
      if now - self.dead_since < self.RESTART_AFTER_S:
        return
      proc.join()
      self.proc, self.dead_since = None, None
      self.restarts += 1
    super().start()

  def stop(self, retry: bool = True, block: bool = True, sig=None):
    self.dead_since = None
    try:
      return super().stop(retry, block, sig)
    except Exception:
      cloudlog.exception(f"{self.name}: stop failed")
      return None

  def get_process_state_msg(self):
    state = super().get_process_state_msg()
    state.shouldBeRunning = False  # optional: never required, so never processNotRunning
    return state
