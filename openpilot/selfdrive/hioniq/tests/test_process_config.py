"""How the manager runs hioniq_bridged: only onroad, only when enabled, and never again in a drive after a CPU trip.

In this fork ensure_running() reaps any exited process and starts it again on its next tick (process.py, the
`exitcode is not None` reap), so a bridge that stopped itself by exiting would come straight back, and the one
managerState sent between its exit and the reap reads running=False, shouldBeRunning=True, which selfdrived turns
into processNotRunning (NO_ENTRY + SOFT_DISABLE). The bridge therefore never exits on its own: it sets the
HioniqBridgeTripped latch, the gate turns false, and the manager stops it.
"""
import multiprocessing
import os
import random
import socket
import time

import pytest

from openpilot.cereal import car
from openpilot.common.params import Params, ParamKeyFlag
from openpilot.system.manager.process import PythonProcess, ensure_running
from openpilot.system.manager.process_config import managed_processes

CP = car.CarParams.new_message()


def should_run(started: bool) -> bool:
  return managed_processes["hioniq_bridged"].should_run(started, Params(), CP)


def test_the_bridge_is_a_managed_python_process():
  proc = managed_processes["hioniq_bridged"]
  assert isinstance(proc, PythonProcess)
  assert proc.module == "openpilot.selfdrive.hioniq.bridged"
  assert not proc.restart_if_crash


def test_off_by_default_even_onroad():
  assert Params().get_bool("HioniqBridgeEnabled") is False
  assert not should_run(True)


def test_enabled_runs_onroad_only():
  Params().put_bool("HioniqBridgeEnabled", True)
  assert should_run(True)
  assert not should_run(False)


def test_a_cpu_trip_keeps_it_off_until_the_next_onroad_transition():
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  params.put_bool("HioniqBridgeTripped", True)
  assert not should_run(True)
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)  # manager.py does this when started goes true
  assert should_run(True)


def test_bridge_params_are_declared_with_their_lifetimes():
  params = Params()
  assert params.get("HioniqBridgeEnabled", return_default=True) is False, "PERSISTENT BOOL, default 0"
  params.put("HioniqBridgeToken", "abc")
  params.put("HioniqBridgeStatus", {"state": "serving"})
  params.put_bool("HioniqBridgeTripped", True)
  params.put_int("HioniqBridgeStarts", 2)
  params.put_int("HioniqBridgeLaunches", 5)
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert params.get("HioniqBridgeToken") == "abc", "the token survives a manager start"
  assert params.get("HioniqBridgeStatus") is None
  assert params.get_bool("HioniqBridgeTripped") is False
  assert params.get_int("HioniqBridgeStarts") == 0
  assert params.get_int("HioniqBridgeLaunches") == 0


def _exit_at_once(module: str, name: str) -> None:
  pass


def _bridge_like() -> PythonProcess:
  proc = PythonProcess("hioniq_bridged_probe", "json", managed_processes["hioniq_bridged"].should_run)
  proc.launcher = _exit_at_once
  proc.process_factory = multiprocessing.get_context("fork").Process
  return proc


def _wait_exit(proc: PythonProcess) -> None:
  deadline = time.monotonic() + 5
  while proc.proc.exitcode is None and time.monotonic() < deadline:
    time.sleep(0.01)
  assert proc.proc.exitcode == 0


def test_the_manager_restarts_a_process_that_exits_while_its_gate_holds():
  """Why the bridge must not exit to stop itself: a clean exit is restarted on the next manager tick."""
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  proc = _bridge_like()
  ensure_running([proc], True, params=params, CP=CP)
  first = proc.proc.pid
  _wait_exit(proc)
  ensure_running([proc], True, params=params, CP=CP)
  assert proc.proc is not None and proc.proc.pid != first
  _wait_exit(proc)
  ensure_running([proc], False, params=params, CP=CP)


def test_after_a_trip_the_manager_stops_it_and_never_reports_it_should_be_running():
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  proc = _bridge_like()
  ensure_running([proc], True, params=params, CP=CP)
  _wait_exit(proc)
  params.put_bool("HioniqBridgeTripped", True)
  ensure_running([proc], True, params=params, CP=CP)
  assert proc.proc is None, "reaped and not started again"
  state = proc.get_process_state_msg()
  assert not (state.shouldBeRunning and not state.running)
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  ensure_running([proc], True, params=params, CP=CP)
  assert proc.proc is not None, "the next drive starts it again"
  _wait_exit(proc)
  ensure_running([proc], False, params=params, CP=CP)


