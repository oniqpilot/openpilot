"""A process with nonblocking_stop never makes the manager loop wait for a dying child."""
import multiprocessing
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from openpilot.system.manager.process import PythonProcess, ensure_running

DIE_S = 1.0  # how long the slow child takes to exit after SIGINT
LOOP_BUDGET_S = 0.1  # one manager pass must stay well inside the 0.5 s loop


def slow_to_die(ready_dir: str, name: str) -> None:
  signal.signal(signal.SIGINT, lambda *_: (time.sleep(DIE_S), sys.exit(0)))
  Path(ready_dir, f"{os.getpid()}").touch()
  while True:
    time.sleep(0.01)


def ignores_sigint(ready_dir: str, name: str) -> None:
  signal.signal(signal.SIGINT, signal.SIG_IGN)
  Path(ready_dir, f"{os.getpid()}").touch()
  while True:
    time.sleep(0.01)


def make(tmp_path, worker, nonblocking_stop: bool) -> PythonProcess:
  p = PythonProcess("slow", str(tmp_path), lambda *_: True, nonblocking_stop=nonblocking_stop)
  p.launcher = worker
  p.process_factory = multiprocessing.get_context("fork").Process
  return p


def wait_ready(tmp_path, p: PythonProcess) -> int:
  pid = p.proc.pid
  deadline = time.monotonic() + 5
  while not (tmp_path / str(pid)).exists():
    assert time.monotonic() < deadline, "child never became ready"
    time.sleep(0.01)
  return pid


def run_pass(p: PythonProcess, on: bool) -> float:
  t = time.monotonic()
  ensure_running([p], True, should_run={p.name: on})
  return time.monotonic() - t


@pytest.fixture
def cleanup():
  procs = []
  yield procs.append
  for p in procs:
    if p.proc is not None and p.proc.exitcode is None:
      os.kill(p.proc.pid, signal.SIGKILL)
      p.proc.join(5)


def test_on_off_on_never_waits_for_a_slow_dying_child(tmp_path, cleanup):
  p = make(tmp_path, slow_to_die, nonblocking_stop=True)
  cleanup(p)
  assert run_pass(p, True) < LOOP_BUDGET_S
  first = wait_ready(tmp_path, p)

  passes = [run_pass(p, False), run_pass(p, True)]  # close, then reopen while the child is still dying
  assert p.proc.pid == first and p.shutting_down  # the restart waits instead of joining
  deadline = time.monotonic() + DIE_S + 3
  while p.proc is None or p.proc.pid == first:
    assert time.monotonic() < deadline, "the dying child was never reaped and replaced"
    passes.append(run_pass(p, True))
    time.sleep(0.05)
  second = wait_ready(tmp_path, p)

  assert max(passes) < LOOP_BUDGET_S, passes
  assert second != first and not p.shutting_down


def test_a_child_that_ignores_sigint_is_killed_after_the_timeout_without_blocking(tmp_path, cleanup):
  p = make(tmp_path, ignores_sigint, nonblocking_stop=True)
  p.stop_timeout_s = 0.3
  cleanup(p)
  run_pass(p, True)
  wait_ready(tmp_path, p)
  child = p.proc

  passes = []
  asked = time.monotonic()
  deadline = asked + 5
  while p.proc is not None:
    assert time.monotonic() < deadline, "the child that ignores SIGINT was never killed"
    passes.append(run_pass(p, False))
    time.sleep(0.05)
  assert max(passes) < LOOP_BUDGET_S, passes
  assert time.monotonic() - asked >= p.stop_timeout_s  # it was given the timeout before SIGKILL
  assert child.exitcode == -signal.SIGKILL and not p.shutting_down


def test_reopening_while_the_old_child_ignores_sigint_kills_it_and_starts_a_replacement(tmp_path, cleanup):
  p = make(tmp_path, ignores_sigint, nonblocking_stop=True)
  p.stop_timeout_s = 0.3
  cleanup(p)
  run_pass(p, True)
  first = wait_ready(tmp_path, p)
  old = p.proc

  asked = time.monotonic()
  passes = [run_pass(p, False), run_pass(p, True)]  # closed, then reopened before the child reacts
  deadline = asked + 5
  while p.proc is None or p.proc.pid == first:
    assert time.monotonic() < deadline, "the reopened window never got a replacement"
    passes.append(run_pass(p, True))
    time.sleep(0.05)
  wait_ready(tmp_path, p)

  assert max(passes) < LOOP_BUDGET_S, passes
  assert old.exitcode == -signal.SIGKILL and time.monotonic() - asked >= p.stop_timeout_s
  assert not p.shutting_down


def test_a_child_that_exits_between_the_gate_and_start_is_reaped_not_replaced(tmp_path, cleanup):
  # The gate ran while the child was alive (so it charged nothing); the replacement must wait for a gate that
  # sees no child, or a window that counts launches would get an uncharged one.
  p = make(tmp_path, slow_to_die, nonblocking_stop=True)
  cleanup(p)
  run_pass(p, True)
  wait_ready(tmp_path, p)
  run_pass(p, False)
  os.kill(p.proc.pid, signal.SIGKILL)
  p.proc.join(5)
  launched = []
  p.process_factory = lambda **kw: launched.append(kw)
  p.start()
  assert p.proc is None and not p.shutting_down and launched == []


def test_the_default_keeps_the_blocking_restart(tmp_path, cleanup):
  # Upstream behaviour for every other process: a restart of a dying child joins it inside the pass.
  p = make(tmp_path, slow_to_die, nonblocking_stop=False)
  cleanup(p)
  run_pass(p, True)
  first = wait_ready(tmp_path, p)
  run_pass(p, False)
  assert run_pass(p, True) >= DIE_S * 0.8
  assert p.proc is not None and p.proc.pid != first


def test_a_blocking_stop_still_joins_a_nonblocking_process(tmp_path, cleanup):
  # manager_cleanup's final blocking stop must still wait and escalate.
  p = make(tmp_path, ignores_sigint, nonblocking_stop=True)
  p.stop_timeout_s = 0.3
  cleanup(p)
  run_pass(p, True)
  wait_ready(tmp_path, p)
  assert p.stop(block=False) is None
  assert p.stop() == -signal.SIGKILL
  assert p.proc is None
