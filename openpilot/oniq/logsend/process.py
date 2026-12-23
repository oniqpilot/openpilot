"""When the manager runs logsendd.

Every start registers a reader on carState, deviceState and pandaStates. A queue has 25 places and gets them back only when
its publisher starts again; one reader too many evicts every reader, the driving processes included. So a drive holds at most
one start of logsendd: the switch, once the process is up, only gates the upload (logsendd.py), and a crash is not made good
before the car is off."""
from openpilot.oniq.lanecenter.process import OptionalProcess


class LogsendProcess(OptionalProcess):
  def __init__(self):
    super().__init__("logsendd", "openpilot.oniq.logsend.logsendd", self._should_run)
    self._spent = False  # this drive has had its logsendd

  def _should_run(self, started, params, CP) -> bool:
    wanted = params.get_bool("OniqHotspotLogs")
    if not started:
      self._spent = False
      return wanted
    if self.proc is not None and self.proc.exitcode is None and not self.shutting_down:
      self._spent = True
      return True
    if self._spent or not wanted:
      return False
    self._spent = True
    return True
