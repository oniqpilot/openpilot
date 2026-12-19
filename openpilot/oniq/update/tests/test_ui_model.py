"""What the update screen shows and which buttons it offers, from updated's params (oniq/update/ui/model.py).

No window and no translations here: texts are the English msgids, drawn through an identity tr."""
import re
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import apply
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.staged_record import MARKER, clear_record, write_record
from openpilot.oniq.update.tests.fakes import git, make_repo
from openpilot.oniq.update.ui import model as upd
from openpilot.oniq.update.ui.model import (PendingRequest, StagedCheck, UpdateSnapshot, channel_value, check_blocker, effective_pick,
                                            follow_request, read_snapshot, shown_pick, update_view, write_request)

NOTES = ("Shows cars behind faster", "No automatic download on a hotspot", "Web terminal lock", "Fourth line")
OTHER = "agnos-stock-test"  # a pick the screen never follows: records naming it are ignored


def tr(text: str) -> str:
  return text


def snap(**kw) -> UpdateSnapshot:
  base = {"updater_state": "idle", "fetch_available": False, "update_ready": False, "failed": False, "checked": True,
          "new_version": None, "new_notes": (), "ready_version": None, "ready_notes": (), "error": ""}
  return UpdateSnapshot(**{**base, **kw})


def view(pending=None, now=0.0, **kw):
  return update_view(snap(**kw), "0.0.0-dev", tr=tr, pending=pending, now=now)


def buttons(v) -> tuple[bool, bool, bool]:
  return v.can_check, v.can_fetch, v.can_reboot


def test_up_to_date():
  v = view()
  assert (v.status, v.summary, v.versions, v.notes) == ("Up to date", "Up to date", "0.0.0-dev", ())
  assert buttons(v) == (True, False, False)


def test_before_any_check_since_boot_it_never_says_up_to_date():
  v = view(checked=False)
  assert (v.status, v.summary) == ("Not checked yet", "Not checked yet")
  assert buttons(v) == (True, False, False)


def test_a_new_version_with_its_release_info():
  v = view(fetch_available=True, new_version="1.0.2", new_notes=NOTES)
  assert v.status == "New version available - 1.0.2 - Shows cars behind faster"
  assert v.summary == "New version available"
  assert v.versions == "0.0.0-dev -> 1.0.2"
  assert v.notes == NOTES[:3], "2-3 note lines on the card"
  assert buttons(v) == (True, True, False)
  assert (v.fetch_version, v.reboot_version) == ("1.0.2", "")


def test_a_new_version_without_release_info():
  """RELEASE.json could not be fetched: a new version without details."""
  v = view(fetch_available=True)
  assert (v.status, v.versions, v.notes) == ("New version available", "0.0.0-dev", ())
  assert buttons(v) == (True, True, False)


@pytest.mark.parametrize(("state", "text"), [("downloading...", "Downloading..."), ("finalizing update...", "Preparing update...")])
def test_downloading(state, text):
  v = view(updater_state=state, fetch_available=True, new_version="1.0.2", new_notes=NOTES, new_commit="c" * 40)
  assert (v.status, v.summary, v.busy_status) == (text, text, text)
  assert (v.versions, v.target_commit, v.newer_commit, v.notes) == ("0.0.0-dev", "", "", ())
  assert buttons(v) == (False, False, False)


def test_checking():
  v = view(updater_state="checking...")
  assert (v.status, v.summary) == ("Checking...", "Checking...")
  assert buttons(v) == (False, False, False)


# --- what is staged (finalized) versus what the remote has. B = the finalized build, C = a newer remote commit.
READY_NOTES = ("B first", "B second", "B third")
NEW_NOTES = ("C first", "C second")


def test_ready_and_the_remote_is_the_same_build():
  v = view(update_ready=True, ready_version="1.0.2", ready_notes=READY_NOTES, new_version="1.0.2", new_notes=READY_NOTES)
  assert (v.status, v.summary) == ("Update ready - reboot to apply", "Update ready")
  assert (v.versions, v.notes) == ("0.0.0-dev -> 1.0.2", READY_NOTES)
  assert buttons(v) == (True, False, True)
  assert (v.fetch_version, v.reboot_version) == ("", "1.0.2")


def test_ready_b_while_the_remote_has_a_newer_c():
  """Reboot installs B, so the card shows B; the download stays for C, named on its button and in one line."""
  v = view(update_ready=True, fetch_available=True, ready_version="1.0.2", ready_notes=READY_NOTES,
           new_version="1.0.3", new_notes=NEW_NOTES)
  assert v.status == "Update ready - reboot to apply"
  assert v.versions == "0.0.0-dev -> 1.0.2"
  assert v.notes == (*READY_NOTES[:2], "Newer version available - 1.0.3")
  assert not any("C " in note for note in v.notes)
  assert buttons(v) == (True, True, True)
  assert (v.fetch_version, v.reboot_version) == ("1.0.3", "1.0.2")


