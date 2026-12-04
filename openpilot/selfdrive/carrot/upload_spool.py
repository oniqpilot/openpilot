"""Pending user diagnostic uploads, one file per request.

The directory is the only state. An empty `.log` request was admitted but not yet captured. A captured
one still has two independent things to happen, and its suffix records which already did:

  .log  neither
  .pub  copied to the local tmux log, still to be accepted by the collector
  .ack  accepted by the collector, still to be copied to the local tmux log

When both are done the file is removed. The name also records the collector the request was admitted
for (no other collector is ever offered it) and the inbox write that asked for it. Every transition is
a single rename or unlink, so a restart or reboot sees each request either before or after it.
Automatic diagnostics never write here.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

SPOOL_DIR = "/data/media/carrot_pending_uploads"
# upload-<time>-<claim>-<destination>: the name identifies the request across renames and sorts in admission order
_REQUEST_NAME = re.compile(r"upload-\d{20}-([0-9a-f]{16})-([0-9a-f]{16})\.(log|pub|ack)")


def _destination_key(destination: str) -> str:
  return hashlib.sha256(destination.encode()).hexdigest()[:16]


def claim_id(token: str) -> str:
  return hashlib.sha256(token.encode()).hexdigest()[:16]


def _fsync(path: str) -> None:
  fd = os.open(path, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def _unlink(path: str) -> bool:
  try:
    Path(path).unlink(missing_ok=True)
    return True
  except OSError as e:
    print(f"[upload_spool] cannot remove {path}: {e}")
    return False


def _rename(path: str, target: str) -> bool:
  try:
    os.replace(path, target)
    _fsync(os.path.dirname(target))
    return True
  except OSError as e:
    print(f"[upload_spool] cannot rename {path}: {e}")
    return False


def create_request(destination: str, claim: str | None = None) -> str | None:
  """Durably admit one upload to `destination`. None (nothing left behind) if it cannot be stored."""
  name = f"upload-{time.time_ns():020d}-{claim or secrets.token_hex(8)}-{_destination_key(destination)}.log"
  path = os.path.join(SPOOL_DIR, name)
  partial = path + ".tmp"
  try:
    os.makedirs(SPOOL_DIR, exist_ok=True)
    with open(partial, "wb") as f:
      os.fsync(f.fileno())
    os.replace(partial, path)
    _fsync(SPOOL_DIR)
    return path
  except OSError as e:
    print(f"[upload_spool] cannot store an upload request: {e}")
    _unlink(partial)
    _unlink(path)
    return None


def _requests(*suffixes: str) -> list[tuple[str, str, str]]:
  """(path, claim, destination key) of the requests with one of these suffixes, oldest first."""
  try:
    names = os.listdir(SPOOL_DIR)
  except OSError:
    return []
  matches = (_REQUEST_NAME.fullmatch(name) for name in sorted(names))
  return [(os.path.join(SPOOL_DIR, match.string), match.group(1), match.group(2))
          for match in matches if match and match.group(3) in suffixes]


def _for_destination(destination: str, *suffixes: str) -> list[str]:
  if not destination:
    return []
  key = _destination_key(destination)
  return [path for path, _, recorded in _requests(*suffixes) if recorded == key]


def request_id(path: str) -> str:
  return os.path.splitext(os.path.basename(path))[0]


def pending_requests(destination: str) -> list[str]:
  """Requests the collector at `destination` has not accepted yet."""
  return _for_destination(destination, "log", "pub")


def unpublished_requests(destination: str) -> list[str]:
  """Captured requests for `destination` not yet copied to the local tmux log."""
  return [path for path in _for_destination(destination, "log", "ack") if is_captured(path)]


def is_claimed(destination: str, claim: str) -> bool:
  key = _destination_key(destination)
  return any(held == claim and recorded == key for _, held, recorded in _requests("log", "pub", "ack"))


def is_captured(path: str) -> bool:
  try:
    return os.path.getsize(path) > 0
  except OSError:
    return False


def capture_into(path: str, capture: Callable[[str], bool]) -> bool:
  """Fill a request with a snapshot written by `capture(file)`. An empty snapshot counts as a failure."""
  partial = path + ".tmp"
  try:
    if not capture(partial) or os.path.getsize(partial) == 0:
      return False
    _fsync(partial)
    os.replace(partial, path)
    _fsync(SPOOL_DIR)
    return True
  except OSError as e:
    print(f"[upload_spool] capture failed: {e}")
    return False
  finally:
    _unlink(partial)


def remove_request(path: str) -> bool:
  """Retire a request. False means it is still listed. Never truncate: empty means "capture and send"."""
  return _unlink(path) or _rename(path, path + ".done")


def mark_published(path: str) -> bool:
  stem, suffix = os.path.splitext(path)
  return remove_request(path) if suffix == ".ack" else _rename(path, stem + ".pub")


def mark_accepted(path: str) -> bool:
  stem, suffix = os.path.splitext(path)
  return remove_request(path) if suffix == ".pub" else _rename(path, stem + ".ack")


def discard_stale(destination: str) -> None:
  """Clean spool debris and retire mismatched requests once a collector is configured.

  A missing collector suspends uploads. Its configuration may be restored after an upgrade or restart.
  """
  key = _destination_key(destination) if destination else None
  try:
    entries = [entry.path for entry in os.scandir(SPOOL_DIR) if not entry.is_dir(follow_symlinks=False)]
  except OSError:
    return
  for path in entries:
    match = _REQUEST_NAME.fullmatch(os.path.basename(path))
    if match is None:
      _unlink(path)
    elif key is not None and match.group(2) != key:
      remove_request(path)


class Snapshot(NamedTuple):
  data: bytes
  captured_ns: int  # the file's mtime, which renames and publication keep


def read_snapshot(path: str) -> Snapshot:
  with open(path, "rb") as f:
    captured_ns = os.fstat(f.fileno()).st_mtime_ns
    return Snapshot(f.read(), captured_ns)


def _holds_newer(target: str, captured_ns: int) -> bool:
  try:
    status = os.stat(target)
  except OSError:
    return False
  # A time in the future means the clock was set back since; it says nothing about which is newer.
  return stat.S_ISREG(status.st_mode) and status.st_size > 0 and captured_ns < status.st_mtime_ns <= time.time_ns()


def publish_snapshot(snapshot: Snapshot, target: str) -> bool:
  """Atomically put the snapshot in `target`, with the permissions the umask gives a new file.

  Nothing is written, which also counts as done, if `target` already holds a newer log.
  """
  if _holds_newer(target, snapshot.captured_ns):
    return True
  directory = os.path.dirname(target)
  partial = os.path.join(directory, f".publish-{secrets.token_hex(8)}")
  try:
    os.makedirs(directory, exist_ok=True)
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    with os.fdopen(fd, "wb") as out:
      out.write(snapshot.data)
    os.utime(partial, ns=(snapshot.captured_ns, snapshot.captured_ns))
    os.replace(partial, target)
    return True
  except OSError as e:
    print(f"[upload_spool] cannot save {target}: {e}")
    return False
  finally:
    _unlink(partial)


def publish_copy(source: str, target: str) -> bool:
  try:
    snapshot = read_snapshot(source)
  except OSError as e:
    print(f"[upload_spool] cannot read {source}: {e}")
    return False
  return publish_snapshot(snapshot, target)