def _real_launcher_without_wifi(module: str, name: str) -> None:
  """process.launcher as the manager runs it, with the daemon's wlan0 lookup forced to "no address", so the result
  never depends on whether this host has a wlan0 (a Linux CI or the device would otherwise bind and serve)."""
  from openpilot.selfdrive.hioniq import bridged
  from openpilot.system.manager.process import launcher
  real_main = bridged.main
  bridged.main = lambda: real_main(lookup=lambda iface: None)
  launcher(module, name)


def test_the_real_process_under_the_manager_stops_on_the_latch_without_a_not_running_window(bridge, mocker):
  """managed_processes["hioniq_bridged"] through the real launcher, with no Wi-Fi: it idles in no_wifi."""
  proc, params = bridge
  mocker.patch.object(proc, "launcher", _real_launcher_without_wifi)
  # The manager's own Process (spawn on macOS): the real launcher in a fork of this threaded pytest worker can segfault.
  mocker.patch.object(proc, "process_factory", multiprocessing.Process)
  try:
    ensure_running([proc], True, params=params, CP=CP)
    deadline = time.monotonic() + 30
    while (params.get("HioniqBridgeStatus") or {}).get("state") != "no_wifi" and time.monotonic() < deadline:
      assert proc.proc.exitcode is None, "it never exits on its own"
      time.sleep(0.05)
    assert params.get("HioniqBridgeStatus")["state"] == "no_wifi"

    params.put_bool("HioniqBridgeTripped", True)
    ensure_running([proc], True, params=params, CP=CP)  # the gate is false: SIGINT, without blocking
    while proc.proc.exitcode is None and time.monotonic() < deadline:
      state = proc.get_process_state_msg()
      assert not (state.shouldBeRunning and not state.running)
      time.sleep(0.01)
    assert proc.proc.exitcode == 0
    ensure_running([proc], True, params=params, CP=CP)
    assert proc.proc is None, "reaped, not started again this drive"
  finally:
    proc.stop()


# --- the launch budget. A launch that opens the bridge's msgq subscriptions claims a reader slot on each of the 9 queues
# it reads, and msgq never gives that slot back: once a queue's 40 are used, the next subscriber evicts every reader of
# it, openpilot's own included (msgq.cc msgq_init_subscriber). So HioniqBridgeStarts counts launches that opened the
# bus, never goes back down in a drive, and the gate refuses a new launch at MAX_STARTS. It never stops a running one.

def test_the_launch_budget_is_3_per_drive():
  from openpilot.selfdrive.hioniq import bridged
  assert bridged.MAX_STARTS == 3


def test_the_gate_refuses_a_launch_at_the_budget_and_says_limit():
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  params.put_int("HioniqBridgeStarts", 2)
  assert should_run(True)
  assert params.get("HioniqBridgeStatus") is None
  params.put_int("HioniqBridgeStarts", 3)
  assert not should_run(True)
  assert params.get("HioniqBridgeStatus")["state"] == "limit"
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  assert params.get_int("HioniqBridgeStarts") == 0
  assert should_run(True)


def test_the_launch_cap_is_10_per_drive():
  from openpilot.selfdrive.hioniq import bridged
  assert bridged.MAX_LAUNCHES == 10


def test_the_gate_refuses_a_launch_at_the_launch_cap_and_says_limit():
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  params.put_int("HioniqBridgeLaunches", 9)
  assert should_run(True)
  params.put_int("HioniqBridgeLaunches", 10)
  assert not should_run(True)
  assert params.get("HioniqBridgeStatus")["state"] == "limit"
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  assert params.get_int("HioniqBridgeLaunches") == 0
  assert should_run(True)


def test_neither_cap_stops_a_running_bridge():
  from openpilot.selfdrive.hioniq.bridged import may_run
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  params.put_int("HioniqBridgeLaunches", 10)
  params.put_int("HioniqBridgeStarts", 3)
  assert may_run(params, running=True)
  assert params.get("HioniqBridgeStatus") is None


def test_a_disabled_bridge_never_says_limit():
  params = Params()
  params.put_int("HioniqBridgeStarts", 3)
  assert not should_run(True)
  assert params.get("HioniqBridgeStatus") is None


PORT_ENV = "HIONIQ_TEST_PORT"


def _serve(module: str, name: str) -> None:
  """The real daemon, with "wlan0" at 127.0.0.1 so its reader opens the bus."""
  from openpilot.selfdrive.hioniq import bridged
  bridged.main(lookup=lambda iface: "127.0.0.1", port=int(os.environ[PORT_ENV]))


def _crash_before_the_bus(module: str, name: str) -> None:
  """main()'s first step, then a hard death before anything subscribes (an import or setup segfault)."""
  from openpilot.selfdrive.hioniq import bridged
  bridged.count_launch(Params())
  os._exit(139)


