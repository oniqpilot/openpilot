"""How the manager runs lanecenterd: as a process openpilot never depends on.

A stock managed process that should run but is not running makes selfdrived raise processNotRunning (no entry, and a
soft disable while engaged; selfdrived.py, `not p.running and p.shouldBeRunning`), and the manager never restarts it
(ManagerProcess.start returns while proc is set). Neither may follow from a diagnostics log dying, however it dies
(an exception, SIGKILL, the OOM killer). So an OptionalProcess
  - never reports shouldBeRunning in managerState: running still says whether it is alive, but nothing requires it,
  - restarts itself RESTART_AFTER_S after the manager's loop finds it dead, so a crash loop costs one start per period.
"""
import time

from openpilot.common.swaglog import cloudlog
from openpilot.system.manager.process import PythonProcess


class OptionalProcess(PythonProcess):
  RESTART_AFTER_S = 10.0

  def __init__(self, name, module, should_run, enabled=True):
    super().__init__(name, module, should_run, enabled)
    self.dead_since: float | None = None
    self.restarts = 0

  def start(self) -> None:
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
    return super().stop(retry, block, sig)

  def get_process_state_msg(self):
    state = super().get_process_state_msg()
    state.shouldBeRunning = False  # optional: never required, so never processNotRunning
    return state
