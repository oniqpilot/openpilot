"""The staged (finalized) build's record, and the launcher's install check.

Ported from the 12.16 release line (selfdrive/hioniq/staged_record.py). system/updated writes finalized/.oniq_staged.json
= {branch, commit, version, notes, optional notes_en} after finalize, atomically (temp file, fsync, rename, fsync of the
directory), as UTF-8 JSON measured against MAX_BYTES on the very bytes written; the reader measures the same bytes.

launch_chffrplus.sh installs the staged build only when installable() holds (the stock marker is there, the record
parses, record.branch is the pick, policy.ONIQ_CHANNEL, record.version is MAJOR.MINOR.PATCH, never a calendar version
of the 12.16 line, and record.commit is the staged tree's HEAD) and it consumes
the user's approval for that exact build. A missing, partial or stale record, or no approval, means no install. The
update screen shows 재부팅해서 적용 from the same readiness check.

The launcher runs this before anything else is set up: PYTHONPATH=<installed tree> python3 -m
openpilot.oniq.update.staged_record <finalized> <installed tree>. Exit 0 installs; anything else (no record, no approval,
a crash, no python) keeps the installed tree and boots it. Standard library, policy and versions only.
"""
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpilot.oniq.update.policy import resolve_pick
from openpilot.oniq.update.versions import is_oniq_version

RECORD = ".oniq_staged.json"
MARKER = ".overlay_consistent"
APPROVAL = ".oniq_apply_approval"
MAX_BYTES = 16 * 1024


class RecordTooLarge(ValueError):
  pass


def encode_record(branch: str, commit: str, version: str | None, notes, *, notes_en=None) -> bytes:
  """The record's bytes: UTF-8 without ASCII escapes, so a Hangul syllable is 3 bytes and an emoji 4, not 6 and 12.
  release_info accepts at most 8 KB of RELEASE.json, so a record from it stays well under MAX_BYTES."""
  record = {"branch": branch, "commit": commit, "version": version, "notes": list(notes)}
  if notes_en is not None:
    record["notes_en"] = list(notes_en)
  return json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()


def write_record(finalized: str, branch: str, commit: str, version: str | None, notes, *, notes_en=None) -> None:
  """Raises RecordTooLarge for a record the reader would refuse: the download fails visibly instead of staging a build
  that never installs."""
  data = encode_record(branch, commit, version, notes, notes_en=notes_en)
  if len(data) > MAX_BYTES:
    raise RecordTooLarge(f"staged record is {len(data)} bytes, over {MAX_BYTES}")
  path = Path(finalized, RECORD)
  tmp = path.with_name(RECORD + ".tmp")
  with open(tmp, "wb") as f:
    f.write(data)
    f.flush()
    os.fsync(f.fileno())
  try:
    os.replace(tmp, path)
  finally:
    tmp.unlink(missing_ok=True)
  fd = os.open(finalized, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def approve(finalized: str, branch: str, commit: str) -> None:
  """Persist the parked user's approval before requesting a reboot."""
  path = Path(finalized, APPROVAL)
  data = encode_record(branch, commit, None, [])
  try:
    with path.open("rb") as existing:
      if existing.read(len(data) + 1) == data:
        return
  except FileNotFoundError:
    pass
  with NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as f:
    tmp = Path(f.name)
    try:
      f.write(data)
      f.flush()
      os.fsync(f.fileno())
      os.replace(tmp, path)
    finally:
      tmp.unlink(missing_ok=True)
  try:
    fd = os.open(path.parent, os.O_RDONLY)
    try:
      os.fsync(fd)
    finally:
      os.close(fd)
  except OSError:
    path.unlink(missing_ok=True)
    raise


def clear_record(finalized: str) -> None:
  Path(finalized, RECORD).unlink(missing_ok=True)
  Path(finalized, APPROVAL).unlink(missing_ok=True)


def consume_approval(finalized: str, branch: str, commit: str) -> bool:
  path = Path(finalized, APPROVAL)
  expected = encode_record(branch, commit, None, [])
  try:
    with path.open("rb") as f:
      if f.read(len(expected) + 1) != expected:
        return False
    path.unlink()
  except OSError:
    return False
  return True


def read_record(finalized: str) -> dict | None:
  """The record, or None unless it is whole: branch and commit are required, version and notes optional."""
  try:
    raw = Path(finalized, RECORD).read_bytes()
    data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_BYTES else None
  except (OSError, UnicodeDecodeError, ValueError):
    return None
  if not isinstance(data, dict):
    return None
  branch, commit, version, notes = data.get("branch"), data.get("commit"), data.get("version"), data.get("notes")
  if not (isinstance(branch, str) and branch and isinstance(commit, str) and commit):
    return None
  record = {"branch": branch, "commit": commit, "version": version if isinstance(version, str) else None,
            "notes": [n for n in notes if isinstance(n, str)] if isinstance(notes, list) else []}
  if isinstance(notes_en := data.get("notes_en"), list):
    record["notes_en"] = [n for n in notes_en if isinstance(n, str)]
  return record


def git_out(repo: str, *args: str, timeout: float = 30) -> str | None:
  try:
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout)
  except (OSError, subprocess.SubprocessError):
    return None
  return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def installable_record(finalized: str, pick: str | None, head: Callable[[], str | None] | None = None) -> dict | None:
  """Return the same staged record whose branch, version and HEAD passed the launcher check."""
  if not pick or not Path(finalized, MARKER).is_file():
    return None
  record = read_record(finalized)
  if record is None or record["branch"] != pick or not is_oniq_version(record["version"]):
    return None
  staged_head = head() if head is not None else git_out(finalized, "rev-parse", "HEAD")
  return record if record["commit"] == staged_head else None


def installable(finalized: str, pick: str | None, head: Callable[[], str | None] | None = None) -> bool:
  return installable_record(finalized, pick, head) is not None


def overlay_fresh(install_dir: str) -> bool:
  """Match the launcher's .overlay_init check against the installed Git tree."""
  root = Path(install_dir)
  canary = root / ".overlay_init"
  if not canary.is_file():
    return False
  try:
    check = subprocess.run(["find", str(root / ".git"), "-newer", str(canary), "-print", "-quit"],
                           capture_output=True, timeout=1)
  except (OSError, subprocess.SubprocessError):
    return False
  return check.returncode == 0 and not check.stdout


def main(argv: list[str]) -> int:
  """0: install the staged build (whole, for the channel, its HEAD, approved by the user for exactly this build; the
  approval is consumed). 1: keep the installed tree. Never raises: the launcher boots the installed tree on any failure."""
  try:
    finalized = argv[1]
    pick = resolve_pick()
    record = installable_record(finalized, pick)
    if record and consume_approval(finalized, record["branch"], record["commit"]):
      return 0
    print(f"staged update not installed: record {record and record['branch']}, pick {pick}, no approval for it")
  except Exception as e:  # boot path: any failure keeps the installed tree
    print(f"staged update not installed: {e!r}")
  return 1


if __name__ == "__main__":
  sys.exit(main(sys.argv))
