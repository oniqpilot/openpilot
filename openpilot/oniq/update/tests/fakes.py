"""Test doubles: a SubMaster with real cereal messages and controllable stamps, and a git repo with a staged build."""
import subprocess
import time
from pathlib import Path

from openpilot.cereal import log, messaging
from openpilot.oniq.update.policy import ONIQ_CHANNEL


def boot_ns() -> int:
  return time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


class FakeSM:
  """deviceState, pandaStates and carState as cereal readers, with logMonoTime/valid/seen like SubMaster."""

  def __init__(self, *, started=False, network="wifi", metered=False, ignition: bool | None = False, gear="park",
               speed=0.0, car_state=True, car_valid=True, panda_type="tres", panda_age_s=0.0, car_age_s=0.0):
    ds = messaging.new_message("deviceState")
    ds.deviceState.started = started
    ds.deviceState.networkType = network
    ds.deviceState.networkMetered = metered
    self.data = {"deviceState": ds.deviceState}
    self.logMonoTime = {"deviceState": time.monotonic_ns(), "pandaStates": 0, "carState": 0}
    self.valid = {"deviceState": True, "pandaStates": True, "carState": car_valid}
    self.seen = {"deviceState": True, "pandaStates": ignition is not None, "carState": car_state}
    ps = messaging.new_message("pandaStates", 1 if ignition is not None else 0)
    if ignition is not None:
      ps.pandaStates[0].pandaType = panda_type
      ps.pandaStates[0].ignitionLine = ignition
      self.logMonoTime["pandaStates"] = boot_ns() - int(panda_age_s * 1e9)
    self.data["pandaStates"] = ps.pandaStates
    cs = messaging.new_message("carState")
    cs.carState.gearShifter = gear
    cs.carState.vEgo = speed
    self.data["carState"] = cs.carState
    cs.carState.vEgoRaw = speed
    cs.carState.standstill = speed == 0.0
    cs.carState.canValid = car_valid
    for name in ("carControl", "selfdriveState", "carParams"):
      msg = messaging.new_message(name, valid=True)
      self.data[name] = getattr(msg, name)
      self.logMonoTime[name] = time.monotonic_ns()
      self.valid[name] = True
      self.seen[name] = True
    self.data["carParams"].brand = "hyundai"
    self.data["carParams"].carFingerprint = "HYUNDAI_IONIQ_9"
    if ignition is not None:
      ps.pandaStates[0].harnessStatus = "normal"
      ps.pandaStates[0].voltage = 13800

    if car_state:
      self.logMonoTime["carState"] = time.monotonic_ns() - int(car_age_s * 1e9)

  def __getitem__(self, key):
    return self.data[key]

  def update(self, timeout=0):
    pass


def git(repo: Path, *args: str) -> str:
  return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def make_repo(path: Path, branch: str = ONIQ_CHANNEL, files: dict[str, str] | None = None) -> str:
  """A one-commit repo on `branch`; returns its HEAD."""
  path.mkdir(parents=True, exist_ok=True)
  git(path, "init", "-q", "-b", branch)
  git(path, "config", "user.email", "t@example.com")
  git(path, "config", "user.name", "t")
  for name, text in (files or {"README": "x"}).items():
    (path / name).parent.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text)
  git(path, "add", "-A")
  git(path, "commit", "-q", "-m", "c")
  return git(path, "rev-parse", "HEAD")


__all__ = ["FakeSM", "boot_ns", "git", "log", "make_repo"]