def test_ready_without_the_finalized_release_file_uses_the_remote_info_only_when_it_is_the_same_build():
  same = view(update_ready=True, new_version="1.0.2", new_notes=NEW_NOTES)
  assert (same.versions, same.notes, same.reboot_version) == ("0.0.0-dev -> 1.0.2", NEW_NOTES, "1.0.2")
  newer = view(update_ready=True, fetch_available=True, new_version="1.0.3", new_notes=NEW_NOTES)
  assert (newer.versions, newer.reboot_version) == ("0.0.0-dev", "")
  assert newer.notes == ("Newer version available - 1.0.3",)
  assert buttons(newer) == (True, True, True)


# --- feedback when updated does not answer, cannot run, or fails


def test_failed_shows_the_first_line_of_the_error():
  v = view(failed=True, error="command failed: git ls-remote")
  assert (v.status, v.summary) == ("Couldn't check for updates", "Couldn't check for updates")
  assert v.notes == ("command failed: git ls-remote",)
  assert buttons(v) == (True, False, False)


def test_a_failed_check_with_a_known_new_version_still_says_it_failed():
  """The check found a version and the download then failed (the pass checked, UpdateFailedCount is up): the failure
  must win over the new-version text, while the download and the check stay. A failed check itself knows no remote."""
  v = view(failed=True, fetch_available=True, new_version="1.0.3", error="command failed: git fetch")
  assert (v.status, v.summary) == ("Couldn't check for updates", "Couldn't check for updates")
  assert v.notes == ("command failed: git fetch",)
  assert buttons(v) == (True, True, False) and v.fetch_version == "1.0.3"


@pytest.mark.parametrize("fetch_available", [False, True])
def test_a_staged_update_stays_installable_after_a_failed_check(fetch_available):
  """What is staged still installs; the card says so and adds that the last check failed."""
  v = view(update_ready=True, failed=True, fetch_available=fetch_available, ready_version="1.0.2", ready_notes=READY_NOTES,
           new_version="1.0.3")
  assert v.status == "Update ready - reboot to apply"
  assert v.notes[-1] == "Couldn't check for updates" and len(v.notes) <= 3
  assert v.notes[0] == READY_NOTES[0]
  assert buttons(v) == (True, fetch_available, True)


def test_failed_before_any_check_is_a_failure_not_not_checked():
  assert view(failed=True, checked=False).status == "Couldn't check for updates"


@pytest.mark.parametrize("kind,text", [("check", "Checking..."), ("fetch", "Downloading...")])
def test_a_request_shows_at_once_then_times_out(kind, text):
  pending = PendingRequest(kind, since=100.0)
  v = view(pending=pending, now=100.0 + upd.UPDATER_TIMEOUT - 0.1, fetch_available=True)
  assert v.status == text and buttons(v) == (False, False, False)
  v = view(pending=pending, now=100.0 + upd.UPDATER_TIMEOUT, fetch_available=True)
  assert (v.status, v.summary) == ("The updater did not respond", "The updater did not respond")
  assert buttons(v) == (True, True, False), "after the timeout the user can try again"


def test_a_request_follows_the_updater():
  pending = PendingRequest("check", since=1.0)
  assert follow_request(pending, "idle") == pending, "not picked up yet"
  responded = follow_request(pending, "checking...")
  assert responded == PendingRequest("check", since=1.0, responded=True)
  assert follow_request(responded, "checking...") == responded
  assert follow_request(responded, "idle") is None, "done"
  assert follow_request(None, "checking...") is None
  v = view(pending=responded, now=100.0, updater_state="checking...")
  assert v.status == "Checking...", "a request the updater answered never times out"


@pytest.mark.parametrize("disable,time_valid,text", [
  (True, True, "Updates are turned off on this device"),
  (True, False, "Updates are turned off on this device"),
  (False, False, "Connect to the internet to check for updates"),
  (False, True, None),
])
def test_why_a_request_cannot_run(disable, time_valid, text):
  assert check_blocker(disable, time_valid, tr=tr) == text


def test_no_local_release_file():
  assert update_view(snap(fetch_available=True, new_version="1.0.2"), None, tr=tr).versions == "- -> 1.0.2"


INSTALLED, STAGED, REMOTE, NEWER = "a" * 40, "b" * 40, "c" * 40, "d" * 40


def pass_record(pick=ONIQ_CHANNEL, done=0, ok=True, remote=REMOTE) -> dict:
  return {"done": done, "pick": pick, "ok": ok, "remote": remote if ok else None}


