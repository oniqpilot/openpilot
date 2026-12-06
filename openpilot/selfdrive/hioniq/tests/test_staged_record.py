"""The staged build's record and the launcher's install check (gate review r2, redesign A).

finalized/.ionpilot_staged.json = {branch, commit, version, notes}, written atomically after finalize. The launcher
installs only if the marker exists, the record parses, record.branch is the pick (the adopted IonpilotTargetBranch, else
the checked-out branch; never the UpdaterTargetBranch file) and record.commit is the finalized tree's HEAD. The check runs the way
launch_chffrplus.sh runs it: python3 -m from the installed tree, no other PYTHONPATH, another cwd.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from openpilot.selfdrive.hioniq import staged_record
from openpilot.selfdrive.hioniq.release_info import MAX_BYTES as RELEASE_MAX_BYTES, MAX_FIELD_CHARS, MAX_NOTE_CHARS, MAX_NOTES, \
  parse_release
from openpilot.selfdrive.hioniq.staged_record import MARKER, MAX_BYTES, RECORD, RecordTooLarge, encode_record, read_record, \
  write_record

REPO = Path(__file__).resolve().parents[4]
PACKAGE = ("openpilot/__init__.py", "openpilot/selfdrive/__init__.py", "openpilot/selfdrive/hioniq/__init__.py",
           "openpilot/selfdrive/hioniq/update_policy.py", "openpilot/selfdrive/hioniq/staged_record.py")
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def git_repo(path: Path, branch: str, files: tuple[str, ...] = ()) -> str:
  path.mkdir(parents=True, exist_ok=True)
  subprocess.run(["git", "init", "-q", "-b", branch, str(path)], check=True)
  for rel in files:
    (path / rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / rel, path / rel)
  (path / "README").write_text(branch)
  subprocess.run([*GIT, "-C", str(path), "add", "-A"], check=True)
  subprocess.run([*GIT, "-C", str(path), "commit", "-q", "-m", branch], check=True)
  return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def device(tmp_path):
  """An installed tree checked out on `installed`, a finalized build on `staged`, and the params directory."""
  def make(installed: str = "release", staged: str = "release", record: dict | str | None = "auto", marker: bool = True,
           adopted: str | None = None, slot: str | None = None, approved: bool = True):
    install = tmp_path / "openpilot"
    git_repo(install, installed, PACKAGE)
    finalized = tmp_path / "staging/finalized"
    commit = git_repo(finalized, staged)
    if marker:
      (finalized / MARKER).touch()
    if record == "auto":
      write_record(str(finalized), staged, commit, "2026.12.1", ["준비된 빌드"])
    elif isinstance(record, dict):
      (finalized / RECORD).write_text(json.dumps(record))
    elif isinstance(record, str):
      (finalized / RECORD).write_text(record)
    if approved and record == "auto":
      staged_record.approve(str(finalized), staged, commit)
    params = tmp_path / "params"
    params.mkdir(exist_ok=True)
    for key, value in (("IonpilotTargetBranch", adopted), ("UpdaterTargetBranch", slot)):
      if value is not None:
        (params / key).write_text(value)
    return install, finalized, params, commit
  return make


def launcher_check(install: Path, finalized: Path, params: Path, cwd: Path) -> bool:
  env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
  env.update(PYTHONPATH=str(install), IONPILOT_PARAMS_D=str(params))
  out = subprocess.run([sys.executable, "-m", "openpilot.selfdrive.hioniq.staged_record", str(finalized), str(install)],
                       cwd=cwd, env=env, capture_output=True, text=True)
  assert out.returncode in (0, 1), out.stderr
  return out.returncode == 0


def installs(device, tmp_path, **kw) -> bool:
  install, finalized, params, _ = device(**kw)
  return launcher_check(install, finalized, params, cwd=tmp_path)


# --- r2 scenario 1: the marker is visible before the record, or the record is partial


@pytest.mark.parametrize("record", [None, '{"branch": "release", "comm', "", "[]", {"branch": "release"},
                                    {"commit": "x" * 40}, {"branch": "", "commit": "x" * 40}],
                         ids=["no record", "partial", "empty", "not an object", "no commit", "no branch", "empty branch"])
def test_a_marker_without_a_whole_record_never_installs(device, tmp_path, record):
  assert installs(device, tmp_path, record=record) is False


@pytest.mark.parametrize("record", ['{"branch": "release", "comm', "", "[]", {"branch": "release"},
                                    {"commit": "x" * 40}, {"branch": "", "commit": "x" * 40}, {"branch": 1, "commit": "x"}])
def test_a_partial_record_reads_as_none(tmp_path, record):
  (tmp_path / RECORD).write_text(record if isinstance(record, str) else json.dumps(record))
  assert read_record(str(tmp_path)) is None


def test_a_record_without_the_marker_never_installs(device, tmp_path):
  """updated invalidates by removing the marker; the record alone is not enough."""
  assert installs(device, tmp_path, marker=False) is False


def test_a_record_left_from_the_previous_install_never_installs(device, tmp_path):
  """The record moves into /data/openpilot on install and comes back through the overlay into the next copy."""
  install, finalized, params, commit = device()
  record = json.loads((finalized / RECORD).read_text())
  (finalized / RECORD).write_text(json.dumps({**record, "commit": "0" * 40}))
  assert launcher_check(install, finalized, params, cwd=tmp_path) is False


def test_the_record_is_written_atomically(tmp_path, monkeypatch):
  """A crash before the rename leaves the old state (no record), never a partial one."""
  def crash(src, dst):
    raise OSError("power cut")
  monkeypatch.setattr(staged_record.os, "replace", crash)
  with pytest.raises(OSError):
    write_record(str(tmp_path), "release", "a" * 40, "2026.12.1", [])
  assert not (tmp_path / RECORD).exists() and read_record(str(tmp_path)) is None


def test_optional_fields_may_be_missing(device, tmp_path):
  """A rollback target without RELEASE.json still installs: only branch and commit are required."""
  install, finalized, params, commit = device(record=None)
  (finalized / RECORD).write_text(json.dumps({"branch": "release", "commit": commit}))
  staged_record.approve(str(finalized), "release", commit)
  assert launcher_check(install, finalized, params, cwd=tmp_path) is True
  assert read_record(str(finalized)) == {"branch": "release", "commit": commit, "version": None, "notes": []}


# --- the one resolver (replan after gate r3): the adopted pick, else the checked-out branch; the slot file is ignored


@pytest.mark.parametrize("staged,adopted,slot,installed,expected", [
  ("agnos-stock-test", "agnos-stock-test", None, "release", True),
  ("release", "agnos-stock-test", None, "release", False),
  ("master", "master", "master", "release", True),          # a stock-selector pick, adopted
  ("release", None, "carrot-wip", "release", True),        # another fork's leftover slot: ignored
  ("carrot-wip", None, "carrot-wip", "release", False),
  ("feature/staging", None, None, "feature/staging", True),
  ("release", None, None, "feature/staging", False),
])
def test_launcher_and_updated_use_the_same_pick(device, tmp_path, monkeypatch, staged, adopted, slot, installed, expected):
  from openpilot.common.params import Params
  from openpilot.system.updated import updated
  assert installs(device, tmp_path, staged=staged, adopted=adopted, slot=slot, installed=installed) is expected
  params = Params()
  for key, value in (("IonpilotTargetBranch", adopted), ("UpdaterTargetBranch", slot)):
    params.put(key, value) if value is not None else params.remove(key)
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: installed + "\n")
  launcher = staged_record.launcher_pick(str(tmp_path / "openpilot"), str(tmp_path / "params"))
  assert launcher == updated.Updater().resolve_now() == (adopted or installed)


def test_a_fresh_staging_install_with_no_pick_installs_its_own_updates(device, tmp_path):
  """Installed from the installer URL on feature/staging, never picked: staging updates stage and install."""
  assert installs(device, tmp_path, installed="feature/staging", staged="feature/staging") is True


# --- the launcher's own install block, cut out of launch_chffrplus.sh


def launcher_block() -> str:
  lines = (REPO / "launch_chffrplus.sh").read_text().splitlines()
  start = lines.index('  if [ -f "${DIR}/.overlay_init" ]; then')
  end = next(i for i in range(start + 1, len(lines)) if lines[i] == "  fi")
  return "\n".join(lines[start:end + 1])


def run_launcher(device, tmp_path, *, existing_backup=False, **kw) -> tuple[str, bool]:
  install, finalized, params, _ = device(**kw)
  (install / ".overlay_init").touch()
  init = (install / ".overlay_init").stat().st_mtime
  for path in [install / ".git", *(install / ".git").rglob("*")]:
    os.utime(path, (init - 100, init - 100))  # nothing in .git is newer than .overlay_init
  staging = finalized.parent
  if existing_backup:
    (staging / "old_openpilot").mkdir()
  block = launcher_block().replace("/data/safe_staging", "${STAGING_ROOT}").replace('exec "${LAUNCHER_LOCATION}"', "echo EXEC")
  env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
  env.update(DIR=str(install), STAGING_ROOT=str(staging), IONPILOT_PARAMS_D=str(params))
  timing = (REPO / "scripts/launch_timing.sh").read_text()
  out = subprocess.run(["bash", "-c", timing + block], capture_output=True, text=True, cwd=tmp_path, env=env)
  return out.stdout, not finalized.exists()


def test_the_launcher_installs_the_picked_channels_build(device, tmp_path):
  out, swapped = run_launcher(device, tmp_path, staged="agnos-stock-test", adopted="agnos-stock-test")
  assert "Valid overlay update found, installing" in out and "EXEC" in out and swapped


def test_the_launcher_leaves_an_unapproved_build_staged(device, tmp_path):
  out, swapped = run_launcher(device, tmp_path, approved=False)
  assert "EXEC" not in out and not swapped
  assert (tmp_path / "staging/finalized" / RECORD).is_file()


def test_existing_backup_prevents_swap_without_consuming_approval(device, tmp_path):
  out, swapped = run_launcher(device, tmp_path, existing_backup=True)
  assert "openpilot backup found" in out and "EXEC" not in out and not swapped
  finalized = tmp_path / "staging/finalized"
  record = read_record(str(finalized))
  assert record is not None
  assert staged_record.consume_approval(str(finalized), record["branch"], record["commit"])


def test_approval_is_removed_if_directory_sync_fails(device, monkeypatch):
  _, finalized, _, commit = device(approved=False)
  real_fsync = os.fsync

  def fail_directory_sync(fd):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
      assert (finalized / staged_record.APPROVAL).is_file()
      raise OSError("directory sync failed")
    real_fsync(fd)

  monkeypatch.setattr(staged_record.os, "fsync", fail_directory_sync)
  with pytest.raises(OSError, match="directory sync failed"):
    staged_record.approve(str(finalized), "release", commit)
  assert not staged_record.consume_approval(str(finalized), "release", commit)


def test_reapproving_same_build_preserves_existing_approval(device, monkeypatch):
  _, finalized, _, commit = device()
  original_inode = (finalized / staged_record.APPROVAL).stat().st_ino

  def unexpected_fsync(_):
    pytest.fail("an existing approval should not be rewritten or synced")

  monkeypatch.setattr(staged_record.os, "fsync", unexpected_fsync)
  staged_record.approve(str(finalized), "release", commit)
  assert (finalized / staged_record.APPROVAL).stat().st_ino == original_inode
  assert staged_record.consume_approval(str(finalized), "release", commit)


def test_approval_is_consumed_on_install(device, tmp_path):
  _, swapped = run_launcher(device, tmp_path)
  assert swapped
  assert not (tmp_path / "openpilot" / staged_record.APPROVAL).exists()


def test_approval_does_not_survive_invalidating_a_staged_build(device):
  _, finalized, _, commit = device()
  staged_record.clear_record(str(finalized))
  write_record(str(finalized), "release", commit, None, [])
  assert not staged_record.consume_approval(str(finalized), "release", commit)


def test_approval_only_applies_to_the_confirmed_build(device):
  _, finalized, _, commit = device()
  assert not staged_record.consume_approval(str(finalized), "release", "b" * 40)
  assert staged_record.consume_approval(str(finalized), "release", commit)
  assert not staged_record.consume_approval(str(finalized), "release", commit)


def test_the_launcher_skips_a_build_for_another_pick(device, tmp_path):
  out, swapped = run_launcher(device, tmp_path, staged="release", adopted="agnos-stock-test", slot="release")
  assert "Valid overlay update found" not in out and "EXEC" not in out and not swapped


def test_the_launcher_skips_a_marker_without_a_record(device, tmp_path):
  out, swapped = run_launcher(device, tmp_path, record=None)
  assert "EXEC" not in out and not swapped


# --- updated writes and clears the record


def test_updater_preserves_both_note_languages_in_the_finalized_record(device, monkeypatch):
  from openpilot.system.updated import updated
  _, finalized, _, commit = device()
  manifest = finalized / "openpilot/selfdrive/hioniq/RELEASE.json"
  manifest.parent.mkdir(parents=True)
  manifest.write_text(json.dumps({"version": "2026.12.1", "channel": "lts", "carrot": "0.11.1",
                                  "notes_ko": ["바뀐 점"], "notes_en": ["What changed"]}))
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  updated.Updater().record_staged("release")
  assert read_record(str(finalized)) == {"branch": "release", "commit": commit, "version": "2026.12.1",
                                          "notes": ["바뀐 점"], "notes_en": ["What changed"]}


def test_invalidation_removes_the_record_before_the_marker(monkeypatch, tmp_path):
  from openpilot.system.updated import updated
  (tmp_path / MARKER).touch()
  write_record(str(tmp_path), "release", "a" * 40, None, [])
  monkeypatch.setattr(updated, "FINALIZED", str(tmp_path))
  monkeypatch.setattr(updated.os, "sync", lambda: None)
  seen = []
  real_clear = updated.clear_record
  monkeypatch.setattr(updated, "clear_record", lambda path: (seen.append((tmp_path / MARKER).exists()), real_clear(path)))
  updated.set_consistent_flag(False)
  assert seen == [True], "the record goes while the marker is still there"
  assert not (tmp_path / MARKER).exists() and not (tmp_path / RECORD).exists()


def test_a_download_records_the_branch_of_its_pass_after_finalize(monkeypatch, tmp_path):
  """fetch_update stages this pass's pick and the finalized HEAD, even if the pick changes during the download."""
  from openpilot.common.params import Params
  from openpilot.system.updated import updated
  finalized = tmp_path / "finalized"
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(tmp_path / "merged"))
  monkeypatch.setattr(updated, "AGNOS", False)
  monkeypatch.setattr(updated, "set_consistent_flag", lambda consistent: None)
  monkeypatch.setattr(updated, "setup_git_options", lambda cwd: None)
  order = []

  def finalize():
    finalized.mkdir(exist_ok=True)
    order.append("finalized")
  monkeypatch.setattr(updated, "finalize_update", finalize)
  Params().put("IonpilotTargetBranch", "release")
  updater = updated.Updater()

  def run(cmd, cwd=None):
    if cmd[:2] == ["git", "fetch"]:
      Params().put("UpdaterTargetBranch", "agnos-stock-test")  # picked mid-download ...
      Params().put("IonpilotTargetBranch", "agnos-stock-test")  # ... and adopted by the manager
    if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
      return "ionpilot\n"
    if cmd == ["git", "rev-parse", "HEAD"]:
      return "f" * 40 + "\n"
    return ""
  monkeypatch.setattr(updated, "run", run)
  updater.begin_pass()
  updater.fetch_update()
  assert order == ["finalized"]
  assert read_record(str(finalized)) == {"branch": "release", "commit": "f" * 40, "version": None, "notes": []}