def _open_then_crash(module: str, name: str) -> None:
  """A launch that opened the bus (and so claimed its slots), then died hard."""
  from openpilot.selfdrive.hioniq import bridged
  bridged.count_launch(Params())
  bridged.count_start(Params())
  os._exit(139)


def _crash_twice_then_serve(module: str, name: str) -> None:
  if Params().get_int("HioniqBridgeStarts") < 2:
    _open_then_crash(module, name)
  _serve(module, name)


@pytest.fixture
def bridge(mocker, monkeypatch):
  """The real managed_processes entry (the gate looks at its handle), forked with a test launcher."""
  mocker.patch("openpilot.system.manager.process.report_process_exit")
  monkeypatch.setenv(PORT_ENV, str(_free_port()))
  params = Params()
  params.put_bool("HioniqBridgeEnabled", True)
  proc = managed_processes["hioniq_bridged"]
  mocker.patch.object(proc, "process_factory", multiprocessing.get_context("fork").Process)
  yield proc, params
  proc.stop()


def _free_port() -> int:
  for port in random.sample(range(8851, 9000), 149):
    with socket.socket() as s:
      try:
        s.bind(("127.0.0.1", port))
      except OSError:
        continue
      return port
  raise RuntimeError("no free port in 8851..8999")


def _wait(cond, timeout_s: float = 30) -> None:
  deadline = time.monotonic() + timeout_s
  while not cond():
    assert time.monotonic() < deadline, "timed out"
    time.sleep(0.05)


def _state(params) -> str | None:
  return (params.get("HioniqBridgeStatus") or {}).get("state")


def test_a_bridge_that_crashes_after_opening_the_bus_is_launched_at_most_3_times_per_drive(bridge, mocker):
  proc, params = bridge
  mocker.patch.object(proc, "launcher", _open_then_crash)

  def drive(ticks: int) -> int:
    pids = set()
    for _ in range(ticks):
      ensure_running([proc], True, params=params, CP=CP)
      if proc.proc is not None:
        pids.add(proc.proc.pid)
        proc.proc.join(5)
    ensure_running([proc], True, params=params, CP=CP)
    return len(pids)

  assert drive(10) == 3
  assert proc.proc is None
  assert _state(params) == "limit"
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)  # the next drive
  assert drive(10) == 3


def _launches_per_drive(proc, params, ticks: int) -> int:
  pids = set()
  for _ in range(ticks):
    ensure_running([proc], True, params=params, CP=CP)
    if proc.proc is not None:
      pids.add(proc.proc.pid)
      proc.proc.join(5)
  ensure_running([proc], True, params=params, CP=CP)
  return len(pids)


def test_a_bridge_that_crashes_before_opening_the_bus_is_launched_exactly_10_times_per_drive(bridge, mocker):
  proc, params = bridge
  mocker.patch.object(proc, "launcher", _crash_before_the_bus)
  assert _launches_per_drive(proc, params, 25) == 10
  assert proc.proc is None
  assert _state(params) == "limit"
  assert params.get_int("HioniqBridgeStarts") == 0, "no bus, no slots spent"
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)  # the next drive
  assert _launches_per_drive(proc, params, 25) == 10


def test_review_a_a_healthy_third_launch_at_the_budget_keeps_running(bridge, mocker):
  proc, params = bridge
  mocker.patch.object(proc, "launcher", _crash_twice_then_serve)
  for _ in range(2):
    ensure_running([proc], True, params=params, CP=CP)
    proc.proc.join(5)
  ensure_running([proc], True, params=params, CP=CP)
  pid = proc.proc.pid
  _wait(lambda: _state(params) == "serving" and params.get_int("HioniqBridgeStarts") == 3)
  for _ in range(6):
    ensure_running([proc], True, params=params, CP=CP)
    time.sleep(0.2)
    assert proc.proc is not None and proc.proc.pid == pid and proc.proc.exitcode is None and not proc.shutting_down
  assert _state(params) == "serving"
  assert params.get_int("HioniqBridgeStarts") == 3


def test_review_b_toggling_in_one_drive_spends_the_budget_and_never_refunds(bridge, mocker):
  proc, params = bridge
  mocker.patch.object(proc, "launcher", _serve)
  for launch in range(1, 4):
    ensure_running([proc], True, params=params, CP=CP)
    _wait(lambda: _state(params) == "serving" and params.get_int("HioniqBridgeStarts") == launch)  # noqa: B023
    params.put_bool("HioniqBridgeEnabled", False)
    ensure_running([proc], True, params=params, CP=CP)
    proc.proc.join(5)
    assert proc.proc.exitcode == 0
    ensure_running([proc], True, params=params, CP=CP)
    assert proc.proc is None
    assert params.get_int("HioniqBridgeStarts") == launch, "a clean stop gives nothing back: the slots stay claimed"
    params.put_bool("HioniqBridgeEnabled", True)
  ensure_running([proc], True, params=params, CP=CP)
  assert proc.proc is None, "the toggle-on after the budget does not launch"
  assert _state(params) == "limit"