def staged_record(branch=ONIQ_CHANNEL, commit=STAGED, version="1.0.2", notes=READY_NOTES) -> dict:
  return {"branch": branch, "commit": commit, "version": version, "notes": list(notes)}


def release_record(branch=ONIQ_CHANNEL, commit=REMOTE, version="1.0.3", notes=("New version",), **kw) -> dict:
  return {"branch": branch, "commit": commit, "version": version, "notes": list(notes), **kw}


@pytest.fixture
def params(tmp_path):
  p = Params(str(tmp_path / "params"))
  p.put("GitBranch", ONIQ_CHANNEL, block=True)
  p.put("GitCommit", INSTALLED, block=True)
  p.put("UpdaterState", "idle", block=True)
  return p


def card(params, staged=None, pending=None, now=0.0):
  return update_view(read_snapshot(params, staged), "0.0.0-dev", tr=tr, pending=pending, now=now)


@pytest.mark.parametrize("language,translated,expected", [
  ("main_ko", True, (("준비",), ("새 버전",))),
  ("main_en", True, (("Ready",), ("New version",))),
  ("main_en", False, ((), ())),
])
def test_the_update_card_reads_release_notes_in_the_device_language(params, language, translated, expected):
  params.put("LanguageSetting", language, block=True)
  params.put("OniqUpdaterPass", pass_record(), block=True)
  staged = staged_record(notes=("준비",))
  release = release_record(notes=("새 버전",))
  if translated:
    staged["notes_en"] = ["Ready"]
    release["notes_en"] = ["New version"]
  params.put("OniqNewRelease", release, block=True)
  snapshot = read_snapshot(params, staged)
  assert (snapshot.ready_notes, snapshot.new_notes) == expected
  assert snapshot.update_ready and snapshot.fetch_available


# --- the card and its buttons: S = an installable staged build that is not what runs, R = the channel's remote commit

S_SAME = staged_record(commit=REMOTE)  # staged and the remote are the same build
S_OLDER = staged_record(commit=STAGED)  # staged B while the remote has C


@pytest.mark.parametrize("name,setup,staged,status,buttons_", [
  ("no pass", {}, None, "Not checked yet", (True, False, False)),
  ("no pass, staged", {}, S_SAME, "Update ready - reboot to apply", (True, False, True)),
  ("failed", {"record": pass_record(ok=False), "failed": True}, None, "Couldn't check for updates", (True, False, False)),
  ("failed, staged", {"record": pass_record(ok=False), "failed": True}, S_SAME, "Update ready - reboot to apply", (True, False, True)),
  ("missing", {"record": pass_record(remote=None)}, None, "No update to download", (True, False, False)),
  ("missing, staged", {"record": pass_record(remote=None)}, S_SAME, "Update ready - reboot to apply", (True, False, True)),
  ("staged is the remote", {"record": pass_record()}, S_SAME, "Update ready - reboot to apply", (True, False, True)),
  ("staged B, remote C", {"record": pass_record()}, S_OLDER, "Update ready - reboot to apply", (True, True, True)),
  ("remote is new", {"record": pass_record()}, None, "New version available", (True, True, False)),
  ("up to date", {"record": pass_record(remote=INSTALLED)}, None, "Up to date", (True, False, False)),
  ("same commit, another branch", {"branch": OTHER, "record": pass_record(remote=INSTALLED)}, None,
   "New version available", (True, True, False)),
  ("staged is what runs", {"record": pass_record(remote=INSTALLED)}, staged_record(commit=INSTALLED), "Up to date",
   (True, False, False)),
  ("another pick's pass", {"record": pass_record(pick=OTHER)}, None, "Not checked yet", (True, False, False)),
  ("another pick's build", {"record": pass_record()}, staged_record(branch=OTHER, commit=REMOTE), "New version available",
   (True, True, False)),
  ("busy", {"record": pass_record(), "state": "checking..."}, S_OLDER, "Checking...", (False, False, False)),
])
def test_truth_table(params, name, setup, staged, status, buttons_):
  if "branch" in setup:
    params.put("GitBranch", setup["branch"], block=True)
  if "record" in setup:
    params.put("OniqUpdaterPass", setup["record"], block=True)
  if setup.get("failed"):
    params.put("UpdateFailedCount", 1, block=True)
  if "state" in setup:
    params.put("UpdaterState", setup["state"], block=True)
  v = card(params, staged)
  assert (v.status.split(" - ")[0] if status == "New version available" else v.status, buttons(v)) == (status, buttons_), name


