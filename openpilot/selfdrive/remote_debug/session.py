"""Owner authorization and a serialized install/join/stop lifecycle."""
import hmac
import json
import math
import os
import re
import secrets
import threading
from pathlib import Path

from openpilot.selfdrive.remote_debug.install import Cancelled, InstallError
from openpilot.selfdrive.remote_debug.vehicle import boot_time

SESSION_SECONDS = 7200
PAIR_SECONDS = 90
SETUP_SECONDS = 180
AUTH_KEY = re.compile(r"tskey-auth-[A-Za-z0-9_-]{8,500}", re.ASCII)
ACTIVE = frozenset({"joining", "connected", "stopping"})
INSTALLING = frozenset({"downloading", "verifying"})


class SessionError(Exception):
  """The argument is a fixed reason code, never process output."""


class Audit:
  def __init__(self, path: Path, clock=boot_time):
    self.path = path
    self.clock = clock

  def __call__(self, event: str, reason: str = ""):
    try:
      lines = []
      if self.path.exists():
        with self.path.open("rb") as stream:
          size = stream.seek(0, os.SEEK_END)
          stream.seek(max(0, size - 16384))
          lines = stream.read(16384).splitlines()[-127:]
      record = json.dumps({"boot_seconds": int(self.clock()), "event": event, "reason": reason}).encode()
      pending = self.path.with_suffix(".tmp")
      with open(pending, "wb", opener=_private_open) as stream:
        stream.write(b"\n".join([*lines, record]) + b"\n")
      pending.replace(self.path)
    except OSError:
      pass


def _private_open(path, flags):
  return os.open(path, flags | os.O_NOFOLLOW, 0o600)


