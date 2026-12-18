import os
import subprocess
import sys
from pathlib import Path

import pytest

from openpilot.oniq.update import staged_record
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.staged_record import (APPROVAL, MARKER, MAX_BYTES, RECORD, RecordTooLarge, approve, clear_record,
                                                 consume_approval, installable, installable_record, read_record, write_record)
from openpilot.oniq.update.tests.fakes import make_repo

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def staged(tmp_path):
  """A finalized tree on the channel with its marker and record: what updated leaves after a download."""
  finalized = tmp_path / "finalized"
  head = make_repo(finalized)
  (finalized / MARKER).touch()
  write_record(str(finalized), ONIQ_CHANNEL, head, "1.0.2", ["새 기능"], notes_en=["new"])
  return finalized, head


def test_record_round_trip(staged):
  finalized, head = staged
  assert read_record(str(finalized)) == {"branch": ONIQ_CHANNEL, "commit": head, "version": "1.0.2",
                                         "notes": ["새 기능"], "notes_en": ["new"]}
  assert installable_record(str(finalized), ONIQ_CHANNEL)["commit"] == head


def test_record_for_another_branch_never_installs(tmp_path):
  finalized = tmp_path / "finalized"
  head = make_repo(finalized, branch="master")
  (finalized / MARKER).touch()
  write_record(str(finalized), "master", head, "1.0.2", [])
  assert not installable(str(finalized), ONIQ_CHANNEL)
  approve(str(finalized), "master", head)
  assert staged_record.main(["x", str(finalized), str(tmp_path)]) == 1


@pytest.mark.parametrize("version, installs", [
  (None, False),           # the staged tree had no RELEASE.json
  ("2026.12.16", False),   # the 12.16 line, on the same release branch
  ("1.0", False),
  ("1.0.2", True),
])
def test_only_an_oniq_release_installs(tmp_path, version, installs):
  finalized = tmp_path / "finalized"
  head = make_repo(finalized)
  (finalized / MARKER).touch()
  write_record(str(finalized), ONIQ_CHANNEL, head, version, [])
  assert installable(str(finalized), ONIQ_CHANNEL) is installs
  approve(str(finalized), ONIQ_CHANNEL, head)
  assert staged_record.main(["x", str(finalized), str(tmp_path)]) == (0 if installs else 1)


@pytest.mark.parametrize("damage", ["no-marker", "no-record", "corrupt", "partial", "wrong-head", "not-json-object"])
def test_damaged_stage_never_installs(staged, damage):
  finalized, head = staged
  approve(str(finalized), ONIQ_CHANNEL, head)
  if damage == "no-marker":
    (finalized / MARKER).unlink()
  elif damage == "no-record":
    (finalized / RECORD).unlink()
  elif damage == "corrupt":
    (finalized / RECORD).write_bytes(b"\xff\xfe{")
  elif damage == "partial":
    (finalized / RECORD).write_text('{"branch": "release"}')
  elif damage == "wrong-head":
    write_record(str(finalized), ONIQ_CHANNEL, "f" * 40, None, [])
  elif damage == "not-json-object":
    (finalized / RECORD).write_text("[1, 2]")
  assert staged_record.main(["x", str(finalized), "/nonexistent"]) == 1


def test_install_needs_the_approval_for_exactly_this_build(staged):
  finalized, head = staged
  assert staged_record.main(["x", str(finalized), "/nonexistent"]) == 1  # not approved
  approve(str(finalized), ONIQ_CHANNEL, "e" * 40)  # another build
  assert staged_record.main(["x", str(finalized), "/nonexistent"]) == 1
  approve(str(finalized), ONIQ_CHANNEL, head)
  assert staged_record.main(["x", str(finalized), "/nonexistent"]) == 0
  assert not (finalized / APPROVAL).exists()  # consumed: one approval, one install
  assert staged_record.main(["x", str(finalized), "/nonexistent"]) == 1


def test_approval_does_not_survive_invalidation(staged):
  finalized, head = staged
  approve(str(finalized), ONIQ_CHANNEL, head)
  clear_record(str(finalized))
  assert not (finalized / APPROVAL).exists() and read_record(str(finalized)) is None
  assert not consume_approval(str(finalized), ONIQ_CHANNEL, head)


def test_main_never_raises(tmp_path):
  assert staged_record.main([]) == 1
  assert staged_record.main(["x"]) == 1
  assert staged_record.main(["x", str(tmp_path / "missing"), str(tmp_path)]) == 1


def test_oversize_record_is_refused_before_writing(tmp_path):
  with pytest.raises(RecordTooLarge):
    write_record(str(tmp_path), ONIQ_CHANNEL, "a" * 40, "v", ["가" * 4000] * 2)
  assert not (tmp_path / RECORD).exists()
  (tmp_path / RECORD).write_bytes(b" " * (MAX_BYTES + 1))
  assert read_record(str(tmp_path)) is None


def test_the_launcher_command_runs_on_the_standard_library_only(staged):
  """The launcher runs `python3 -m openpilot.oniq.update.staged_record` with PYTHONPATH=<installed tree>, before the
  venv or any build: run it in a clean interpreter (-S: no site-packages) and check the exit codes it acts on."""
  finalized, head = staged
  env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)}
  cmd = [sys.executable, "-S", "-m", "openpilot.oniq.update.staged_record", str(finalized), str(ROOT)]
  assert subprocess.run(cmd, env=env, capture_output=True).returncode == 1
  approve(str(finalized), ONIQ_CHANNEL, head)
  done = subprocess.run(cmd, env=env, capture_output=True, text=True)
  assert done.returncode == 0, done.stderr
