"""The hotspot log lease, the upload process and the settings card's text."""
import json
import re
import sys
import time
from types import SimpleNamespace

import pytest

from openpilot.common.params import Params
from openpilot.oniq.lanecenter.process import OptionalProcess
from openpilot.oniq.logsend import logsendd
from openpilot.oniq.logsend.process import LogsendProcess
from openpilot.oniq.logsend.ui import usage_text
from openpilot.system.manager import process as manager_process
from openpilot.system.manager.process_config import managed_processes


class SM:
  """The latest sample of each service, `age` seconds old."""

  def __init__(self, started=True, gear="park", speed=0.0, ignition=True, car_age=0.0, panda_age=0.0, device_alive=True, car_valid=True):
    boot = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
    self.alive = {"deviceState": device_alive}
    self.valid = {"carState": car_valid, "pandaStates": True}
    self.logMonoTime = {"carState": time.monotonic_ns() - int(car_age * 1e9), "pandaStates": boot - int(panda_age * 1e9)}
    self.data = {"deviceState": SimpleNamespace(started=started),
                 "carState": SimpleNamespace(vEgo=speed, gearShifter=gear),
                 "pandaStates": [SimpleNamespace(pandaType="tres", ignitionLine=ignition, ignitionCan=False)]}

  def __getitem__(self, name):
    return self.data[name]


@pytest.mark.parametrize("sample, state", [
  ({}, "P"),
  ({"gear": "drive"}, None),
  ({"gear": "drive", "speed": 20.0}, None),
  ({"speed": 0.3}, None),
  ({"car_age": 1.0}, None),
  ({"car_valid": False}, None),
  ({"device_alive": False}, None),
  ({"started": False, "ignition": False, "car_age": 60.0}, "O"),
  ({"started": False, "ignition": True, "car_age": 60.0}, None),  # just turned on, deviceState still behind
  ({"started": False, "ignition": False, "panda_age": 60.0, "car_age": 60.0}, None),
  ({"started": False, "ignition": False, "gear": "drive"}, None),
])
def test_lease_only_in_park_or_with_the_ignition_off(sample, state):
  assert logsendd.parked_or_off(SM(**sample)) == state


def test_off_only_counts_for_a_while_after_a_seen_ignition_off():
  after = logsendd.AfterOff()
  assert after.update(False, "O", 0.0) is None  # the car was already off when this started
  assert after.update(True, "P", 10.0) == "P"
  assert after.update(True, None, 11.0) is None
  assert after.update(False, None, 12.0) is None
  assert after.update(False, None, 9000.0) is None  # nothing heard for hours is not an ignition-off
  assert after.update(False, "O", 12.0) == "O"
  assert after.update(False, "O", 12.0 + logsendd.AFTER_OFF_S) is None
  assert after.update(True, "P", 5000.0) == "P"
  assert after.update(False, "O", 5001.0) == "O"
  assert after.update(True, "P", 6000.0) == "P"
  assert after.update(False, "O", 6001.0 + logsendd.AFTER_OFF_S) is None  # stalled while the car was turned off


def test_lease_file(tmp_path):
  lease = logsendd.Lease(tmp_path / "lease")
  lease.set("P")
  found = re.fullmatch(r"P (\d+)\n", (tmp_path / "lease").read_text())
  assert found and 0 <= time.monotonic_ns() - int(found[1]) < 1e9
  lease.set(None)
  lease.set(None)
  assert list(tmp_path.iterdir()) == []


def upload(tmp_path, script):
  (tmp_path / logsendd.UPLOADER).write_text(script)
  (tmp_path / "hotspot.json").write_text("{}")
  return logsendd.Upload(tmp_path, sys.executable)


def test_upload_runs_once_a_minute_while_allowed(tmp_path):
  up = upload(tmp_path, "import os, sys; open('ran', 'a').write(sys.argv[1] + str('PYTHONPATH' in os.environ))")
  up.update(False, 100.0)
  assert up.proc is None
  up.update(True, 100.0)
  assert up.proc.wait(10) == 0
  up.update(True, 101.0)
  up.update(True, 102.0)
  assert up.proc is None and (tmp_path / "ran").read_text() == "runFalse"
  up.update(True, 101.0 + logsendd.NEXT_PASS_S)
  assert up.proc is not None
  up.proc.wait(10)


def test_leaving_park_ends_a_deaf_upload(tmp_path):
  up = upload(tmp_path, "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open('up', 'w').close(); time.sleep(60)")
  up.update(True, 0.0)
  deadline = time.monotonic() + 10
  while not (tmp_path / "up").exists() and time.monotonic() < deadline:
    time.sleep(0.02)
  up.update(False, 1.0)
  up.update(False, 1.0 + logsendd.KILL_AFTER_S)
  assert up.proc.wait(5) == -9


def test_nothing_starts_before_the_install(tmp_path):
  up = logsendd.Upload(tmp_path, sys.executable)
  up.update(True, 0.0)
  assert up.proc is None


def test_the_manager_no_longer_has_it():
  """Its setting is gone (user decision 2026-12-25): a value still stored starts nothing."""
  assert "logsendd" not in managed_processes


def test_off_by_default_and_never_required(tmp_path):
  params = Params(str(tmp_path))
  process = LogsendProcess()
  assert isinstance(process, OptionalProcess)
  assert params.get_default_value("OniqHotspotLogs") is False
  assert not process.should_run(True, params, None)
  params.put_bool("OniqHotspotLogs", True, block=True)
  assert process.should_run(False, params, None)


