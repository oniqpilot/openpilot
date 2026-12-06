"""Exercise production manager and UI entry-point wiring without device libraries."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

OPENPILOT = Path(__file__).resolve().parents[3]


def load_function(path, name, namespace):
  tree = ast.parse(path.read_text(encoding="utf-8"))
  method = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
  exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
  return namespace[name]


@pytest.mark.parametrize(("tici", "device", "big", "config", "expected"), [
  (True, "mici", None, True, True),
  (True, "mici", "1", True, False),
  (True, "mici", None, False, False),
  (True, "tici", None, True, False),
  (True, "tizi", None, True, False),
  (False, "mici", None, True, False),
])
def test_service_admission_requires_mici(tici, device, big, config, expected):
  path = OPENPILOT / "system/manager/process_config.py"
  ns = {"TICI": tici, "HARDWARE": SimpleNamespace(get_device_type=lambda: device),
        "os": SimpleNamespace(getenv=lambda _: big, path=SimpleNamespace(isfile=lambda _: config))}
  admission = load_function(path, "remote_debug_provisioned", ns)
  assert admission(False, None, None) is expected
  for name in ("oniq_remote_debug", "oniq_remote_debug_setup"):
    assert f'PythonProcess("{name}", ' in path.read_text()
    assert "remote_debug_provisioned" in next(line for line in path.read_text().splitlines() if f'PythonProcess("{name}"' in line)


@pytest.mark.parametrize("ignition_on", [False, True])
def test_manager_pairing_uses_live_vehicle_gate(tmp_path, monkeypatch, ignition_on):
  import os
  import tempfile
  from concurrent.futures import ThreadPoolExecutor
  from threading import Event

  from openpilot.selfdrive.remote_debug import manager
  from openpilot.selfdrive.remote_debug.protocol import request
  from openpilot.selfdrive.remote_debug.vehicle_gate import Signal, VehicleEvidence, VehicleGate, boot_time_ns

  stop = Event()
  ready = Event()
  stamp = boot_time_ns()
  offroad = Signal(False, stamp, 5_000_000_000)
  ignition = Signal(ignition_on, stamp, 5_000_000_000)
  gate = VehicleGate(lambda: (VehicleEvidence(onroad=offroad, ignition=ignition),))
  params = SimpleNamespace(put=lambda *_: ready.set(), remove=lambda *_: None)
  parent = os.getpid()
  os_stub = SimpleNamespace(getppid=lambda: 1 if stop.is_set() else parent, fspath=os.fspath, getuid=os.getuid)
  monkeypatch.setattr(manager, "os", os_stub)
  monkeypatch.setattr(manager, "ROOT", tmp_path)

  # Darwin's sockaddr_un may be shorter than pytest's temporary directory path.
  with tempfile.TemporaryDirectory(dir="/tmp", prefix="rd-wire-") as sockets, gate, ThreadPoolExecutor(1) as pool:
    web_socket = Path(sockets) / "web.sock"
    monkeypatch.setattr(manager, "SOCKET_PATH", web_socket)
    monkeypatch.setattr(manager, "OWNER_SOCKET", Path(sockets) / "owner.sock")
    assert gate.wait_for_change(0, timeout=1).ignition is ignition_on
    serving = pool.submit(manager._serve, parent, params, gate)
    try:
      assert ready.wait(2)
      response = request("challenge", path=web_socket)
      assert response["ok"] is not ignition_on
      if ignition_on:
        assert response["reason"] == "park_required"
      else:
        assert response["code"].isdigit()
    finally:
      stop.set()
      serving.result(timeout=2)
