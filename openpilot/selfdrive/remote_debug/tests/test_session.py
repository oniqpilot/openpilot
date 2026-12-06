import json
import os
import selectors
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.remote_debug.install import Cancelled
from openpilot.selfdrive.remote_debug.manager import RpcServer
from openpilot.selfdrive.remote_debug.protocol import LOCAL_COMMANDS, WEB_COMMANDS, request
from openpilot.selfdrive.remote_debug.session import SESSION_SECONDS, Audit, Supervisor
from openpilot.selfdrive.remote_debug.vehicle_gate import Capability, Signal, VehicleEvidence, VehicleGate


class Installer:
  def __init__(self, installed=True):
    self.path = Path("/test/bin") if installed else None
    self.installing = threading.Event()
    self.entered = threading.Event()

  def installed(self):
    return self.path

  def install(self, cancel, update):
    update("downloading", 42)
    self.entered.set()
    while self.installing.is_set():
      if cancel.wait(0.01):
        raise Cancelled()
    self.path = Path("/test/bin")

  def remove(self):
    self.path = None


class Connection:
  url = "https://oniq-diagnostics.test.ts.net/"
  code = "app-only-test-code"

  def __init__(self):
    self.running = True
    self.closed = 0

  def alive(self):
    return self.running

  def approved_peer(self):
    return ""

  def close(self):
    self.closed += 1
    return True


def eventually(check):
  until = time.monotonic() + 3
  while time.monotonic() < until:
    if result := check():
      return result
    time.sleep(0.01)
  pytest.fail("condition did not become true")


def harness(*, installed=True, join=None, legacy=lambda: False):
  env = SimpleNamespace(clock=100.0, parked=True, audit=[], installer=Installer(installed), connection=Connection())
  env.manager = Supervisor(env.installer, join or (lambda *_: env.connection),
                           lambda: env.parked, lambda *args: env.audit.append(args),
                           lambda: env.clock, legacy_active=legacy)
  return env


def run(env, operation, **message):
  return env.manager.command({"command": operation, **message})


def pair(env):
  env.clock += 4
  result = run(env, "challenge")
  assert result["ok"]
  assert not run(env, "claim", challenge=result["challenge"])["ok"]
  assert not run(env, "local_approve", code="invalid")["ok"]
  assert run(env, "local_approve", code=result["code"])["ok"]
  token = run(env, "claim", challenge=result["challenge"])["token"]
  assert not run(env, "claim", challenge=result["challenge"])["ok"]
  return token


def test_absent_off_and_authorization():
  env = harness(installed=False)
  assert env.manager.local_status()["state"] == "absent"
  assert not run(env, "install")["ok"]
  assert not run(env, "status")["ok"]
  assert run(env, "local_stop")["state"] == "absent"
  env.parked = False
  assert run(env, "challenge")["reason"] == "park_required"
  env.parked = True
  token = pair(env)
  assert run(env, "status", token=token)["state"] == "absent"
  assert not run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  assert env.connection.closed == 0


def test_install_cancel_retry_and_remove():
  env = harness(installed=False)
  token = pair(env)
  env.installer.installing.set()
  assert run(env, "install", token=token)["ok"]
  assert env.installer.entered.wait(1)
  assert run(env, "cancel", token=token)["ok"]
  eventually(lambda: run(env, "status", token=token)["state"] == "absent")
  env.installer.installing.clear()
  assert run(env, "install", token=token)["ok"]
  eventually(lambda: run(env, "status", token=token)["state"] == "key_required")
  assert run(env, "remove", token=token)["ok"]
  eventually(lambda: run(env, "status", token=token)["state"] == "absent")


def test_stop_during_join_and_one_use():
  entered, finish = threading.Event(), threading.Event()
  connection = Connection()
  keys = []

  def delayed_join(_bins, key, _deadline, cancel):
    keys.append(key)
    entered.set()
    assert cancel.wait(1)
    assert finish.wait(1)
    return connection

  env = harness(join=delayed_join)
  token = pair(env)
  assert run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  assert entered.wait(1)
  assert run(env, "stop", token=token)["state"] == "stopping"
  assert run(env, "local_stop")["state"] == "stopping"
  assert not run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  finish.set()
  eventually(lambda: env.manager.local_status()["state"] == "off")
  assert connection.closed == 1
  assert not any(keys[0])
  assert "tskey-auth" not in repr(env.audit)
  assert not run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]