def test_the_snapshot_reads_the_records_for_the_current_pick(params):
  assert read_snapshot(params, None) == snap(updater_state="idle", checked=False)
  params.put("LanguageSetting", "main_ko", block=True)  # the notes are the Korean ones; main_en reads notes_en
  params.put("UpdaterState", "downloading...", block=True)
  params.put("UpdateFailedCount", 2, block=True)
  params.put("OniqUpdaterPass", pass_record(done=5, remote=NEWER), block=True)
  params.put("OniqNewRelease", release_record(commit=NEWER, notes=NOTES), block=True)
  params.put("LastUpdateException", "command failed: ['git', 'fetch']\nfatal: unable to access", block=True)
  assert read_snapshot(params, S_OLDER) == UpdateSnapshot("downloading...", True, True, True, True, "1.0.3", NOTES,
                                                          "1.0.2", READY_NOTES, "command failed: ['git', 'fetch']",
                                                          channel_missing=False, done=5, pending_pick=False,
                                                          new_commit=NEWER, ready_commit=STAGED)


def test_the_stock_flags_are_not_read(params):
  """UpdaterFetchAvailable / UpdateAvailable are untagged; the card derives its facts itself."""
  params.put_bool("UpdaterFetchAvailable", True, block=True)
  params.put_bool("UpdateAvailable", True, block=True)
  s = read_snapshot(params, None)
  assert (s.fetch_available, s.update_ready) == (False, False)


def test_records_for_another_pick_are_ignored_but_still_acknowledge_requests(params):
  params.put("OniqUpdaterPass", pass_record(pick=OTHER, done=7, remote=NEWER), block=True)
  params.put("OniqNewRelease", release_record(branch=OTHER, commit=NEWER, notes=()), block=True)
  s = read_snapshot(params, None)
  assert (s.fetch_available, s.update_ready, s.checked, s.new_version, s.ready_version) == (False, False, False, None, None)
  assert s.done == 7, "acknowledging a request does not depend on the pick"


def test_release_info_only_for_pick_and_remote_commit(params):
  """The release of another branch, and the release of a remote commit that moved on: neither is the pending version."""
  params.put("OniqUpdaterPass", pass_record(remote=NEWER), block=True)
  params.put("OniqNewRelease", release_record(branch=OTHER, commit=NEWER, version="LTS", notes=["LTS change"]), block=True)
  assert (read_snapshot(params, None).new_version, read_snapshot(params, None).new_notes) == (None, ())
  params.put("OniqNewRelease", release_record(commit=REMOTE, version="OLD", notes=()), block=True)
  assert read_snapshot(params, None).new_version is None
  params.put("OniqNewRelease", release_record(commit=NEWER, version="BETA", notes=()), block=True)
  assert read_snapshot(params, None).new_version == "BETA"


@pytest.mark.parametrize("notes", [[1, 2], ["ok", None], None, {"a": 1}])
def test_odd_notes_are_ignored(params, notes):
  params.put("OniqUpdaterPass", pass_record(), block=True)
  params.put("OniqNewRelease", {**release_record(), "notes": notes}, block=True)
  assert read_snapshot(params, None).new_notes == ()


@pytest.mark.parametrize("record", [[ONIQ_CHANNEL], {"pick": ONIQ_CHANNEL}, {"done": "x", "pick": ONIQ_CHANNEL, "ok": True},
                                    {"done": 3, "ok": True}, {"done": 3, "pick": ONIQ_CHANNEL, "ok": "yes"},
                                    {"done": 3, "pick": ONIQ_CHANNEL, "ok": True, "remote": 5}])
def test_an_odd_pass_record_is_no_record(params, record):
  params.put("OniqUpdaterPass", record, block=True)
  s = read_snapshot(params, None)
  assert (s.checked, s.done, s.fetch_available, s.channel_missing) == (False, 0, False, False)


def test_there_is_one_channel_whatever_is_checked_out(params):
  """The pick never follows the checked-out branch or the stock slot (UpdaterTargetBranch)."""
  params.put("GitBranch", "feature/staging", block=True)
  params.put("UpdaterTargetBranch", OTHER, block=True)
  assert effective_pick(params) == shown_pick(params) == ONIQ_CHANNEL
  assert effective_pick(params, "tizi") == ONIQ_CHANNEL
  assert read_snapshot(params, None).pending_pick is False


@pytest.mark.parametrize("branch,value", [(ONIQ_CHANNEL, "Release"), ("master", "master"), (None, "-")])
def test_the_channel_row_shows_the_channel_name_or_the_branch_as_is(branch, value):
  assert channel_value(branch) == value


# --- requests: written before the wake, acknowledged by the pass that took them


