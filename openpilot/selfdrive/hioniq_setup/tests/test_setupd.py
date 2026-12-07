import asyncio
import itertools
import multiprocessing
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import pytest

from openpilot.cereal import car
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.selfdrive.hioniq_setup import setupd
from openpilot.selfdrive.hioniq_setup.cars import cached
from openpilot.selfdrive.hioniq_setup.intro import IntroRecord
from openpilot.selfdrive.hioniq_setup.stub import MemoryRecord, seeded_params
from openpilot.selfdrive.hioniq_setup.tests.rig import AUTH, GOOD, HKG, SMALL_LIST, TOKEN, WRITTEN, Clock
from openpilot.system.manager.process import PythonProcess, ensure_running
from openpilot.system.manager.process_config import managed_processes

CP = car.CarParams.new_message()
KEYS_HEADER = Path(__file__).resolve().parents[3] / "common" / "params_keys.h"


def device(enabled: bool = True, open_: bool = True) -> Params:
  """Real Params under the test's prefix (root conftest): the window id is the HioniqSetupOpen file itself."""
  params = Params()
  params.put_bool("HioniqBridgeEnabled", enabled)
  if open_:
    params.put_bool("HioniqSetupOpen", True)  # the device guide's tap
  return params


def gate(started: bool, enabled: bool, open_: bool) -> bool:
  return managed_processes["hioniq_setupd"].should_run(started, device(enabled, open_), CP)


def test_setupd_is_a_managed_python_process_that_is_not_restarted_on_crash():
  proc = managed_processes["hioniq_setupd"]
  assert isinstance(proc, PythonProcess)
  assert proc.module == "openpilot.selfdrive.hioniq_setup.setupd"
  assert not proc.restart_if_crash


@pytest.mark.parametrize("started,enabled,open_", list(itertools.product([False, True], repeat=3)))
def test_setupd_runs_with_the_bridge_enabled_and_the_window_open(started, enabled, open_):
  assert gate(started, enabled, open_) == (enabled and open_)


def test_legacy_setup_completion_survives_without_opening_a_hioniq_session(tmp_path):
  params = Params()
  for key, value in (("IonviewBridgeEnabled", "1"), ("IonviewSetupOpen", "1"), ("IonviewBridgeToken", "old-token")):
    (Path(params.get_param_path()) / key).write_text(value)

  record = tmp_path / "intro.json"
  record.write_text('{"version": 1, "completed": true, "reason": "ionview_setup"}')
  assert IntroRecord(str(record)).done()
  assert not params.get_bool("HioniqBridgeEnabled")
  assert not params.get_bool("HioniqSetupOpen")
  assert params.get("HioniqBridgeToken") is None
  assert not managed_processes["hioniq_setupd"].should_run(False, params, CP)
  assert not managed_processes["hioniq_bridged"].should_run(True, params, CP)


def test_the_gate_never_raises_when_params_fail():
  class Broken:
    def get_bool(self, key):
      raise OSError("params gone")
  assert setupd.may_run(Broken(), running=False) is False
  assert setupd.may_run(Broken(), running=True) is True


def test_a_window_whose_file_cannot_be_read_leaves_things_as_they_are(monkeypatch):
  params = device()
  monkeypatch.setattr(setupd.os, "stat", lambda path: (_ for _ in ()).throw(OSError("gone")))
  assert setupd.may_run(params, running=False) is False
  assert setupd.may_run(params, running=True) is True


def test_one_window_gets_three_launches_then_closes():
  params = device()
  assert [setupd.may_run(params, running=False) for _ in range(4)] == [True, True, True, False]
  assert params.get_bool("HioniqSetupOpen") is False


def test_a_drive_preserves_the_window_and_its_launch_budget():
  params = device()
  for _ in range(3):
    assert setupd.may_run(params, running=False) is True
    params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
    assert params.get_bool("HioniqSetupOpen") is True
  assert setupd.may_run(params, running=False) is False
  assert params.get_bool("HioniqSetupOpen") is False


