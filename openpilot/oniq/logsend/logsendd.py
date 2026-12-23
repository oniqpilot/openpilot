"""Says when the hotspot log upload (qlogs only) may run, and starts it.

Only with Params OniqHotspotLogs (default off). Switched off during a drive, this process stays up and only withholds the
lease (process.py says why). The upload itself is the lab's comma_hotspot_upload.py in
/data/oniqpilot-nas (openpilot-lab tools/replay): it needs its own Python libraries and knows nothing of cereal. This
process gives it the one thing it cannot read, a fresh Park or ignition-off verdict, as a lease in /dev/shm. The upload
checks the lease before every block and stops within LEASE_MAX_AGE (2 s) even if this process is gone. Publishes nothing.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.vehicle import car_state_park_status, ignition_status

PERIOD_S = 0.5
NEXT_PASS_S = 60.0
KILL_AFTER_S = 2.0
AFTER_OFF_S = 600.0  # how long after the ignition went off logs may still go; the rest waits for home
LEASE = Path("/dev/shm/oniq-log-lease")
FOLDER = Path("/data/oniqpilot-nas")
UPLOADER = "comma_hotspot_upload.py"


def parked_or_off(sm) -> str | None:
  """'P' in Park at standstill with the car on, 'O' with the ignition off, None for anything else or stale."""
  if not sm.alive["deviceState"]:
    return None
  park = car_state_park_status(sm)
  if sm["deviceState"].started:
    return "P" if park is True else None
  return "O" if ignition_status(sm) is False and park is not False else None


class AfterOff:
  """Limits 'O' to AFTER_OFF_S after this process last saw the car on: none if the car was off when it started."""

  def __init__(self):
    self.until = 0.0

  def update(self, started: bool, state: str | None, now: float) -> str | None:
    if started:
      self.until = now + AFTER_OFF_S
    return state if state != "O" or now < self.until else None


class Lease:
  def __init__(self, path: Path = LEASE):
    self.path = path

  def set(self, state: str | None) -> None:
    if state is None:
      self.path.unlink(missing_ok=True)
      return
    pending = self.path.with_suffix(".tmp")
    pending.write_text(f"{state} {time.monotonic_ns()}\n")
    os.replace(pending, self.path)


class Upload:
  """At most one upload process, only while the lease is held; a new pass NEXT_PASS_S after the last one ended."""

  def __init__(self, folder: Path = FOLDER, python: str = "/usr/bin/python3"):
    self.folder, self.python = folder, python
    self.proc: subprocess.Popen | None = None
    self.next_at = 0.0
    self.stopping_since: float | None = None

  def update(self, allowed: bool, now: float) -> None:
    if self.proc is not None:
      if self.proc.poll() is not None:
        self.proc, self.stopping_since, self.next_at = None, None, now + NEXT_PASS_S
      elif not allowed:
        self._stop(now)
      return
    if allowed and now >= self.next_at and (self.folder / "hotspot.json").is_file() and (self.folder / UPLOADER).is_file():
      self.next_at = now + NEXT_PASS_S  # also when the start itself fails
      env = {key: os.environ[key] for key in ("PATH", "HOME", "USER") if key in os.environ}  # not the manager's PYTHONPATH
      self.proc = subprocess.Popen(["nice", "-n", "19", self.python, UPLOADER, "run"], cwd=self.folder, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)

  def _stop(self, now: float) -> None:
    assert self.proc is not None
    if self.stopping_since is None:
      self.stopping_since = now
      self.proc.send_signal(signal.SIGTERM)
    elif now - self.stopping_since >= KILL_AFTER_S:
      self.proc.kill()


def main() -> None:
  sm = messaging.SubMaster(["deviceState", "carState", "pandaStates"])
  params = Params()
  lease, after_off, upload = Lease(), AfterOff(), Upload()
  try:
    while True:
      sm.update(0)
      try:
        now = time.monotonic()
        state = after_off.update(sm.alive["deviceState"] and sm["deviceState"].started, parked_or_off(sm), now)
        if not params.get_bool("OniqHotspotLogs"):
          state = None
        lease.set(state)
        upload.update(state is not None, now)
      except OSError:
        cloudlog.exception("logsendd: pass skipped")
      time.sleep(PERIOD_S)
  finally:
    lease.set(None)
    upload.update(False, time.monotonic())


if __name__ == "__main__":
  main()