class Supervisor:
  def __init__(self, installer, join, can_approve, audit, clock=boot_time, *, legacy_active=lambda: False):
    self.installer = installer
    self.join = join
    self.can_approve = can_approve
    self.audit = audit
    self.clock = clock
    self.legacy_active = legacy_active
    self.lock = threading.Lock()
    self.installed = installer.installed() is not None
    self.state = self._off()
    self.reason = ""
    self.progress = 0
    self.operation_id = 0
    self.deadline = 0.0
    self.pair = None
    self.pair_approved = False
    self.next_challenge = 0.0
    self.token = ""
    self.token_expiry = 0.0
    self.connect_used = False
    self.cancel = threading.Event()
    self.worker = None
    self.session = None
    self.peer_recorded = False
    self.audit("manager_started")

  def _off(self):
    return "off" if self.installed else "absent"

  def _clear_pair(self):
    self.pair = None
    self.pair_approved = False

  def _tick(self):
    now = self.clock()
    if self.pair and (now >= self.pair[2] or not self.can_approve()):
      self._clear_pair()
    if not self.connect_used and self.token and not self.can_approve():
      self.token_expiry = min(now, self.token_expiry)
    # An in-flight operation retains its authenticated status and abort rights
    # even after its approval for new work has expired.
    if now >= self.token_expiry and self.worker is None:
      self.token = ""
    if self.state in ("joining", "connected"):
      if now >= self.deadline:
        self._stop("expired")
      elif self.state == "joining" and not self.can_approve():
        self._stop("park_required")
      elif self.session is not None and not self.session.alive():
        self._stop("watchdog")
      elif self.session is not None and not self.peer_recorded and (peer := self.session.approved_peer()):
        self.peer_recorded = True
        self.audit("diagnostic_peer_approved", peer)

  def _snapshot(self, local=False):
    state = self.state
    if state == "off" and self.token and not self.connect_used and not local:
      state = "key_required" if self.reason in ("", "key_required", "auth_failed") else "off"
    result = {"ok": True, "state": state, "operation_id": self.operation_id, "progress": self.progress,
              "reason": self.reason, "remaining_seconds": max(0, math.ceil(self.deadline - self.clock())) if state in ACTIVE else 0}
    if local:
      if self.pair and not self.pair_approved:
        result["pairing_code"] = self.pair[1]
      result["deadline"] = self.deadline if state in ACTIVE else 0
    else:
      result["needs_approval"] = self.connect_used and state not in ACTIVE
      if state == "connected" and self.session is not None:
        result.update(diagnosis_url=self.session.url, diagnosis_code=self.session.code)
    return result

  def local_status(self):
    with self.lock:
      self._tick()
      return self._snapshot(local=True)

  @staticmethod
  def _deny(reason):
    return {"ok": False, "reason": reason}

  def _new_pair(self):
    now = self.clock()
    if self.worker is not None or self.pair or now < self.next_challenge:
      return self._deny("busy")
    self.next_challenge = now + 3
    if not self.can_approve():
      return self._deny("park_required")
    challenge = secrets.token_urlsafe(24)
    code = f"{secrets.randbelow(1_000_000):06d}"
    self.pair = (challenge, code, now + PAIR_SECONDS)
    return {"ok": True, "challenge": challenge, "code": code}

  def _claim(self, challenge):
    if not self.pair or not _matches(self.pair[0], challenge):
      return self._deny("unauthorized")
    if not self.pair_approved:
      return self._deny("approval_required")
    self._clear_pair()
    self.token = secrets.token_urlsafe(32)
    self.token_expiry = self.clock() + SETUP_SECONDS
    self.connect_used = False
    self.reason = ""
    return {"ok": True, "token": self.token}

  def _begin(self, state, target, *args):
    self.operation_id += 1
    self.reason = ""
    self.progress = 0
    self.state = state
    self.cancel = threading.Event()
    self.worker = threading.Thread(target=target, args=args, daemon=True, name="remote-debug-operation")
    self.worker.start()

  def _stop(self, reason):
    self._clear_pair()
    if self.worker is None and self.state == "failed":
      return self._deny("cleanup_failed")
    if self.worker is None:
      self.token = ""
      self.reason = reason
    elif self.state != "stopping":
      self.reason = reason
      self.cancel.set()
      self.state = "stopping"
    return self._snapshot(local=True)

  def _set_progress(self, state, progress):
    with self.lock:
      if not self.cancel.is_set():
        self.state = state
        self.progress = progress

  def _install(self):
    reason = ""
    try:
      self.installer.install(self.cancel, self._set_progress)
    except Cancelled:
      reason = "cancelled"
    except InstallError as exc:
      reason = exc.reason
    except Exception:
      reason = "install_failed"
    finally:
      self._finish_install(reason)

  def _remove(self):
    reason = ""
    try:
      self.installer.remove()
    except Exception:
      reason = "remove_failed"
    finally:
      self._finish_install(reason)

  def _finish_install(self, reason):
    try:
      installed = self.installer.installed() is not None
    except Exception:
      installed = False
    with self.lock:
      self.installed = installed
      self.worker = None
      self.state = self._off()
      self.reason = reason or self.reason
      self.audit("install_finished", self.reason)

  def _run_session(self, key):
    session = None
    reason = ""
    cleaned = True
    try:
      bins = self.installer.installed()
      if bins is None:
        raise SessionError("integrity")
      if self.legacy_active():
        raise SessionError("legacy_active")
      if self.cancel.is_set():
        return
      session = self.join(bins, key, self.deadline, self.cancel)
      with self.lock:
        self._tick()
        if not self.cancel.is_set():
          self.session = session
          self.peer_recorded = False
          self.state = "connected"
          self.audit("session_started")
      self.cancel.wait()
    except SessionError as exc:
      reason = str(exc)
      cleaned = reason != "cleanup_failed"
    except Exception:
      reason = "network_failed"
    finally:
      key[:] = b"\0" * len(key)
      if session is not None:
        try:
          cleaned = session.close()
        except Exception:
          cleaned = False
      with self.lock:
        self.reason = "cleanup_failed" if not cleaned else self.reason or reason
        self.audit("session_stopped", self.reason)
        self.session = None
        self.deadline = 0
        self.worker = None
        self.state = self._off() if cleaned else "failed"
        self.token_expiry = min(self.token_expiry, self.clock() + 30)

  def command(self, message):
    command = message.get("command")
    if not isinstance(command, str):
      return self._deny("unauthorized")
    with self.lock:
      self._tick()
      if command == "local_approve":
        if self.pair and not self.pair_approved and message.get("code") == self.pair[1] and self.can_approve():
          self.pair_approved = True
          self.audit("owner_approved")
          return {"ok": True}
        return self._deny("approval_required")
      if command == "local_stop":
        return self._stop("owner_stop")
      if command == "challenge":
        return self._new_pair()
      if command == "claim":
        return self._claim(message.get("challenge"))
      if not self.token or not _matches(self.token, message.get("token")):
        return self._deny("unauthorized")
      if command == "status":
        return self._snapshot()
      if command == "stop":
        return self._stop("owner_stop")
      if command == "cancel" and self.state in INSTALLING:
        return self._stop("cancelled")
      if self.state == "failed":
        return self._deny("cleanup_failed")
      if self.worker is not None:
        return self._deny("busy")
      if self.connect_used or self.clock() >= self.token_expiry:
        return self._deny("approval_required")
      if not self.can_approve():
        return self._deny("park_required")
      if command == "install":
        self._clear_pair()
        self._begin("downloading", self._install)
      elif command == "remove":
        self._clear_pair()
        self._begin("stopping", self._remove)
      elif command == "connect" and self.installed:
        raw_key = message.pop("key", None)
        if not isinstance(raw_key, str) or not AUTH_KEY.fullmatch(raw_key):
          self.reason = "auth_failed"
          return self._deny(self.reason)
        self._clear_pair()
        self.connect_used = True
        self.deadline = self.clock() + SESSION_SECONDS
        self.token_expiry = self.deadline + 30
        self._begin("joining", self._run_session, bytearray(raw_key, "ascii"))
      else:
        return self._deny("unavailable")
      return self._snapshot()

  def close(self):
    with self.lock:
      self._stop("shutdown")
      worker = self.worker
    if worker is not None:
      worker.join(timeout=6)


def _matches(secret, supplied):
  return isinstance(supplied, str) and supplied.isascii() and hmac.compare_digest(secret, supplied)