def test_write_request_counts_up(params):
  assert write_request(params, "check", ONIQ_CHANNEL) == 1
  assert write_request(params, "fetch", ONIQ_CHANNEL, "b" * 40) == 2
  assert params.get("OniqUpdateRequest") == {"id": 2, "kind": "fetch", "pick": ONIQ_CHANNEL, "commit": "b" * 40}
  params.put("OniqUpdateRequest", ["odd"], block=True)
  assert write_request(params, "check", ONIQ_CHANNEL) == 1


def test_request_pending_until_done_id():
  pending = PendingRequest("check", since=1.0, id=4)
  assert follow_request(pending, "idle", done=3) == pending, "the pass that finished took an older request"
  assert follow_request(pending, "idle", done=4) is None
  assert follow_request(pending, "idle", done=9) is None


# --- the reboot button: only the on-disk record, by the launcher's own check


@pytest.fixture
def finalized(tmp_path):
  path = tmp_path / "finalized"
  path.mkdir()
  (path / MARKER).touch()
  write_record(str(path), ONIQ_CHANNEL, STAGED, "1.0.2", list(READY_NOTES))
  return path


def test_reboot_only_when_installable_on_disk(params, finalized):
  check = StagedCheck(str(finalized), head=lambda: STAGED)
  assert buttons(card(params, check(ONIQ_CHANNEL)))[2] is True
  assert check(OTHER) is None, "a build for another pick"
  (finalized / MARKER).unlink()
  assert check(ONIQ_CHANNEL) is None, "no marker"
  (finalized / MARKER).touch()
  stale = StagedCheck(str(finalized), head=lambda: NEWER)
  assert stale(ONIQ_CHANNEL) is None, "the record names another commit than the staged tree"


def test_reboot_hidden_after_record_removed_even_with_old_pass(params, finalized):
  """updated restarted (onroad and back): it removes the record before its first wait. The last pass is still the
  one that staged the build, and no new pass has run."""
  check = StagedCheck(str(finalized), head=lambda: STAGED)
  params.put("OniqUpdaterPass", pass_record(remote=STAGED), block=True)
  assert buttons(card(params, check(ONIQ_CHANNEL))) == (True, False, True)
  clear_record(str(finalized))
  assert buttons(card(params, check(ONIQ_CHANNEL))) == (True, True, False), "download again: the remote is not what runs"


def test_the_check_runs_git_only_when_the_files_change(finalized):
  heads = []
  check = StagedCheck(str(finalized), head=lambda: heads.append(1) or STAGED)
  for _ in range(5):
    assert check(ONIQ_CHANNEL) is not None
  assert len(heads) == 1
  write_record(str(finalized), ONIQ_CHANNEL, STAGED, "1.0.3", [])
  assert check(ONIQ_CHANNEL)["version"] == "1.0.3" and len(heads) == 2
  assert check.fresh(ONIQ_CHANNEL) is not None and len(heads) == 3, "fresh() never uses the cache (the reboot tap)"


def test_the_check_reads_the_staged_trees_real_head(tmp_path):
  """Without a head callback the check asks git for the finalized tree's HEAD."""
  path = tmp_path / "finalized"
  head = make_repo(path)
  (path / MARKER).touch()
  write_record(str(path), ONIQ_CHANNEL, head, "1.0.2", [])
  check = StagedCheck(str(path))
  assert check(ONIQ_CHANNEL)["commit"] == head
  git(path, "commit", "-q", "--allow-empty", "-m", "moved")
  assert check.fresh(ONIQ_CHANNEL) is None, "the staged tree moved past the record"


def test_fetch_offered_after_invalidation_in_manual_mode(params, finalized):
  """Stock invalidates the staged build when updated restarts; the merged overlay already holds the remote commit, so
  stock's fetch flag stays off. The card still offers the download, and the download finalizes again."""
  params.put_bool("UpdaterFetchAvailable", False, block=True)
  params.put("OniqUpdaterPass", pass_record(remote=STAGED), block=True)
  clear_record(str(finalized))
  (finalized / MARKER).unlink()
  v = card(params, StagedCheck(str(finalized), head=lambda: STAGED)(ONIQ_CHANNEL))
  assert buttons(v) == (True, True, False)


def test_the_overlay_must_be_fresh_for_the_reboot_button(finalized, monkeypatch):
  fresh = {"value": True}
  monkeypatch.setattr(upd, "overlay_fresh", lambda install_dir: fresh["value"])
  check = StagedCheck(str(finalized), head=lambda: STAGED, install_dir="/data/openpilot")
  assert check(ONIQ_CHANNEL) is not None
  fresh["value"] = False
  assert check.fresh(ONIQ_CHANNEL) is None, "fresh() looks at the overlay again"