# --- gate r3 finding 1: the writer and the reader measure the same bytes


def test_largest_valid_release_fits_the_record(tmp_path):
  """The fullest RELEASE.json release_info accepts, in 4-byte characters: its record stays readable."""
  emoji = "\U0001F697"
  doc = {"version": emoji * MAX_FIELD_CHARS, "channel": "c", "carrot": "c", "notes_ko": []}
  notes = [emoji * MAX_NOTE_CHARS] * MAX_NOTES
  while notes:
    raw = json.dumps({**doc, "notes_ko": notes}, ensure_ascii=False).encode()
    if len(raw) <= RELEASE_MAX_BYTES:
      break
    notes[-1] = notes[-1][:-1]  # trim to the largest document release_info accepts
  release = parse_release(raw)
  assert release is not None and sum(len(n) for n in release.notes_ko) > 1900
  write_record(str(tmp_path), "agnos-stock-test", "a" * 40, release.version, release.notes_ko)
  assert read_record(str(tmp_path))["notes"] == list(release.notes_ko)


def _filled(size: int) -> bytes:
  base = len(encode_record("release", "a" * 40, "v", [""]))
  return encode_record("release", "a" * 40, "v", ["a" * (size - base)])


def test_writer_and_reader_measure_the_same_bytes(tmp_path):
  exact = _filled(MAX_BYTES)
  assert len(exact) == MAX_BYTES
  note = json.loads(exact)["notes"][0]
  write_record(str(tmp_path), "release", "a" * 40, "v", [note])
  assert (tmp_path / RECORD).read_bytes() == exact, "the bytes measured are the bytes written"
  assert read_record(str(tmp_path)) is not None
  with pytest.raises(RecordTooLarge):
    write_record(str(tmp_path / "x"), "release", "a" * 40, "v", [note + "a"])
  expected = '{"branch":"release","commit":"%s","version":"v","notes":["가"]}' % ("a" * 40)
  assert encode_record("release", "a" * 40, "v", ["가"]) == expected.encode(), "UTF-8, not ASCII escapes: 3 bytes per syllable, not 6"


