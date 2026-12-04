"""The daemon as the manager runs it: its own process, under this test's OPENPILOT_PREFIX (msgq and Params), "wlan0"
injected as 127.0.0.1, and a car stand-in from ionview's publish_log.py playing the IONIQ 9 seg40 log."""
import json
import os
import random
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import websocket

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params

# Local-only inputs, from the environment so no machine path or car id lands in this public repo:
# IONVIEW_REPO = an ionview checkout (its bridge/tools/publish_log.py), IONVIEW_SEG40 = the IONIQ 9 seg40 rlog.
IONVIEW = Path(os.environ.get("IONVIEW_REPO", "/nonexistent"))
PUBLISH_LOG = IONVIEW / "bridge" / "tools" / "publish_log.py"
SEG40 = Path(os.environ.get("IONVIEW_SEG40", "/nonexistent"))


def _free_port() -> int:
  for port in random.sample(range(8851, 9000), 149):  # random: xdist workers pick at the same time
    with socket.socket() as s:
      try:
        s.bind(("127.0.0.1", port))
      except OSError:
        continue
      return port
  raise RuntimeError("no free port in 8851..8999")


def _daemon(tmp_path: Path, port: int, **overrides) -> tuple[subprocess.Popen, Path]:
  args = ", ".join(f"{k}={v!r}" for k, v in {"port": port, **overrides}.items())
  code = f"from openpilot.selfdrive.ionview import bridged; bridged.main(lookup=lambda iface: '127.0.0.1', {args})"
  out = tmp_path / "daemon.log"
  with out.open("w") as log:
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=BASEDIR, stdout=log, stderr=subprocess.STDOUT)
  return proc, out


def _status(timeout_s: float, until) -> dict:
  params = Params()
  deadline = time.monotonic() + timeout_s
  status = None
  while time.monotonic() < deadline:
    status = params.get("IonviewBridgeStatus")
    if status is not None and until(status):
      return status
    time.sleep(0.05)
  raise AssertionError(f"status never matched, last {status}")


def _stop(proc: subprocess.Popen) -> float:
  t0 = time.monotonic()
  proc.send_signal(signal.SIGINT)
  proc.wait(timeout=5)
  return time.monotonic() - t0


def test_a_cpu_trip_latches_stays_alive_and_exits_0_on_sigint(tmp_path):
  proc, out = _daemon(tmp_path, _free_port(), cpu_limit=0.0, cpu_window_s=0.3, check_s=0.1)
  try:
    status = _status(20, lambda s: s["state"] == "cpu")
    assert status["clients"] == 0
    assert Params().get_bool("IonviewBridgeTripped")
    time.sleep(1.0)
    assert proc.poll() is None, "never exits on its own: the manager stops it"
    took = _stop(proc)
  finally:
    proc.kill()
  assert proc.returncode == 0
  assert took < 0.5
  assert Params().get("IonviewBridgeStatus")["state"] == "cpu", "kept for the screen until the next manager start"
  assert out.read_text().count("CPU") == 1, out.read_text()


@pytest.mark.skipif(not PUBLISH_LOG.exists(), reason="set IONVIEW_REPO to an ionview checkout (bridge/tools/publish_log.py)")
@pytest.mark.skipif(not SEG40.exists(), reason="set IONVIEW_SEG40 to the IONIQ 9 seg40 rlog")
def test_end_to_end_seg40_reaches_a_tokened_client_and_rejects_one_without(tmp_path):
  port = _free_port()
  proc, out = _daemon(tmp_path, port)
  publisher = None
  try:
    status = _status(30, lambda s: s["state"] == "serving")
    assert status["addr"] == "127.0.0.1" and status["port"] == port and status["clients"] == 0
    token = Params().get("IonviewBridgeToken")
    assert token

    with pytest.raises(websocket.WebSocketBadStatusException) as rejected:
      websocket.create_connection(f"ws://127.0.0.1:{port}/", timeout=5)
    assert rejected.value.status_code == 401
    with pytest.raises(websocket.WebSocketBadStatusException) as wrong:
      websocket.create_connection(f"ws://127.0.0.1:{port}/?token=x{token}", timeout=5)
    assert wrong.value.status_code == 401

    ws = websocket.create_connection(f"ws://127.0.0.1:{port}/?token={token}", timeout=5)
    assert _status(5, lambda s: s["clients"] == 1)["state"] == "serving"

    env = {**os.environ, "PYTHONPATH": os.pathsep.join([BASEDIR, str(IONVIEW / "bridge")])}
    publisher = subprocess.Popen([sys.executable, str(PUBLISH_LOG), str(SEG40), "--start", "3.5", "--seconds", "4", "--wait", "0.3"],
                                 cwd=BASEDIR, stdout=subprocess.PIPE, text=True, env=env)
    assert publisher.stdout.readline().strip() == "ready"

    frames = []
    ws.settimeout(3)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
      try:
        frames.append(json.loads(ws.recv()))
      except websocket.WebSocketTimeoutException:
        break
    assert publisher.wait(timeout=10) == 0
    assert len(frames) >= 60, f"{len(frames)} frames: 20 Hz over 4 s"
    assert sum("rearZones" in f for f in frames) > 50
    assert _status(5, lambda s: True)["clients"] == 1

    took = _stop(proc)
    ws.close()
  finally:
    proc.kill()
    if publisher is not None:
      publisher.kill()
      publisher.wait()
      publisher.stdout.close()
  assert proc.returncode == 0
  assert took < 0.5, "gone within one manager tick, client connected"
  assert Params().get("IonviewBridgeStatus") is None, "a clean stop leaves no stale serving status"
  assert token not in out.read_text(), "the token is never logged"
