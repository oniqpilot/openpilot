import subprocess
import sys

import openpilot.common.spinner as spinner_module
from openpilot.common.spinner import Spinner


class FakeStdin:
  def __init__(self, broken=False):
    self.broken = broken
    self.writes = []
    self.flushes = 0

  def write(self, payload):
    if self.broken:
      raise BrokenPipeError
    self.writes.append(payload)

  def flush(self):
    self.flushes += 1


class FakeProcess:
  def __init__(self, returncode=None, broken_pipe=False, stubborn=False):
    self.returncode = returncode
    self.stubborn = stubborn  # ignores SIGTERM
    self.terminated = False
    self.stdin = FakeStdin(broken_pipe)
    self.killed = False

  def poll(self):
    return self.returncode

  def terminate(self):
    self.terminated = True
    if not self.stubborn:
      self.returncode = -15

  def kill(self):
    self.killed = True
    self.returncode = -9

  def communicate(self, timeout):
    if self.stubborn and not self.killed:
      raise subprocess.TimeoutExpired("spinner.py", timeout)
    return b"", b""


class PopenFactory:
  def __init__(self, *processes):
    self.processes = list(processes)
    self.calls = []

  def __call__(self, *args, **kwargs):
    self.calls.append((args, kwargs))
    return self.processes.pop(0)


def test_uses_current_python_interpreter(monkeypatch):
  process = FakeProcess()
  popen = PopenFactory(process)
  monkeypatch.setattr(spinner_module.subprocess, "Popen", popen)

  spinner = Spinner()
  assert spinner.update("building")
  spinner.close()

  assert popen.calls[0][0][0] == [sys.executable, "./spinner.py"]
  assert process.stdin.writes == [b"building\n"]


def test_restarts_exited_spinner_and_replays_update(monkeypatch):
  exited_process = FakeProcess(1)
  replacement_process = FakeProcess()
  popen = PopenFactory(exited_process, replacement_process)
  monkeypatch.setattr(spinner_module.subprocess, "Popen", popen)

  spinner = Spinner()
  assert spinner.update("still building")
  spinner.close()

  assert len(popen.calls) == 2
  assert replacement_process.stdin.writes == [b"still building\n"]


def test_restarts_after_broken_pipe(monkeypatch):
  broken_process = FakeProcess(broken_pipe=True)
  replacement_process = FakeProcess()
  popen = PopenFactory(broken_process, replacement_process)
  monkeypatch.setattr(spinner_module.subprocess, "Popen", popen)

  spinner = Spinner()
  assert spinner.update("recover")
  spinner.close()

  assert len(popen.calls) == 2
  assert replacement_process.stdin.writes == [b"recover\n"]


def test_finish_sends_explicit_completion_and_waits(monkeypatch):
  process = FakeProcess()

  def wait(timeout):
    assert timeout > 0
    assert process.stdin.writes == [b"93\n", b"spinner:complete\n"]
    process.returncode = 0
    return 0

  process.wait = wait
  monkeypatch.setattr(spinner_module.subprocess, "Popen", PopenFactory(process))
  spinner = Spinner()
  assert spinner.update_progress(93, 100)
  spinner.finish()
  assert not process.killed
  assert spinner.spinner_proc is None


def test_finish_terminates_first_and_kills_only_a_spinner_that_ignores_it(monkeypatch):
  process = FakeProcess(stubborn=True)

  def wait(timeout):
    raise subprocess.TimeoutExpired("spinner.py", timeout)

  process.wait = wait
  monkeypatch.setattr(spinner_module.subprocess, "Popen", PopenFactory(process))
  spinner = Spinner()
  spinner.finish()
  assert process.terminated and process.killed
  assert spinner.spinner_proc is None


def test_close_lets_a_responsive_spinner_exit_on_sigterm(monkeypatch):
  process = FakeProcess()
  monkeypatch.setattr(spinner_module.subprocess, "Popen", PopenFactory(process))
  spinner = Spinner()
  spinner.close()
  assert process.terminated and not process.killed