def test_a_window_closed_and_reopened_between_two_passes_is_a_new_window():
  params = device()
  assert [setupd.may_run(params, running=False) for _ in range(3)] == [True, True, True]
  params.put_bool("HioniqSetupOpen", False)  # an apply closes it ...
  params.put_bool("HioniqSetupOpen", True)  # ... and a tap opens the next one before the manager looks
  assert [setupd.may_run(params, running=False) for _ in range(3)] == [True, True, True]


def test_a_cap_whose_close_does_not_land_keeps_that_window_capped():
  class CloseIsLost(Params):
    def put_bool(self, key, val):
      if key != "HioniqSetupOpen" or val:
        super().put_bool(key, val)
  params = CloseIsLost()
  params.put_bool("HioniqBridgeEnabled", True)
  params.put_bool("HioniqSetupOpen", True)
  assert [setupd.may_run(params, running=False) for _ in range(8)] == [True, True, True] + [False] * 5
  assert params.get_bool("HioniqSetupOpen") is True


def test_a_running_daemon_is_never_cut_off_by_the_launch_cap():
  params = device()
  assert [setupd.may_run(params, running=False) for _ in range(3)] == [True, True, True]
  assert setupd.may_run(params, running=True) is True
  assert params.get_bool("HioniqSetupOpen") is True


def test_a_daemon_that_keeps_crashing_is_launched_three_times_then_the_window_closes(monkeypatch, tmp_path):
  proc = managed_processes["hioniq_setupd"]
  log = tmp_path / "launches"

  def counting_crash(module: str, name: str) -> None:
    with log.open("a") as f:
      f.write("x")
    raise RuntimeError("crashes before serve")
  monkeypatch.setattr(proc, "launcher", counting_crash)
  monkeypatch.setattr(proc, "process_factory", multiprocessing.get_context("fork").Process)
  params = device()

  def passes(n: int) -> None:
    for _ in range(n):
      ensure_running([proc], False, params=params, CP=CP)
      if proc.proc is not None:
        proc.proc.join(5)
        assert proc.proc.exitcode is not None
  try:
    passes(6)
    assert len(log.read_text()) == 3
    assert params.get_bool("HioniqSetupOpen") is False
    params.put_bool("HioniqSetupOpen", True)  # the next tap: a new window with its own three launches
    passes(6)
    assert len(log.read_text()) == 6
  finally:
    proc.stop()
  assert params.get_bool("HioniqSetupOpen") is False
  assert proc.proc is None


SLOW_DEATH_S = 1.0


def slow_to_die(module: str, name: str) -> None:
  signal.signal(signal.SIGINT, lambda *_: (time.sleep(SLOW_DEATH_S), sys.exit(0)))
  Path(module, str(os.getpid())).touch()
  while True:
    time.sleep(0.01)


def test_closing_and_reopening_while_it_dies_never_stalls_the_manager_or_spends_the_budget(monkeypatch, tmp_path):
  # Drive 02:49: the window closes and reopens while the old daemon is still shutting down. The manager pass
  # publishes managerState, so it must not wait for that child; the reopened window keeps its full launch budget.
  proc = managed_processes["hioniq_setupd"]
  assert proc.nonblocking_stop
  monkeypatch.setattr(proc, "launcher", slow_to_die)
  monkeypatch.setattr(proc, "module", str(tmp_path))
  monkeypatch.setattr(proc, "process_factory", multiprocessing.get_context("fork").Process)
  params = device()
  pids, passes = [], []

  def run_pass() -> None:
    t = time.monotonic()
    ensure_running([proc], True, params=params, CP=CP)
    passes.append(time.monotonic() - t)
    if proc.proc is not None and proc.proc.pid not in pids:
      pids.append(proc.proc.pid)
      deadline = time.monotonic() + 5
      while not (tmp_path / str(pids[-1])).exists():
        assert time.monotonic() < deadline
        time.sleep(0.01)

  try:
    run_pass()
    params.put_bool("HioniqSetupOpen", False)  # the screen is hidden: the daemon is asked to stop
    run_pass()
    params.put_bool("HioniqSetupOpen", True)  # and shown again before it has exited
    deadline = time.monotonic() + SLOW_DEATH_S + 3
    while len(pids) < 2:
      assert time.monotonic() < deadline, "the reopened window never got its daemon"
      run_pass()
      assert params.get_bool("HioniqSetupOpen") is True  # waiting never closes the window
      time.sleep(0.05)
    for _ in range(5):
      run_pass()
  finally:
    proc.stop()

  assert max(passes) < 0.1, passes
  assert len(pids) == 2 and len(passes) > 4
  assert setupd._window is not None and setupd._window[1] == 1  # one launch spent in the reopened window
  assert params.get_bool("HioniqSetupOpen") is True


