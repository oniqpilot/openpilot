"""Private namespace entry point installed by the pilot provisioner.

Only stdin carries a diagnostics grant. EOF, an expired heartbeat/deadline, or
child exit closes the listener and reaps this session's process groups.
"""
import ctypes
from functools import partial
import fcntl
import hmac
import hashlib
import ipaddress
import http.cookies
import http.server
import json
import os
import resource
import secrets
import select
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

TAILNET_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
LEASE = 5
CONNECTED_PAGE = '<html lang="ko"><meta charset="utf-8"><title>원격 점검</title><h1>원격 점검</h1><p>기기 연결 정상</p></html>'
APPROVAL_PAGE = """<html lang="ko"><meta charset="utf-8"><title>원격 점검</title><h1>원격 점검</h1>
<form method="post" action="/"><label>진단 코드 <input name="code" type="password" autocomplete="off"
maxlength="40" required></label><button>연결</button></form></html>"""


def boot_time():
  return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def parent_guard(pid):
  # Called only before starting any threads. The kernel also covers SIGKILL of this watchdog.
  if sys.platform == "linux":
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != pid:  # PR_SET_PDEATHSIG
      os._exit(125)


def child_exited(proc):
  if sys.platform == "linux":
    # Keep the group leader PID reserved until teardown signals its group.
    return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
  return proc.poll() is not None


def kill_group(proc):
  if proc is None:
    return True
  try:
    os.killpg(proc.pid, signal.SIGKILL)
  except ProcessLookupError:
    pass
  try:
    proc.wait(timeout=1)
  except subprocess.TimeoutExpired:
    return False
  try:
    os.killpg(proc.pid, 0)
  except ProcessLookupError:
    return True
  return False


class Diagnostics(socketserver.UnixStreamServer):
  def __init__(self, path, host, grant, daemon_pid, deadline=float("inf")):
    self.host = host
    self.grant = grant
    self.deadline = deadline
    self.peer = ""
    self.token = ""
    self.revoked = threading.Event()
    self.daemon_pid = daemon_pid
    self.peer_record = Path(path).with_name("peer")
    self.connection = None
    self.connection_lock = threading.Lock()
    super().__init__(os.fspath(path), DiagnosticRequest)

  def get_request(self):
    conn, addr = super().get_request()
    conn.settimeout(0.35)
    with self.connection_lock:
      if self.revoked.is_set():
        conn.close()
        raise OSError("listener revoked")
      self.connection = conn
    return conn, addr

  def verify_request(self, conn, _addr):
    if not hasattr(socket, "SO_PEERCRED"):
      return True  # macOS fixture only
    pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return pid == self.daemon_pid and uid == os.getuid()

  def shutdown_request(self, request):
    with self.connection_lock:
      self.connection = None
      super().shutdown_request(request)

  def revoke(self):
    with self.connection_lock:
      self.revoked.set()
      if self.connection is not None:
        try:
          self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
          pass


class DiagnosticRequest(http.server.BaseHTTPRequestHandler):
  def log_message(self, *_):
    pass

  def _reply(self, status, body, *, cookie=None):
    content = body.encode()
    self.send_response(status)
    self.send_header("Content-Type", "text/html; charset=utf-8")
    self.send_header("Content-Length", str(len(content)))
    self.send_header("Cache-Control", "no-store")
    self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'none'")
    self.send_header("Referrer-Policy", "no-referrer")
    self.send_header("X-Content-Type-Options", "nosniff")
    if cookie:
      self.send_header("Set-Cookie", f"__Host-diagnostics={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict")
    self.end_headers()
    self.wfile.write(content)

  def address_string(self):
    return "serve"

  def _identity(self):
    if (self.server.revoked.is_set() or boot_time() >= self.server.deadline or self.headers.get_all("X-Forwarded-Host") != [self.server.host]
        or self.headers.get_all("X-Forwarded-Proto") != ["https"]):
      return ""
    # The Unix Serve proxy authenticates the user, strips spoofed identity and sets the peer address.
    logins = self.headers.get_all("Tailscale-User-Login", [])
    peers = self.headers.get_all("X-Forwarded-For", [])
    if len(logins) != 1 or not 0 < len(logins[0]) <= 200 or len(peers) != 1:
      return ""
    try:
      ip = ipaddress.ip_address(peers[0])
    except ValueError:
      return ""
    if not any(ip in network for network in TAILNET_NETWORKS):
      return ""
    return f"{ip} {logins[0]}"

  def do_GET(self):
    peer = self._identity()
    if self.path != "/" or not peer:
      return self._reply(403, "")
    cookies = http.cookies.SimpleCookie()
    try:
      cookies.load(self.headers.get("Cookie", ""))
    except http.cookies.CookieError:
      return self._reply(403, "")
    cookie = cookies.get("__Host-diagnostics")
    if self.server.token and peer == self.server.peer and cookie and cookie.value == self.server.token:
      return self._reply(200, CONNECTED_PAGE)
    return self._reply(200, APPROVAL_PAGE)

  def do_POST(self):
    peer = self._identity()
    if (self.path != "/" or not peer or self.headers.get_all("Origin") != [f"https://{self.server.host}"]
        or self.headers.get_all("Content-Type") != ["application/x-www-form-urlencoded"]
        or self.headers.get("Transfer-Encoding") is not None):
      return self._reply(403, "")
    try:
      lengths = self.headers.get_all("Content-Length", [])
      length = int(lengths[0]) if len(lengths) == 1 else 0
      if not 1 <= length <= 128:
        return self._reply(400, "")
      code = urllib.parse.parse_qs(self.rfile.read(length).decode("ascii"), max_num_fields=1).get("code", [""])[0]
    except (UnicodeError, ValueError, TimeoutError):
      return self._reply(400, "")
    if (not self.server.grant or self.server.revoked.is_set() or not code.isascii()
        or not hmac.compare_digest(code, self.server.grant)):
      return self._reply(403, "")
    self.server.grant = ""
    self.server.peer = peer
    self.server.peer_record.write_text(hashlib.sha256(peer.encode()).hexdigest()[:16])
    self.server.token = secrets.token_urlsafe(32)
    return self._reply(200, CONNECTED_PAGE, cookie=self.server.token)