def test_the_texts_go_through_tr():
  assert upd.MODE_LABELS == ("check, then download", "download automatically")


# --- the missing channel comes from the channel's successful pass only


@pytest.mark.parametrize("record,missing", [
  (pass_record(remote=None), True),
  (pass_record(), False),
  (pass_record(ok=False), False),              # a failed check knows nothing about the remote
  (pass_record(pick=OTHER, remote=None), False),  # another pick's pass
  (None, False),
])
def test_a_channel_the_remote_lacks(params, record, missing):
  params.put("UpdaterAvailableBranches", ONIQ_CHANNEL, block=True)  # the stock list is never read
  if record is not None:
    params.put("OniqUpdaterPass", record, block=True)
  assert read_snapshot(params, None).channel_missing is missing


def test_a_failed_check_shows_the_connection_error_not_a_cached_missing_channel(params):
  """The channel was missing on an earlier pass; it is published; the device is offline and the check fails."""
  params.put("OniqUpdaterPass", pass_record(done=1, remote=None), block=True)
  assert card(params).status == "No update to download"
  params.put("OniqUpdaterPass", pass_record(done=2, ok=False), block=True)
  params.put("UpdateFailedCount", 1, block=True)
  params.put("LastUpdateException", "command failed: git ls-remote", block=True)
  v = card(params)
  assert v.status == "Couldn't check for updates" and v.notes == ("command failed: git ls-remote",)


def test_a_missing_channel_says_so_and_offers_no_download():
  v = view(channel_missing=True, fetch_available=True)
  assert (v.status, v.summary) == ("No update to download", "No update to download")
  assert buttons(v) == (True, False, False)


def test_the_snapshot_uses_the_pick_it_is_given(params):
  """One pick sample per render: the card and the download's branch come from the same read."""
  params.put("OniqUpdaterPass", pass_record(pick=OTHER, remote=NEWER), block=True)
  s = read_snapshot(params, None, pick=OTHER)
  assert (s.checked, s.fetch_available) == (True, True), "the card for the sampled pick, not a second read"
  s = read_snapshot(params, None)
  assert (s.checked, s.fetch_available) == (False, False)


def test_failed_download_keeps_the_checked_commit_in_the_retry_offer(params):
  params.put("OniqUpdaterPass", pass_record(remote=REMOTE, done=1), block=True)
  params.put("OniqNewRelease", release_record(), block=True)
  params.put("UpdateFailedCount", 1, block=True)
  params.put("LastUpdateException", "command failed: git fetch", block=True)

  actual = card(params)
  assert actual.can_fetch
  assert (actual.fetch_version, actual.target_commit) == ("1.0.3", REMOTE[:7])


def test_download_tap_hides_both_commits_and_old_notes_while_updater_is_idle(params):
  params.put("OniqUpdaterPass", pass_record(remote=REMOTE, done=1), block=True)
  params.put("OniqNewRelease", release_record(), block=True)
  params.put("OniqUpdateRequest", {"id": 1, "kind": "check", "pick": ONIQ_CHANNEL}, block=True)
  before = card(params, S_OLDER)
  assert before.can_fetch and before.notes
  assert (before.target_commit, before.newer_commit) == (STAGED[:7], REMOTE[:7])

  request_id = write_request(params, "fetch", ONIQ_CHANNEL)
  assert params.get("UpdaterState") == "idle"
  after = card(params, S_OLDER, pending=PendingRequest("fetch", since=2.0, id=request_id), now=2.0)
  assert after.status == "Downloading..."
  assert (after.target_commit, after.newer_commit, after.notes) == ("", "", ())


def test_a_taken_then_interrupted_download_clears_and_offers_download_again(params):
  """The download (id 2) was taken, updated was killed mid-download (UpdaterState left at downloading), then restarted
  (idle) and has not published yet. The tap is no longer pending, and the card offers the download again."""
  pending = PendingRequest("fetch", since=1.0, id=2)
  assert follow_request(pending, "idle", done=1, taken=1) == pending, "not taken yet: still waiting"
  assert follow_request(pending, "checking...", done=1, taken=1) == pending
  taken = follow_request(pending, "downloading...", done=1, taken=2)
  assert taken is not None and taken.responded
  assert follow_request(taken, "downloading...", done=1, taken=2) == taken, "killed: the stale busy state stays until restart"
  assert follow_request(pending, "idle", done=1, taken=2) is None, "taken, and updated is idle again: no downloading forever"
  params.put("OniqUpdaterPass", pass_record(done=1), block=True)
  params.put("OniqUpdateTaken", 2, block=True)
  assert buttons(card(params)) == (True, True, False)


# --- the notice and the "update now?" prompt, from the card's own ready build