def test_a_crash_in_main_clears_the_window_and_still_raises(monkeypatch):
  params = device()

  async def boom(*args, **kwargs):
    raise RuntimeError("serve died")
  monkeypatch.setattr(setupd, "serve", boom)
  monkeypatch.setattr(setupd, "ensure_token", lambda p: TOKEN)
  monkeypatch.setattr("openpilot.selfdrive.hioniq_setup.cars.cached", lambda p: dict)
  with pytest.raises(RuntimeError, match="serve died"):
    setupd.main()
  assert params.get_bool("HioniqSetupOpen") is False


def test_the_window_key_is_declared_not_persistent_and_cleared_on_manager_start():
  declaration = re.search(r'\{"HioniqSetupOpen", \{([^}]*)\}\}', KEYS_HEADER.read_text())
  assert declaration, "HioniqSetupOpen is declared in params_keys.h"
  flags = declaration.group(1)
  assert "BOOL" in flags and "CLEAR_ON_MANAGER_START" in flags and "PERSISTENT" not in flags


def free_port() -> int:
  with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    return sock.getsockname()[1]


async def until(predicate, wait_s=5.0):
  deadline = asyncio.get_running_loop().time() + wait_s
  while not predicate():
    assert asyncio.get_running_loop().time() < deadline, "timed out"
    await asyncio.sleep(0.01)


def serving(params, **kwargs):
  return asyncio.create_task(setupd.serve(params, TOKEN, cached(params, lambda name: True), MemoryRecord(), tick_s=0.01,
                                          check_s=0.01, **kwargs))


async def post(port, body=GOOD):
  async with aiohttp.ClientSession() as session, session.post(f"http://127.0.0.1:{port}/setup/apply", json=body, headers=AUTH) as response:
    return response.status, await response.json()


def test_an_apply_over_the_wire_closes_the_window_and_the_server_returns():
  params = seeded_params(SMALL_LIST)
  port = free_port()

  async def scenario():
    task = serving(params, lookup=lambda iface: "127.0.0.1", port=port)
    async with aiohttp.ClientSession() as session:
      async def ready():
        try:
          async with session.get(f"http://127.0.0.1:{port}/setup/state", headers=AUTH) as response:
            return response.status == 200
        except aiohttp.ClientConnectionError:
          return False
      for _ in range(500):
        if await ready():
          break
        await asyncio.sleep(0.01)
    assert await post(port) == (200, {"ok": True, "written": WRITTEN})
    assert await asyncio.wait_for(task, 5) == "applied"
    assert params.values["HioniqSetupOpen"] is False
    assert params.values["CarSelected3"] == HKG
    with pytest.raises(aiohttp.ClientConnectionError):
      await post(port)
  asyncio.run(scenario())


def test_without_a_wlan0_address_nothing_listens_and_the_idle_timer_still_runs():
  params = seeded_params(SMALL_LIST)
  clock = Clock()
  addresses = [None]

  async def scenario():
    port = free_port()
    task = serving(params, lookup=lambda iface: addresses[0], port=port, clock=clock)
    await asyncio.sleep(0.1)
    with pytest.raises(aiohttp.ClientConnectionError):
      await post(port)
    assert not task.done()
    addresses[0] = "127.0.0.1"
    clock.now += 1
    await until(lambda: _listening(port))
    assert (await post(port, {**GOOD, "language": "bad"}))[0] == 400
    clock.now += 15 * 60
    assert await asyncio.wait_for(task, 5) == "idle"
    assert params.values["HioniqSetupOpen"] is False
  asyncio.run(scenario())