class Drive:
  """The manager's loop around the real logsendd entry; a start is counted instead of forked."""

  def __init__(self, tmp_path, monkeypatch):
    self.params, self.starts, self.now = Params(str(tmp_path)), 0, 1000.0
    self.process = LogsendProcess()
    monkeypatch.setattr(manager_process, "Process", self.fork)
    monkeypatch.setattr(time, "monotonic", lambda: self.now)
    monkeypatch.setattr(self.process, "signal", lambda sig: setattr(self.process.proc, "exitcode", -sig))
    self.tick(started=False)

  def fork(self, **kwargs):
    self.starts += 1
    return SimpleNamespace(start=lambda: None, join=lambda: None, exitcode=None, pid=1)

  def tick(self, on=None, started=True):
    if on is not None:
      self.params.put_bool("OniqHotspotLogs", on, block=True)
    for _ in range(30):  # 15 s: past OptionalProcess.RESTART_AFTER_S
      self.now += 0.5
      manager_process.ensure_running([self.process], started, self.params, None)

  @property
  def running(self):
    return self.process.proc is not None and self.process.proc.exitcode is None


@pytest.fixture
def drive(tmp_path, monkeypatch):
  drive = Drive(tmp_path, monkeypatch)
  yield drive
  drive.tick(on=False, started=False)
  assert not drive.running


def test_the_switch_and_crashes_start_it_at_most_once_a_drive(drive):
  drive.tick()
  assert drive.starts == 0  # off, the default: nothing
  for on in (True, False) * 30:
    drive.tick(on=on)
    assert drive.running and drive.starts == 1
  drive.process.proc.exitcode = -9
  for on in (True, False) * 30:
    drive.tick(on=on)
    assert not drive.running and drive.starts == 1
  drive.tick(on=True, started=False)
  assert drive.running and drive.starts == 2


def test_one_already_up_when_the_car_starts_is_the_one_of_that_drive(drive):
  drive.tick(on=True, started=False)
  drive.tick()
  assert drive.running and drive.starts == 1
  drive.process.proc.exitcode = 1
  drive.tick()
  assert not drive.running and drive.starts == 1
  drive.tick(started=False)
  assert drive.starts == 2  # offroad a crash is made good, and the switch really stops it
  drive.tick(on=False, started=False)
  assert not drive.running


@pytest.mark.parametrize("on, starts", [(False, 1), (True, 2)])
def test_one_still_ending_when_the_car_starts(drive, monkeypatch, on, starts):
  drive.tick(on=True, started=False)
  ending = drive.process.proc

  class Ending(SimpleNamespace):
    """Told to stop, gone only a few looks later."""
    looks = 0

    @property
    def exitcode(self):
      self.looks += 1
      return None if self.looks < 5 else -2
  monkeypatch.setattr(drive.process, "signal", lambda sig: setattr(drive.process, "proc", Ending(join=ending.join, pid=1)))
  drive.params.put_bool("OniqHotspotLogs", False, block=True)
  manager_process.ensure_running([drive.process], False, drive.params, None)
  assert drive.process.shutting_down
  monkeypatch.undo()
  monkeypatch.setattr(manager_process, "Process", drive.fork)
  monkeypatch.setattr(drive.process, "signal", lambda sig: setattr(drive.process.proc, "exitcode", -sig))
  drive.tick(on=on)
  assert drive.running is on and drive.starts == starts
  for again in (True, False) * 5:
    drive.tick(on=again)
  assert drive.running and drive.starts == 2


def test_switched_off_it_stays_up_without_a_lease(tmp_path, monkeypatch):
  params, seen = Params(str(tmp_path)), []
  sm = SM()
  sm.update = lambda timeout: None
  lease = logsendd.Lease(tmp_path / "lease")
  switch = iter((True, False, True))

  def sleep(seconds):
    seen.append(lease.path.exists())
    params.put_bool("OniqHotspotLogs", next(switch), block=True)
  monkeypatch.setattr(logsendd, "Params", lambda: params)
  monkeypatch.setattr(logsendd, "Lease", lambda: lease)
  monkeypatch.setattr(logsendd, "Upload", lambda: SimpleNamespace(update=lambda allowed, now: seen.append(allowed)))
  monkeypatch.setattr(logsendd.messaging, "SubMaster", lambda services: sm)
  monkeypatch.setattr(logsendd.time, "sleep", sleep)
  with pytest.raises(StopIteration):
    logsendd.main()
  assert seen == [False, False, True, True, False, False, True, True, False]
  assert not lease.path.exists()


def test_usage_text(tmp_path):
  assert usage_text(tmp_path) == "not set up yet"
  (tmp_path / "hotspot.json").write_text(json.dumps({"cap_mb": 300}))
  assert usage_text(tmp_path, "20261223") == "today 0 / 300 MB"
  (tmp_path / "hotspot-usage.json").write_text(json.dumps({"day": "20261223", "bytes": 12_300_000}))
  assert usage_text(tmp_path, "20261223") == "today 12 / 300 MB"
  assert usage_text(tmp_path, "20261224") == "today 0 / 300 MB"
  (tmp_path / "hotspot-usage.json").write_text("")
  assert usage_text(tmp_path, "20261223") == "usage unknown"