def test_ready_is_the_cards_staged_build(params):
  """Ready (the notice, the prompt) is exactly the card's S: the launcher would install it and it is not what runs."""
  for record, pick, ready in ((staged_record(), ONIQ_CHANNEL, True),
                              (None, ONIQ_CHANNEL, False),
                              (staged_record(commit=INSTALLED), ONIQ_CHANNEL, False),  # what runs: nothing to install
                              (staged_record(branch=OTHER), ONIQ_CHANNEL, False)):      # a build for another pick
    staged = upd.ready_build(params, record, pick)
    assert (staged is not None) is ready, (record, pick)
    assert read_snapshot(params, record, pick=pick).update_ready is ready, "one definition for the card and the prompt"
  staged = upd.ready_build(params, staged_record(), ONIQ_CHANNEL)
  assert (staged.branch, staged.commit, staged.version) == (ONIQ_CHANNEL, STAGED, "1.0.2")


def test_the_same_commit_on_another_branch_is_not_what_runs(params):
  params.put("GitBranch", OTHER, block=True)
  assert upd.ready_build(params, staged_record(commit=INSTALLED), ONIQ_CHANNEL) is not None


def test_ready_needs_a_build_unless_the_staged_tree_is_prebuilt(params, finalized):
  """The launcher builds after the swap when the tree has no `prebuilt` file (launch_chffrplus.sh)."""
  check = StagedCheck(str(finalized), head=lambda: STAGED)
  assert upd.ready_build(params, check.fresh(ONIQ_CHANNEL), ONIQ_CHANNEL).needs_build is True
  (finalized / "prebuilt").touch()
  assert upd.ready_build(params, check.fresh(ONIQ_CHANNEL), ONIQ_CHANNEL).needs_build is False
  assert upd.ready_build(params, staged_record(), ONIQ_CHANNEL).needs_build is True, "unknown: the longer estimate"


def test_the_prompt_says_how_long_from_the_one_estimate():
  (blo, bhi), (lo, hi) = apply.APPLY_MINUTES[False], apply.APPLY_MINUTES[True]
  prebuilt = apply.Staged(ONIQ_CHANNEL, STAGED, needs_build=False)
  source = apply.Staged(ONIQ_CHANNEL, STAGED, needs_build=True)
  assert upd.prompt_text(prebuilt, tr=tr) == f"Update now?\nIt takes about {blo}-{bhi} min"
  assert upd.prompt_text(source, tr=tr) == f"Update now?\nIt takes about {lo}-{hi} min\n(with the build after the reboot)"


def test_the_notice_names_the_staged_build():
  assert upd.notice_text(apply.Staged(ONIQ_CHANNEL, STAGED, "1.0.2"), "0.0.0-dev", tr=tr) == \
    ("Your update is ready", "0.0.0-dev -> 1.0.2\nTap to update")
  assert upd.notice_text(apply.Staged(ONIQ_CHANNEL, STAGED), "0.0.0-dev", tr=tr) == ("Your update is ready", "Tap to update")


def test_notice_distinguishes_an_equal_version():
  staged = apply.Staged(ONIQ_CHANNEL, STAGED, "0.0.0-dev")
  assert upd.notice_text(staged, "0.0.0-dev", tr=tr)[1] == "0.0.0-dev (bbbbbbb)\nTap to update"


@pytest.mark.parametrize("current,target,expected", [
  ("1.0.2", "1.0.3", "1.0.2 -> 1.0.3"),
  ("1.0.2", "1.0.2", "1.0.2"),
  ("0.0.0-dev", "0.0.0-dev", "0.0.0-dev"),
  ("0.0.0-dev", "1.0.2", "0.0.0-dev -> 1.0.2"),
  ("1.0.2", "0.0.0-dev", "1.0.2 -> 0.0.0-dev"),
  ("1.0.2", None, "1.0.2"),
])
def test_the_card_identifies_the_current_and_target_builds(current, target, expected):
  for fields in (
    {"fetch_available": True, "new_version": target, "new_commit": "c" * 40},
    {"update_ready": True, "ready_version": target, "ready_commit": "c" * 40},
  ):
    actual = update_view(snap(**fields), current, tr=tr)
    assert (actual.versions, actual.target_commit) == (expected, "ccccccc")


def test_automatic_download_does_not_use_the_previous_pass_installed_commit(params):
  params.put("OniqUpdaterPass", pass_record(remote=INSTALLED), block=True)
  params.put("UpdaterState", "downloading...", block=True)
  snapshot = read_snapshot(params, None)
  assert snapshot.new_commit == INSTALLED
  actual = update_view(snapshot, "1.0.2", tr=tr)
  assert (actual.status, actual.versions, actual.target_commit) == ("Downloading...", "1.0.2", "")