def _listening(port: int) -> bool:
  with socket.socket() as sock:
    return sock.connect_ex(("127.0.0.1", port)) == 0


def test_a_wildcard_address_is_never_bound():
  params = seeded_params(SMALL_LIST)

  async def scenario():
    port = free_port()
    task = serving(params, lookup=lambda iface: "0.0.0.0", port=port)
    await asyncio.sleep(0.1)
    assert not _listening(port)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
      await task
  asyncio.run(scenario())


def test_the_manager_stopping_it_ends_the_server_and_leaves_the_window_open():
  params = seeded_params(SMALL_LIST)

  async def scenario():
    port = free_port()
    event = asyncio.Event()
    task = serving(params, lookup=lambda iface: "127.0.0.1", port=port, stop=event)
    await until(lambda: _listening(port))
    event.set()
    assert await asyncio.wait_for(task, 5) == "stopped"
    assert not _listening(port)
    assert params.values["HioniqSetupOpen"] is True
  asyncio.run(scenario())


def test_the_server_follows_wlan0_losing_and_regaining_its_address():
  params = seeded_params(SMALL_LIST)
  addresses = ["127.0.0.1"]

  async def scenario():
    port = free_port()
    stop = asyncio.Event()
    task = serving(params, lookup=lambda iface: addresses[0], port=port, stop=stop)
    await until(lambda: _listening(port))
    addresses[0] = None
    await until(lambda: not _listening(port))
    addresses[0] = "127.0.0.1"
    await until(lambda: _listening(port))
    assert await post(port) == (200, {"ok": True, "written": WRITTEN})
    assert await asyncio.wait_for(task, 5) == "applied"
  asyncio.run(scenario())


def test_a_port_that_is_taken_is_retried_quietly_until_it_frees_up():
  params = seeded_params(SMALL_LIST)

  async def scenario():
    with socket.socket() as blocker:
      blocker.bind(("127.0.0.1", 0))
      blocker.listen()
      port = blocker.getsockname()[1]
      stop = asyncio.Event()
      task = serving(params, lookup=lambda iface: "127.0.0.1", port=port, stop=stop)
      await asyncio.sleep(0.15)
      assert not task.done()
    await until(lambda: _listening(port))
    stop.set()
    assert await asyncio.wait_for(task, 5) == "stopped"
  asyncio.run(scenario())


def test_daemon_apply_holds_the_bridge_state_lock_during_settings_writes():
  fcntl = pytest.importorskip("fcntl")
  params = device()
  port = free_port()
  lock_path = Path(params.get_param_path("HioniqBridgeEnabled")).parent.resolve().parent / ".hioniq_bridge.lock"
  lock_available_during_write = []

  def bridge_lock_available():
    # A separate descriptor contends on the same file as a bridge state update in another process.
    with lock_path.open("ab") as contender:
      try:
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
      except BlockingIOError:
        return False
      return True

  class ProbeParams(Params):
    def put(self, key, value):
      if key == "LanguageSetting":
        lock_available_during_write.append(bridge_lock_available())
      super().put(key, value)

  async def scenario():
    assert bridge_lock_available()
    task = asyncio.create_task(setupd.serve(
      ProbeParams(), TOKEN, lambda: {"Hyundai": [HKG]}, MemoryRecord(), lookup=lambda _: "127.0.0.1", port=port,
      window_open=lambda: params.get_bool("HioniqSetupOpen"),
    ))
    try:
      await until(lambda: _listening(port))
      assert await asyncio.wait_for(post(port), 5) == (200, {"ok": True, "written": WRITTEN})
      assert await asyncio.wait_for(task, 5) == "applied"
      assert lock_available_during_write == [False]
      assert bridge_lock_available()
    finally:
      if not task.done():
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
          await task

  asyncio.run(scenario())


