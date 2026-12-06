"""Device process for setup RPCs, owner intent and session lifetime."""
import fcntl
import os
import resource
import selectors
import socketserver
import stat
import threading

from openpilot.selfdrive.remote_debug.install import Installer
from openpilot.selfdrive.remote_debug.network import join_isolated, legacy_active
from openpilot.selfdrive.remote_debug.protocol import (
  LOCAL_COMMANDS, OWNER_SOCKET, ROOT, SOCKET_PATH, STATUS_PARAM, WEB_COMMANDS, peer_uid, read_frame, send_frame,
)
from openpilot.selfdrive.remote_debug.session import ACTIVE, Audit, Supervisor
from openpilot.selfdrive.remote_debug.vehicle import boot_time, session_admissible


class _Handler(socketserver.BaseRequestHandler):
  def handle(self):
    self.request.settimeout(0.7)
    try:
      if peer_uid(self.request) != os.getuid():
        return
      message = read_frame(self.request)
      command = message.get("command")
      result = (self.server.dispatch(message) if isinstance(command, str) and command in self.server.allowed
                else {"ok": False, "reason": "unauthorized"})
      send_frame(self.request, result)
    except (ValueError, OSError, RuntimeError):
      pass


class RpcServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
  daemon_threads = True
  request_queue_size = 4

  def __init__(self, path, allowed, dispatch):
    self.path = path
    self.allowed = allowed
    self.dispatch = dispatch
    self.slots = threading.BoundedSemaphore(4)
    path.unlink(missing_ok=True)  # The manager lifetime lock excludes another owner.
    super().__init__(os.fspath(path), _Handler)
    path.chmod(0o600)

  def process_request(self, request, client_address):
    if not self.slots.acquire(blocking=False):
      self.shutdown_request(request)
      return
    try:
      super().process_request(request, client_address)
    except Exception:
      self.slots.release()
      raise

  def process_request_thread(self, request, client_address):
    try:
      super().process_request_thread(request, client_address)
    finally:
      self.slots.release()

  def server_close(self):
    super().server_close()
    self.path.unlink(missing_ok=True)

  def handle_error(self, _request, _address):
    # Never send command frames, credential arguments or exception context to a logger.
    pass


def _is_private_directory(path):
  info = path.lstat()
  return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def main():
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.vehicle_parked import car_state_fresh
  from openpilot.selfdrive.hioniq.parked_update import ignition_status

  owner = os.getppid()
  if owner == 1 or not _is_private_directory(ROOT):
    return
  resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
  os.nice(5)
  lock_fd = os.open(ROOT / "manager.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
  with os.fdopen(lock_fd, "r+") as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      return
    params = Params("/dev/shm/params")
    params.remove(STATUS_PARAM)
    sm = messaging.SubMaster(["deviceState", "pandaStates", "carState"])
    allowed_until = 0.0

    def can_approve():
      return boot_time() < allowed_until

    supervisor = Supervisor(Installer(ROOT), join_isolated, can_approve, Audit(ROOT / "audit.jsonl"),
                            legacy_active=legacy_active)
    previous = {}
    last_publish = 0.0
    try:
      with (RpcServer(SOCKET_PATH, WEB_COMMANDS, supervisor.command) as web,
            RpcServer(OWNER_SOCKET, LOCAL_COMMANDS, supervisor.command) as mici,
            selectors.DefaultSelector() as selector):
        for server in (web, mici):
          selector.register(server, selectors.EVENT_READ)
        while os.getppid() == owner:
          sm.update(0)
          now = boot_time()
          eligible = session_admissible(sm, ignition_status, car_state_fresh, int(now * 1e9))
          allowed_until = now + 0.20 if eligible else 0.0
          local = supervisor.local_status()
          public = {key: local[key] for key in ("state", "reason", "deadline", "pairing_code") if key in local}
          public["can_approve"] = eligible
          live = public["state"] in ACTIVE or "pairing_code" in public
          if public != previous or (live and now - last_publish >= 1):
            params.put(STATUS_PARAM, {**public, "stamp": now})
            previous = public
            last_publish = now
          for event, _mask in selector.select(timeout=0.10):
            event.fileobj.handle_request()
    except KeyboardInterrupt:
      pass
    finally:
      supervisor.close()
      params.remove(STATUS_PARAM)