def serve_ready(cli, host, target_url):
  try:
    result = subprocess.run([*cli, "serve", "status", "--json"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=0.6, check=True)
    active = json.loads(result.stdout)
  except (OSError, ValueError, subprocess.SubprocessError):
    return False
  if not isinstance(active, dict):
    return False
  target = f"{host}:443"
  for foreground in active.get("Foreground", {}).values():
    if (foreground.get("TCP", {}).get("443", {}).get("HTTPS") is True
        and foreground.get("Web", {}).get(target, {}).get("Handlers", {}).get("/", {}).get("Proxy") == target_url
        and not foreground.get("AllowFunnel") and not active.get("AllowFunnel")):
      return True
  return False


def supervise(directory, bins, lock_path):
  def interrupted(*_):
    raise InterruptedError

  signal.signal(signal.SIGTERM, interrupted)
  signal.signal(signal.SIGINT, interrupted)
  resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
  os.nice(5)
  with lock_path.open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    _run(directory, bins)


def _run(directory, bins):
  sock = directory / "ts.sock"
  state_dir = directory / "state"
  diagnostics_socket = directory / "diagnostics.sock"
  target_url = f"unix:{diagnostics_socket}"
  cli = [bins / "tailscale", f"--socket={sock}"]
  subprocess_options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
  daemon = serve = diagnostics = thread = None
  deadline = 0.0
  expires = boot_time() + LEASE
  pending = b""
  host = ""
  ready = False
  (directory / "started").touch(exist_ok=False)
  try:
    while boot_time() < expires and (not deadline or boot_time() < deadline):
      if (daemon and child_exited(daemon)) or (serve and child_exited(serve)):
        break
      if serve and not ready:
        if serve_ready(cli, host, target_url):
          (directory / "ready").touch()
          ready = True
      if not select.select([0], [], [], 0.10)[0]:
        continue
      frame = os.read(0, 512)
      if not frame:
        break
      pending += frame
      if len(pending) > 1024:
        break
      while b"\n" in pending:
        line, pending = pending.split(b"\n", 1)
        fields = line.decode("ascii").split(" ")
        if len(fields) == 2 and fields[0] == "start" and daemon is None:
          deadline = float(fields[1])
          if not boot_time() < deadline <= boot_time() + 7200:
            return
          state_dir.mkdir(mode=0o700)
          pid = os.getpid()
          daemon = subprocess.Popen(
            [bins / "tailscaled", "--tun=userspace-networking", "--state=mem:", f"--statedir={state_dir}",
             f"--socket={sock}", "--no-logs-no-support"], start_new_session=True, preexec_fn=partial(parent_guard, pid),
            **subprocess_options,
          )
        elif fields == ["ping"] and daemon is not None:
          expires = boot_time() + LEASE
        elif len(fields) == 3 and fields[0] == "arm" and daemon is not None and serve is None:
          host = fields[1]
          diagnostics = Diagnostics(diagnostics_socket, host, fields[2], daemon.pid, deadline)
          pid = os.getpid()
          serve = subprocess.Popen(
            [*cli, "serve", "--https=443", target_url], start_new_session=True,
            preexec_fn=partial(parent_guard, pid), **subprocess_options,
          )
          thread = threading.Thread(target=diagnostics.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
          thread.start()
        else:
          return
  except (OSError, ValueError, InterruptedError, subprocess.SubprocessError):
    pass
  finally:
    if diagnostics is not None:
      diagnostics.revoke()
      if thread is not None and thread.is_alive():
        diagnostics.shutdown()
      diagnostics.server_close()
    serve_gone = kill_group(serve)
    if daemon is not None and not child_exited(daemon):
      try:
        subprocess.run([*cli, "logout"], timeout=2, check=False, **subprocess_options)
      except (OSError, subprocess.TimeoutExpired):
        pass
    if kill_group(daemon) and serve_gone:
      sock.unlink(missing_ok=True)
      diagnostics_socket.unlink(missing_ok=True)
      shutil.rmtree(state_dir, ignore_errors=True)
      (directory / "clean").touch()


if __name__ == "__main__":
  private, binary, host_ns = sys.argv[1:]
  if os.getuid() == 0 or os.isatty(0) or os.readlink("/proc/self/ns/net") == host_ns:
    raise SystemExit(125)
  supervise(Path(private), Path(binary), Path("/data/tailscale/managed/session.lock"))