def test_settings_pairing_expires_without_enabling_streaming_after_ui_restart(monkeypatch):
  params = Params()
  clock = Clock()
  monkeypatch.setattr(setupd.time, "monotonic", clock)
  params.put_int(setupd.PAIRING_WINDOW, int(clock.now) + setupd.PAIRING_WINDOW_S)
  restarted = Params()
  assert setupd.may_run(restarted, running=False)
  assert setupd.active_window(restarted) == setupd.PAIRING_WINDOW
  assert not restarted.get_bool("HioniqSetupOpen")
  assert not restarted.get_bool("HioniqBridgeEnabled")

  clock.now += setupd.PAIRING_WINDOW_S
  assert not setupd.may_run(restarted, running=True)
  assert not restarted.get_bool("HioniqBridgeEnabled")


@pytest.mark.parametrize("pairing_only", [False, True], ids=["first-run", "settings-pairing"])
def test_standalone_daemon_authorizes_the_current_window_and_token(tmp_path, pairing_only):
  params = device(enabled=not pairing_only, open_=not pairing_only)
  if pairing_only:
    params.put_int(setupd.PAIRING_WINDOW, int(time.monotonic()) + setupd.PAIRING_WINDOW_S)
  params.put("HioniqBridgeToken", TOKEN)
  port = free_port()

  # Select loopback and a free port, then run the same __main__ entry point as python -m.
  bootstrap = """
import runpy
import sys
from aiohttp import web
from openpilot.selfdrive.hioniq import bridged
from openpilot.selfdrive.hioniq_setup import cars
from openpilot.selfdrive.hioniq_setup.tests.rig import HKG

bridged.iface_ipv4 = lambda iface: "127.0.0.1"
cars.cached = lambda params: lambda: {"Hyundai": [HKG]}
tcp_site = web.TCPSite
web.TCPSite = lambda runner, host, port: tcp_site(runner, host, int(sys.argv[1]))
runpy.run_module("openpilot.selfdrive.hioniq_setup.setupd", run_name="__main__", alter_sys=True)
"""
  with subprocess.Popen([sys.executable, "-c", bootstrap, str(port)],
                        env={**os.environ, "CARROT_DATA_DIR": str(tmp_path)}) as daemon:
    async def scenario():
      await until(lambda: daemon.poll() is not None or _listening(port))
      assert daemon.poll() is None
      base = f"http://127.0.0.1:{port}/setup"
      async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as client:
        async with client.get(f"{base}/state", headers=AUTH) as response:
          assert response.status == (410 if pairing_only else 200)

        params.put("HioniqBridgeToken", "new-live-token")
        async with client.get(f"{base}/state", headers=AUTH) as response:
          assert response.status == 401
        current_auth = {"Authorization": "Bearer new-live-token"}
        async with client.get(f"{base}/state", headers=current_auth) as response:
          assert response.status == (410 if pairing_only else 200)
        async with client.post(f"{base}/apply", headers=current_auth, json=GOOD) as response:
          if pairing_only:
            assert (response.status, await response.json()) == (403, {"error": "pairing_only"})
          else:
            assert (response.status, await response.json()) == (200, {"ok": True, "written": WRITTEN})

    try:
      asyncio.run(scenario())
      if pairing_only:
        assert params.get("CarSelected3") != HKG
        assert not params.get_bool("HioniqBridgeEnabled")
        params.remove(setupd.PAIRING_WINDOW)
      assert daemon.wait(timeout=5) == 0
      assert not params.get_bool(setupd.SETUP_WINDOW)
      if not pairing_only:
        assert params.get("CarSelected3") == HKG
        assert IntroRecord(str(tmp_path / "state" / "intro.json")).done()
    finally:
      if daemon.poll() is None:
        daemon.kill()