def test_a_launch_that_never_opens_the_bus_costs_nothing(bridge, mocker):
  """No Wi-Fi (forced through the lookup) and the frame log off: the real process idles in no_wifi without subscribing."""
  proc, params = bridge
  params.put_bool("HioniqFrameLog", False)
  mocker.patch.object(proc, "launcher", _real_launcher_without_wifi)
  # The manager's own Process (spawn on macOS): the real launcher in a fork of this threaded pytest worker can segfault.
  mocker.patch.object(proc, "process_factory", multiprocessing.Process)
  try:
    for launch in range(1, 5):
      ensure_running([proc], True, params=params, CP=CP)
      _wait(lambda: _state(params) == "no_wifi")
      params.put_bool("HioniqBridgeEnabled", False)
      ensure_running([proc], True, params=params, CP=CP)
      proc.proc.join(5)
      ensure_running([proc], True, params=params, CP=CP)
      assert params.get_int("HioniqBridgeStarts") == 0
      assert params.get_int("HioniqBridgeLaunches") == launch, "main() counts every launch, first thing"
      params.put_bool("HioniqBridgeEnabled", True)
  finally:
    proc.stop()


def test_with_the_frame_log_a_launch_without_wifi_costs_one_start_and_the_budget_still_holds(bridge, mocker):
  """The frame log reads the bus without Wi-Fi, so that launch claims msgq reader slots like a serving one and counts.
  MAX_STARTS protects openpilot's own readers from slot exhaustion, so recording-only opens are not exempt: the 4th
  launch in a drive is refused with `limit`."""
  proc, params = bridge
  params.put_bool("HioniqFrameLog", True)
  mocker.patch.object(proc, "launcher", _real_launcher_without_wifi)
  mocker.patch.object(proc, "process_factory", multiprocessing.Process)
  try:
    for launch in range(1, 4):
      ensure_running([proc], True, params=params, CP=CP)
      _wait(lambda: _state(params) == "no_wifi" and params.get_int("HioniqBridgeStarts") == launch)  # noqa: B023
      params.put_bool("HioniqBridgeEnabled", False)
      ensure_running([proc], True, params=params, CP=CP)
      proc.proc.join(5)
      ensure_running([proc], True, params=params, CP=CP)
      assert params.get_int("HioniqBridgeStarts") == launch, "exactly one start per launch"
      assert params.get_int("HioniqBridgeLaunches") == launch
      params.put_bool("HioniqBridgeEnabled", True)
    ensure_running([proc], True, params=params, CP=CP)
    assert proc.proc is None, "the budget refuses a 4th launch"
    assert _state(params) == "limit"
  finally:
    proc.stop()


WIFI_FILE_ENV = "HIONIQ_TEST_WIFI_FILE"


def _serve_following_wifi_file(module: str, name: str) -> None:
  """The real daemon whose wlan0 address is whatever the test wrote to a file ("" = no Wi-Fi), checked every 0.2 s."""
  from pathlib import Path
  from openpilot.selfdrive.hioniq import bridged
  wifi = Path(os.environ[WIFI_FILE_ENV])
  bridged.main(lookup=lambda iface: wifi.read_text().strip() or None, port=int(os.environ[PORT_ENV]), check_s=0.2)


def test_one_process_going_no_wifi_then_wifi_then_no_wifi_counts_one_start(bridge, mocker, monkeypatch, tmp_path):
  """The recording-only session and the serving one share the process's bus: switching between them claims no new
  slots, so one launch is one start however often Wi-Fi comes and goes."""
  proc, params = bridge
  params.put_bool("HioniqFrameLog", True)
  wifi = tmp_path / "wifi"
  wifi.write_text("")
  monkeypatch.setenv(WIFI_FILE_ENV, str(wifi))
  mocker.patch.object(proc, "launcher", _serve_following_wifi_file)
  try:
    ensure_running([proc], True, params=params, CP=CP)
    _wait(lambda: _state(params) == "no_wifi" and params.get_int("HioniqBridgeStarts") == 1)
    wifi.write_text("127.0.0.1")
    _wait(lambda: _state(params) == "serving")
    wifi.write_text("")
    _wait(lambda: _state(params) == "no_wifi")
    wifi.write_text("127.0.0.1")
    _wait(lambda: _state(params) == "serving")
    time.sleep(0.5)
    assert proc.proc.exitcode is None
    assert params.get_int("HioniqBridgeStarts") == 1
    assert params.get_int("HioniqBridgeLaunches") == 1
  finally:
    proc.stop()
