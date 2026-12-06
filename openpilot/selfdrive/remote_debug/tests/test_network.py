import hashlib
import http.client
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from openpilot.selfdrive.remote_debug.network import join_isolated
from openpilot.selfdrive.remote_debug.session import SessionError
from openpilot.selfdrive.remote_debug.ns_watchdog import Diagnostics
from openpilot.selfdrive.remote_debug.vehicle import boot_time

HOST = "oniq-diagnostics.test.ts.net"
KEY = b"tskey-auth-synthetic-not-a-real-key"
GUARD = """
import sys
from pathlib import Path
from openpilot.selfdrive.remote_debug import ns_watchdog

ns_watchdog.LEASE = float(sys.argv[1])
ns_watchdog.supervise(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
"""
STUB = """
from pathlib import Path
import hashlib
import json
import os
import socket
import sys
import time

sock = Path(next(arg for arg in sys.argv if arg.startswith("--socket=")).split("=", 1)[1])
root = sock.parent
if Path(sys.argv[0]).name == "tailscaled":
  with socket.socket(socket.AF_UNIX) as server:
    server.bind(str(sock))
    server.listen()
    (root / "daemon_pid").write_text(str(os.getpid()))
    time.sleep(60)
elif "up" in sys.argv:
  fd = next(arg for arg in sys.argv if arg.startswith("--auth-key=file:")).split("file:", 1)[1]
  with open(fd, "rb") as reader:
    auth = reader.read()
    eof = not reader.read(1)
  safe = eof and auth not in os.fsencode(str(sys.argv)) and auth not in os.fsencode(str(os.environ))
  (root / "key-check").write_text(hashlib.sha256(auth).hexdigest() if safe else "exposed")
  print(auth)
elif "logout" in sys.argv:
  (root.parent / "logout").write_text("offline")
  raise SystemExit(1)
elif "serve" in sys.argv and "status" in sys.argv:
  if not (root / "serve").exists():
    print("null")
  else:
    target = (root / "serve").read_text()
    print(json.dumps({"Foreground": {"token": {"TCP": {"443": {"HTTPS": True}}, "Web": {
      "oniq-diagnostics.test.ts.net:443": {"Handlers": {"/": {"Proxy": target}}}
    }}}}))
elif "serve" in sys.argv:
  time.sleep(0.18)
  (root / "serve").write_text(sys.argv[-1])
  time.sleep(60)
elif "status" in sys.argv:
  print(json.dumps({"BackendState": "Running", "Self": {"DNSName": "oniq-diagnostics.test.ts.net.", "Tags": ["tag:oniq-diagnostics"]}}))
"""


@pytest.mark.parametrize("loss", ["stop", "watchdog", "untagged"])
def test_inherited_auth_pipe_and_offline_logout(loss, capfd):
  with tempfile.TemporaryDirectory(dir="/tmp", prefix="rd-test-") as temporary:
    root = Path(temporary)
    bins = root / "bin"
    bins.mkdir()
    for binary in ("tailscale", "tailscaled"):
      stub = bins / binary
      content = STUB.replace("tag:oniq-diagnostics", "tag:unapproved") if loss == "untagged" else STUB
      stub.write_text(f"#!{sys.executable}\n" + content)
      stub.chmod(0o700)

    def launch(directory, binaries):
      return subprocess.Popen([sys.executable, "-c", GUARD, "1.5", directory, binaries, root / "lock"],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              start_new_session=True)

    key = bytearray(KEY)
    def join():
      return join_isolated(bins, key, boot_time() + 20, threading.Event(), launch=launch, runtime=root,
                           fd_directory=Path("/proc/self/fd" if sys.platform == "linux" else "/dev/fd"))

    if loss == "untagged":
      with pytest.raises(SessionError, match="auth_failed"):
        join()
      assert not list(root.glob("oniq-rd-*"))
      assert (root / "logout").exists()
      return
    session = join()
    pid = int((session.directory / "daemon_pid").read_text())
    try:
      assert not any(key)
      assert (session.directory / "key-check").read_text() == hashlib.sha256(KEY).hexdigest()
      assert session.url == f"https://{HOST}/"
      assert session.alive()
      for file in session.directory.rglob("*"):
        if file.is_file():
          assert KEY not in file.read_bytes()
      if loss == "watchdog":
        session.guard.wait(timeout=4)
      assert session.close()
      assert not session.directory.exists()
      with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
      assert (root / "logout").read_text() == "offline"
      assert "tskey-auth" not in str(capfd.readouterr())
    finally:
      if session.guard.poll() is None:
        session.close()


class UnixHttp(http.client.HTTPConnection):
  def __init__(self, path):
    super().__init__("localhost", timeout=2)
    self._path = path

  def connect(self):
    self.sock = socket.socket(socket.AF_UNIX)
    self.sock.settimeout(2)
    self.sock.connect(self._path)


def test_diagnostics_code_bound_to_origin_and_peer():
  with tempfile.TemporaryDirectory(dir="/tmp", prefix="rd-diag-") as directory:
    path = str(Path(directory) / "app.sock")
    http = Diagnostics(path, HOST, "fixture-code", os.getpid())
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    headers = {"X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.9",
               "Tailscale-User-Login": "fixture@example.invalid", "Origin": f"https://{HOST}",
               "Content-Type": "application/x-www-form-urlencoded"}

    def call(method, headers, body=None):
      client = UnixHttp(path)
      try:
        client.request(method, "/", body, headers)
        res = client.getresponse()
        return res.status, res.getheader("Set-Cookie"), res.read().decode()
      finally:
        client.close()

    try:
      assert call("GET", {})[0] == 403
      assert "진단 코드" in call("GET", headers)[2]
      assert call("POST", {**headers, "Origin": "https://foreign.example"}, "code=fixture-code")[0] == 403
      status, cookie, page = call("POST", headers, "code=fixture-code")
      assert status == 200 and "기기 연결 정상" in page
      assert call("POST", headers, "code=fixture-code")[0] == 403
      headers["Cookie"] = cookie.split(";", 1)[0]
      assert "기기 연결 정상" in call("GET", headers)[2]
      assert "기기 연결 정상" not in call("GET", {**headers, "X-Forwarded-For": "100.64.0.10"})[2]
      assert http.peer_record.read_text() == hashlib.sha256(b"100.64.0.9 fixture@example.invalid").hexdigest()[:16]
      http.revoke()
      # Revocation closes admission without waiting for a client timeout.
      assert http.revoked.is_set()
    finally:
      http.shutdown()
      http.server_close()
      thread.join()


def test_guard_closes_open_request_on_revocation():
  with tempfile.TemporaryDirectory(dir="/tmp", prefix="rd-diag-") as directory:
    path = str(Path(directory) / "app.sock")
    http = Diagnostics(path, HOST, "fixture-code", os.getpid())
    worker = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    worker.start()
    try:
      with socket.socket(socket.AF_UNIX) as stalled:
        stalled.settimeout(1)
        stalled.connect(path)
        stalled.sendall(b"GET / HTTP/1.1\r\n")
        limit = time.monotonic() + 0.2
        while http.connection is None and time.monotonic() < limit:
          time.sleep(0.005)
        assert http.connection is not None
        http.revoke()
        assert stalled.recv(1024) == b""
    finally:
      http.shutdown()
      http.server_close()
      worker.join()