def test_the_installed_build_text(params):
  params.put("GitCommitDate", "'1766000000 +0900'", block=True)
  text = upd.installed_build_text(params)
  assert text.startswith(f"Release | {INSTALLED[:7]} | 20")  # the channel's name once, not "Release (release)"
  params.put("GitCommitDate", "garbage", block=True)
  assert upd.installed_build_text(params) == f"Release | {INSTALLED[:7]}"
  params.put("GitBranch", "feature/x", block=True)
  assert upd.installed_build_text(params) == f"feature/x | {INSTALLED[:7]}"


# --- the home screen's mark beside the network icon


@pytest.mark.parametrize("kw,badge", [
  ({}, None),                                                               # up to date
  ({"fetch_available": True}, upd.BADGE_AVAILABLE),                        # download offered
  ({"fetch_available": True, "failed": True}, upd.BADGE_AVAILABLE),        # a later check failed: still newer
  ({"update_ready": True}, upd.BADGE_READY),                               # only the reboot is left
  ({"update_ready": True, "fetch_available": True}, upd.BADGE_READY),      # staged installs; a newer one waits
  ({"updater_state": "downloading...", "fetch_available": True}, upd.BADGE_DOWNLOADING),
  ({"updater_state": "finalizing update...", "update_ready": True}, upd.BADGE_DOWNLOADING),
  ({"updater_state": "checking...", "fetch_available": True}, upd.BADGE_AVAILABLE),
  ({"checked": False}, None),
])
def test_home_badge(kw, badge):
  assert upd.home_badge(snap(**kw)) == badge


def test_home_badge_follows_the_staged_record_and_the_remote(params):
  """From real params and a real staged record, as current_badge reads them."""
  params.put("GitCommit", "a" * 40, block=True)
  params.put("OniqUpdaterPass", {"done": 0, "pick": ONIQ_CHANNEL, "ok": True, "remote": "b" * 40}, block=True)
  assert upd.home_badge(read_snapshot(params, None, pick=ONIQ_CHANNEL)) == upd.BADGE_AVAILABLE
  staged = {"branch": ONIQ_CHANNEL, "commit": "b" * 40, "version": "1.0.13", "notes": []}
  assert upd.home_badge(read_snapshot(params, staged, pick=ONIQ_CHANNEL)) == upd.BADGE_READY
  params.put("OniqUpdaterPass", {"done": 0, "pick": ONIQ_CHANNEL, "ok": True, "remote": "a" * 40}, block=True)
  assert upd.home_badge(read_snapshot(params, None, pick=ONIQ_CHANNEL)) is None


# --- waking updated: never a real signal here


def test_the_wake_is_sigusr1_to_the_managed_updated(monkeypatch):
  commands = []

  class SyncThread:
    def __init__(self, target, args=(), daemon=None):
      self.target, self.args = target, args

    def start(self):
      self.target(*self.args)

  monkeypatch.setattr(upd.threading, "Thread", SyncThread)
  monkeypatch.setattr(upd.os, "system", lambda command: commands.append(command) or 0)
  upd.signal_updater()
  assert commands == ["pkill -SIGUSR1 -f system.updated.updated"]
  assert upd.WAKE_SIGNAL == "SIGUSR1"


def test_the_real_match_finds_the_managed_updated_process():
  config = (Path(__file__).resolve().parents[3] / "system/manager/process_config.py").read_text()
  module = re.search(r'PythonProcess\("updated", "([^"]+)"', config).group(1)
  assert upd.UPDATER_MATCH == "system.updated.updated"
  assert re.search(upd.UPDATER_MATCH, module), module


@pytest.mark.parametrize("current, remote, mark", [
  ("1.0.1", "1.0.2", True),
  ("2026.12.17", "1.0.1", True),   # a device still on a calendar version: 1.0.1 is newer
  ("1.0.1", "2026.12.17", False),  # an old calendar build on the channel is not marked new (받기 still offers it)
  ("1.0.2", "1.0.1", False),
  ("0.0.0-dev", "1.0.1", True),    # no order known: a different commit is marked, as before
])
def test_the_new_version_mark_compares_numerically(current, remote, mark):
  v = update_view(snap(fetch_available=True, new_version=remote), current)
  assert v.has_update is mark
  assert v.can_fetch  # what 받기 offers stays commit-based


def test_the_version_row_compares_numerically():
  assert update_view(snap(fetch_available=True, new_version="1.0.01"), "1.0.1", tr=tr).versions == "1.0.1"
  assert update_view(snap(fetch_available=True, new_version="1.0.10"), "1.0.9", tr=tr).versions == "1.0.9 -> 1.0.10"
