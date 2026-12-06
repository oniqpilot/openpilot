"""Launch only the provisioned isolated watchdog, and talk to its private LocalAPI."""
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from openpilot.selfdrive.remote_debug.session import SessionError
from openpilot.selfdrive.remote_debug.vehicle import boot_time

LAUNCHER = Path("/usr/local/libexec/oniq-remote-debug-enter")
NODE_TAG = "tag:oniq-diagnostics"
_PARENT_GUARD = """
import ctypes, os, signal, sys
if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(sys.argv[1]):
  os._exit(125)
os.execv(sys.argv[2], sys.argv[2:])
"""
DNS_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2,}ts\.net", re.ASCII)


def legacy_active():
  # Never open the legacy LocalAPI or manipulate its lock, processes or files.
  for comm in Path("/proc").glob("[0-9]*/comm"):
    try:
      if comm.read_text().strip() == "tailscaled":
        return True
    except FileNotFoundError:
      continue
  return False


def provisioned_launcher():
  try:
    info = LAUNCHER.stat()
    return stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
  except OSError:
    return False


def launch_isolated(directory, bins):
  if not provisioned_launcher():
    raise SessionError("isolation_unavailable")
  return subprocess.Popen(
    ["/usr/bin/sudo", "-n", LAUNCHER, directory, bins], stdin=subprocess.PIPE,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
  )


def _kill_command(proc):
  if proc.poll() is None:
    try:
      os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
      pass
  proc.wait(timeout=1)


class IsolatedSession:
  def __init__(self, directory, bins, guard, deadline, cancel, clock, *, fd_directory=Path("/proc/self/fd")):
    self.directory = directory
    self.socket = directory / "ts.sock"
    self.cli = bins / "tailscale"
    self.guard = guard
    self.deadline = deadline
    self.cancel = cancel
    self.clock = clock
    self.fd_directory = fd_directory
    self.last_ping = 0.0
    self.url = ""
    self.code = secrets.token_urlsafe(18)
    self.peer_record = directory / "peer"
    os.set_blocking(guard.stdin.fileno(), False)
    self._send(f"start {deadline:.6f}\n")

  def _send(self, line):
    data = line.encode("ascii")
    if os.write(self.guard.stdin.fileno(), data) != len(data):
      raise OSError("short watchdog command")

  def alive(self):
    if self.guard.poll() is not None:
      return False
    now = self.clock()
    if now - self.last_ping > 0.75:
      try:
        self._send("ping\n")
      except OSError:
        return False
      self.last_ping = now
    return True

  def _wait(self, finished, timeout, reason):
    until = min(self.deadline, self.clock() + timeout)
    while self.clock() < until and not self.cancel.is_set() and self.alive():
      if finished():
        return
      self.cancel.wait(0.05)
    raise SessionError(reason)

  def _start_command(self, *args, fd=None, stdout=None):
    command = [self.cli, f"--socket={self.socket}", *args]
    if sys.platform == "linux":
      command = [sys.executable, "-I", "-c", _PARENT_GUARD, str(os.getpid()), *command]
    return subprocess.Popen(command, stdin=subprocess.DEVNULL,
                            stdout=stdout if stdout is not None else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, pass_fds=() if fd is None else (fd,),
                            start_new_session=True, cwd=self.directory,
                            env={"PATH": "/usr/bin:/bin", "HOME": os.fspath(self.directory)})

  def _status_command(self, *args, timeout=3):
    with tempfile.TemporaryFile(dir=self.directory) as output:
      proc = self._start_command(*args, stdout=output)
      try:
        self._wait(lambda: proc.poll() is not None, timeout, "network_failed")
        if proc.returncode:
          raise SessionError("network_failed")
        output.seek(0)
        data = output.read(1_048_577)
        if len(data) > 1_048_576:
          raise SessionError("network_failed")
        return json.loads(data)
      finally:
        _kill_command(proc)

  def authenticate(self, key):
    self._wait(lambda: self.socket.is_socket(), 5, "isolation_unavailable")
    read_fd, write_fd = os.pipe()
    proc = None
    try:
      try:
        proc = self._start_command(
          "up", f"--auth-key=file:{self.fd_directory / str(read_fd)}", "--accept-dns=false", "--accept-routes=false",
          "--advertise-routes=", "--advertise-exit-node=false", "--exit-node=", "--ssh=false",
          "--netfilter-mode=off", "--hostname=oniq-diagnostics", "--timeout=25s", fd=read_fd,
        )
        # One bounded write (< PIPE_BUF). Pass only the inherited read end and close it for EOF.
        if os.write(write_fd, key) != len(key):
          raise SessionError("auth_failed")
      finally:
        key[:] = b"\0" * len(key)
        os.close(read_fd)
        os.close(write_fd)
      self._wait(lambda: proc.poll() is not None, 28, "auth_failed")
      if proc.returncode:
        raise SessionError("auth_failed")
    finally:
      if proc is not None:
        _kill_command(proc)

    result = self._status_command("status", "--json", "--peers=false")
    node = result.get("Self", {})
    host = node.get("DNSName", "").rstrip(".")
    if node.get("Tags") != [NODE_TAG]:
      raise SessionError("auth_failed")
    if result.get("BackendState") != "Running" or not DNS_NAME.fullmatch(host):
      raise SessionError("network_failed")
    self._send(f"arm {host} {self.code}\n")
    self._wait(lambda: (self.directory / "ready").exists(), 8, "network_failed")
    self.url = f"https://{host}/"

  def approved_peer(self):
    try:
      value = self.peer_record.read_text()
      return value if re.fullmatch(r"[0-9a-f]{16}", value) else ""
    except OSError:
      return ""

  def close(self):
    # Closing the control pipe revokes listener admission, then lets the guard attempt bounded logout.
    self.guard.stdin.close()
    try:
      self.guard.wait(timeout=5)
    except subprocess.TimeoutExpired:
      return False
    clean = (self.directory / "clean").exists() and not self.socket.exists()
    if clean:
      shutil.rmtree(self.directory)
    return clean


def join_isolated(bins, key, deadline, cancel, *, launch=launch_isolated, runtime=Path("/dev/shm"),
                  clock=boot_time, fd_directory=Path("/proc/self/fd")):
  if cancel.is_set():
    raise SessionError("cancelled")
  directory = Path(tempfile.mkdtemp(prefix="oniq-rd-", dir=runtime))
  try:
    guard = launch(directory, bins)
  except BaseException:
    shutil.rmtree(directory)
    raise
  session = None
  try:
    session = IsolatedSession(directory, bins, guard, deadline, cancel, clock, fd_directory=fd_directory)
    session.authenticate(key)
  except BaseException as exc:
    if session is None:
      guard.stdin.close()
      try:
        guard.wait(timeout=5)
      except subprocess.TimeoutExpired:
        raise SessionError("cleanup_failed") from None
      if directory.exists() and not (directory / "started").exists() and not (directory / "ts.sock").exists():
        shutil.rmtree(directory)
      else:
        raise SessionError("cleanup_failed") from None
    elif not session.close():
      if guard.poll() is not None and not (directory / "started").exists() and not session.socket.exists():
        shutil.rmtree(directory)
      else:
        raise SessionError("cleanup_failed") from None
    if isinstance(exc, OSError):
      raise SessionError("isolation_unavailable") from None
    raise
  return session