@pytest.mark.parametrize("trigger", ["watchdog", "expired", "local_stop"])
def test_onroad_stays_connected_then_full_stop(trigger):
  env = harness()
  token = pair(env)
  assert run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  eventually(lambda: env.manager.local_status()["state"] == "connected")
  assert run(env, "status", token=token)["remaining_seconds"] == SESSION_SECONDS
  env.parked = False
  assert env.manager.local_status()["state"] == "connected"
  assert run(env, "status", token=token)["diagnosis_url"] == env.connection.url
  assert "diagnosis_code" not in env.manager.local_status()
  if trigger == "watchdog":
    env.connection.running = False
  elif trigger == "expired":
    env.clock += SESSION_SECONDS + 1
  else:
    run(env, "local_stop")
  eventually(lambda: env.manager.local_status()["state"] == "off")
  assert env.connection.closed == 1


def test_paired_approval_cannot_cross_ignition_or_adopt_legacy():
  env = harness(legacy=lambda: True)
  token = pair(env)
  env.parked = False
  assert not run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  env.parked = True
  token = pair(env)
  assert run(env, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  eventually(lambda: env.manager.local_status()["reason"] == "legacy_active")
  assert env.connection.closed == 0


def test_private_socket_command_scope():
  # Darwin sockaddr_un has a short path; pytest's temp directory may exceed it.
  import tempfile
  with tempfile.TemporaryDirectory(dir="/tmp", prefix="rd-rpc-") as directory:
    path = Path(directory)
    env = harness()
    for kind, commands in (("web", WEB_COMMANDS), ("owner", LOCAL_COMMANDS)):
      with RpcServer(path / kind, commands, env.manager.command) as server, selectors.DefaultSelector() as selector:
        assert (path / kind).stat().st_mode & 0o777 == 0o600
        stop = threading.Event()
        selector.register(server, selectors.EVENT_READ)

        def serve(stop=stop, selector=selector, server=server):
          while not stop.is_set():
            if selector.select(0.02):
              server.handle_request()

        thread = threading.Thread(target=serve)
        thread.start()
        try:
          result = request("challenge", path=path / kind)
          assert result["ok"] == (kind == "web")
          result = request("local_stop", path=path / kind)
          assert result["ok"] == (kind == "owner")
        finally:
          stop.set()
          thread.join()
    assert os.listdir(directory) == []


def test_vehicle_admission_is_fresh_and_separate_from_maintenance():
  now = 4_000_000_000
  gate = VehicleGate(lambda: (), clock=lambda: now)

  def apply(ignition, card=None):
    with gate._changed:
      gate._last_poll_ns = now
      gate._set_evidence(VehicleEvidence(onroad=Signal(False, now, 1_000_000_000),
                                         ignition=ignition, card_park=card), now)

  off = Signal(False, now, 1_000_000_000)
  apply(off)
  assert gate.permits_session_setup()
  assert not gate.snapshot().permits(Capability.PARKED_MAINTENANCE)
  apply(None)
  assert not gate.permits_session_setup()
  apply(Signal(True, now, 1_000_000_000))
  assert not gate.permits_session_setup()
  apply(off, Signal(False, now, 100_000_000))
  assert not gate.permits_session_setup()
  apply(off)
  now += 1_000_000_001
  assert not gate.permits_session_setup()


@pytest.mark.parametrize("abort", ["cancel", "stop"])
@pytest.mark.parametrize("expire_by", ["time", "vehicle"])
def test_install_progress_and_abort_survive_approval_expiry(abort, expire_by):
  env = harness(installed=False)
  token = pair(env)
  env.installer.installing.set()
  assert run(env, "install", token=token)["ok"]
  assert env.installer.entered.wait(1)
  if expire_by == "time":
    env.clock += 181
  else:
    env.parked = False
  assert run(env, "status", token=token)["progress"] == 42
  assert not run(env, abort, token="unapproved")["ok"]
  assert run(env, abort, token=token)["ok"]
  eventually(lambda: env.manager.local_status()["state"] == "absent")
  env.parked = True
  assert not run(env, "install", token=token)["ok"]


def test_manager_restart_invalidates_paired_setup():
  old = harness()
  token = pair(old)
  assert run(old, "status", token=token)["ok"]
  restarted = harness()
  assert not run(restarted, "status", token=token)["ok"]
  assert not run(restarted, "connect", token=token, key="tskey-auth-examplekey")["ok"]
  assert restarted.manager.local_status()["state"] == "off"


def test_bounded_private_audit(tmp_path):
  path = tmp_path / "audit.jsonl"
  audit = Audit(path, lambda: 100.0)
  for index in range(140):
    audit("test_event", str(index))
  records = [json.loads(line) for line in path.read_text().splitlines()]
  assert len(records) == 128
  assert records[-1] == {"boot_seconds": 100, "event": "test_event", "reason": "139"}
  assert path.stat().st_mode & 0o777 == 0o600
  assert not path.with_suffix(".tmp").exists()