def test_oversize_record_fails_the_pass_visibly(monkeypatch, tmp_path):
  """Should a record still be too large, the download fails loudly (LastUpdateException, the failure card) and nothing
  is staged: no record, so the launcher installs nothing."""
  from openpilot.system.updated import updated
  finalized = tmp_path / "finalized"
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(tmp_path / "merged"))
  monkeypatch.setattr(updated, "AGNOS", False)
  monkeypatch.setattr(updated, "set_consistent_flag", lambda consistent: None)
  monkeypatch.setattr(updated, "setup_git_options", lambda cwd: None)
  monkeypatch.setattr(updated, "finalize_update", lambda: finalized.mkdir(exist_ok=True))
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: "ionpilot\n" if "--abbrev-ref" in cmd else "f" * 40 + "\n")
  monkeypatch.setattr(staged_record, "MAX_BYTES", 32)
  updater = updated.Updater()
  updater.begin_pass()
  with pytest.raises(RecordTooLarge, match="bytes"):
    updater.fetch_update()
  assert not (finalized / RECORD).exists()


@pytest.mark.parametrize("manifest_path", [
  "openpilot/selfdrive/hioniq/RELEASE.json",
  "openpilot/selfdrive/ionview/RELEASE.json",
])
def test_a_lone_surrogate_in_the_notes_still_stages_and_installs(device, tmp_path, monkeypatch, manifest_path):
  """Gate r4 item 1, end to end: a manifest the parser accepts, with notes_ko ["\\ud83d"] (escaped in the JSON). The
  download writes the staged record and the launcher installs the build."""
  from openpilot.system.updated import updated
  install, finalized, params, _ = device(record=None)
  manifest = finalized / manifest_path
  manifest.parent.mkdir(parents=True)
  manifest.write_bytes(b'{"version": "2026.12.1", "channel": "lts", "carrot": "0.11.1", "notes_ko": ["\\ud83d"]}')
  subprocess.run([*GIT, "-C", str(finalized), "add", "-A"], check=True)
  subprocess.run([*GIT, "-C", str(finalized), "commit", "-q", "-m", "manifest"], check=True)
  head = subprocess.run(["git", "-C", str(finalized), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(tmp_path / "merged"))
  monkeypatch.setattr(updated, "AGNOS", False)
  monkeypatch.setattr(updated, "set_consistent_flag", lambda consistent: None)
  monkeypatch.setattr(updated, "setup_git_options", lambda cwd: None)
  monkeypatch.setattr(updated, "finalize_update", lambda: None)
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: "ionpilot\n" if "--abbrev-ref" in cmd else head + "\n")
  updater = updated.Updater()
  updater.begin_pass()
  updater.fetch_update()
  record = read_record(str(finalized))
  assert record is not None and record["notes"] == ["?"]
  staged_record.approve(str(finalized), "release", head)
  assert launcher_check(install, finalized, params, cwd=tmp_path) is True
