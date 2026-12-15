"""What the 「업데이트」 screen shows and which buttons it offers, from updated's params; and its Korean strings."""
import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ui import ionpilot_update as upd
from openpilot.selfdrive.hioniq.staged_record import MARKER, clear_record, write_record
from openpilot.selfdrive.ui.ionpilot_update import (PendingRequest, StagedCheck, UpdateSnapshot, channel_value, check_blocker, effective_pick,
                                                    follow_request, read_snapshot, shown_pick, update_view, write_request)
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

KO, _ = load_translations(TRANSLATIONS_DIR / "app_ko.po")
NOTES = ("후방 차량을 더 빨리 보여줘요", "핫스팟에서는 자동으로 받지 않아요", "웹 터미널 잠금", "넷째 줄")


def ko_tr(text: str) -> str:
  return KO.get(text) or text


def snap(**kw) -> UpdateSnapshot:
  base = {"updater_state": "idle", "fetch_available": False, "update_ready": False, "failed": False, "checked": True,
          "new_version": None, "new_notes": (), "ready_version": None, "ready_notes": (), "error": ""}
  return UpdateSnapshot(**{**base, **kw})


def view(pending=None, now=0.0, **kw):
  return update_view(snap(**kw), "0.0.0-dev", tr=ko_tr, pending=pending, now=now)


def buttons(v) -> tuple[bool, bool, bool]:
  return v.can_check, v.can_fetch, v.can_reboot


def test_up_to_date():
  v = view()
  assert (v.status, v.summary, v.versions, v.notes) == ("최신 버전이에요", "최신 버전이에요", "0.0.0-dev", ())
  assert buttons(v) == (True, False, False)


def test_before_any_check_since_boot_it_never_says_up_to_date():
  v = view(checked=False)
  assert (v.status, v.summary) == ("확인 전", "확인 전")
  assert buttons(v) == (True, False, False)


def test_a_new_version_with_its_release_info():
  v = view(fetch_available=True, new_version="2026.12.1", new_notes=NOTES)
  assert v.status == "새 버전 있음 · 2026.12.1 · 후방 차량을 더 빨리 보여줘요"
  assert v.summary == "새 버전 있음"
  assert v.versions == "0.0.0-dev → 2026.12.1"
  assert v.notes == NOTES[:3], "2-3 note lines on the card"
  assert buttons(v) == (True, True, False)
  assert (v.fetch_version, v.reboot_version) == ("2026.12.1", "")


def test_a_new_version_without_release_info():
  """RELEASE.json could not be fetched: 「새 버전 있음」 without details."""
  v = view(fetch_available=True)
  assert (v.status, v.versions, v.notes) == ("새 버전 있음", "0.0.0-dev", ())
  assert buttons(v) == (True, True, False)


@pytest.mark.parametrize(("state", "text"), [("downloading...", "받는 중…"), ("finalizing update...", "설치 준비 중…")])
def test_downloading(state, text):
  v = view(updater_state=state, fetch_available=True, new_version="2026.12.1", new_notes=NOTES, new_commit="c" * 40)
  assert (v.status, v.summary, v.busy_status) == (text, text, text)
  assert (v.versions, v.target_commit, v.newer_commit, v.notes) == ("0.0.0-dev", "", "", ())
  assert buttons(v) == (False, False, False)


def test_checking():
  v = view(updater_state="checking...")
  assert (v.status, v.summary) == ("확인하는 중…", "확인하는 중…")
  assert buttons(v) == (False, False, False)


# --- what is staged (finalized) versus what the remote has. B = the finalized build, C = a newer remote commit.
READY_NOTES = ("B 의 첫째", "B 의 둘째", "B 의 셋째")
NEW_NOTES = ("C 의 첫째", "C 의 둘째")


def test_ready_and_the_remote_is_the_same_build():
  v = view(update_ready=True, ready_version="2026.12.1", ready_notes=READY_NOTES, new_version="2026.12.1", new_notes=READY_NOTES)
  assert (v.status, v.summary) == ("업데이트 준비됨 · 재부팅하면 적용돼요", "업데이트 준비됨")
  assert (v.versions, v.notes) == ("0.0.0-dev → 2026.12.1", READY_NOTES)
  assert buttons(v) == (True, False, True)
  assert (v.fetch_version, v.reboot_version) == ("", "2026.12.1")


def test_ready_b_while_the_remote_has_a_newer_c():
  """Reboot installs B, so the card shows B; 받기 stays for C, named on its button and in one line."""
  v = view(update_ready=True, fetch_available=True, ready_version="2026.12.1", ready_notes=READY_NOTES,
           new_version="2026.12.2", new_notes=NEW_NOTES)
  assert v.status == "업데이트 준비됨 · 재부팅하면 적용돼요"
  assert v.versions == "0.0.0-dev → 2026.12.1"
  assert v.notes == (*READY_NOTES[:2], "더 새 버전 있음 · 2026.12.2")
  assert not any("C 의" in note for note in v.notes)
  assert buttons(v) == (True, True, True)
  assert (v.fetch_version, v.reboot_version) == ("2026.12.2", "2026.12.1")


def test_ready_without_the_finalized_release_file_uses_the_remote_info_only_when_it_is_the_same_build():
  same = view(update_ready=True, new_version="2026.12.1", new_notes=NEW_NOTES)
  assert (same.versions, same.notes, same.reboot_version) == ("0.0.0-dev → 2026.12.1", NEW_NOTES, "2026.12.1")
  newer = view(update_ready=True, fetch_available=True, new_version="2026.12.2", new_notes=NEW_NOTES)
  assert (newer.versions, newer.reboot_version) == ("0.0.0-dev", "")
  assert newer.notes == ("더 새 버전 있음 · 2026.12.2",)
  assert buttons(newer) == (True, True, True)


# --- feedback when updated does not answer, cannot run, or fails


def test_failed_shows_the_first_line_of_the_error():
  v = view(failed=True, error="command failed: git ls-remote")
  assert (v.status, v.summary) == ("업데이트를 확인하지 못했어요", "업데이트를 확인하지 못했어요")
  assert v.notes == ("command failed: git ls-remote",)
  assert buttons(v) == (True, False, False)


def test_a_failed_check_with_a_known_new_version_still_says_it_failed():
  """The check found a version and the download then failed (the pass checked, UpdateFailedCount is up): the failure
  must win over 「새 버전 있음」, while 받기 and 지금 확인 stay. A failed check itself knows no remote (test_truth_table)."""
  v = view(failed=True, fetch_available=True, new_version="2026.12.2", error="command failed: git fetch")
  assert (v.status, v.summary) == ("업데이트를 확인하지 못했어요", "업데이트를 확인하지 못했어요")
  assert v.notes == ("command failed: git fetch",)
  assert buttons(v) == (True, True, False) and v.fetch_version == "2026.12.2"


@pytest.mark.parametrize("fetch_available", [False, True])
def test_a_staged_update_stays_installable_after_a_failed_check(fetch_available):
  """What is staged still installs; the card says so and adds that the last check failed."""
  v = view(update_ready=True, failed=True, fetch_available=fetch_available, ready_version="2026.12.1", ready_notes=READY_NOTES,
           new_version="2026.12.2")
  assert v.status == "업데이트 준비됨 · 재부팅하면 적용돼요"
  assert v.notes[-1] == "업데이트를 확인하지 못했어요" and len(v.notes) <= 3
  assert v.notes[0] == READY_NOTES[0]
  assert buttons(v) == (True, fetch_available, True)


def test_failed_before_any_check_is_a_failure_not_not_checked():
  assert view(failed=True, checked=False).status == "업데이트를 확인하지 못했어요"


@pytest.mark.parametrize("kind,text", [("check", "확인하는 중…"), ("fetch", "받는 중…")])
def test_a_request_shows_at_once_then_times_out(kind, text):
  pending = PendingRequest(kind, since=100.0)
  v = view(pending=pending, now=100.0 + upd.UPDATER_TIMEOUT - 0.1, fetch_available=True)
  assert v.status == text and buttons(v) == (False, False, False)
  v = view(pending=pending, now=100.0 + upd.UPDATER_TIMEOUT, fetch_available=True)
  assert (v.status, v.summary) == ("업데이트 프로그램이 응답하지 않아요", "업데이트 프로그램이 응답하지 않아요")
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
  assert v.status == "확인하는 중…", "a request the updater answered never times out"


@pytest.mark.parametrize("disable,time_valid,text", [
  (True, True, "이 기기에서는 업데이트가 꺼져 있어요"),
  (True, False, "이 기기에서는 업데이트가 꺼져 있어요"),
  (False, False, "인터넷에 연결하면 업데이트를 확인할 수 있어요"),
  (False, True, None),
])
def test_why_a_request_cannot_run(disable, time_valid, text):
  assert check_blocker(disable, time_valid, tr=ko_tr) == text


def test_no_local_release_file():
  assert update_view(snap(fetch_available=True, new_version="2026.12.1"), None, tr=ko_tr).versions == "- → 2026.12.1"


INSTALLED, STAGED, REMOTE, NEWER = "a" * 40, "b" * 40, "c" * 40, "d" * 40


def pass_record(pick="release", done=0, ok=True, remote=REMOTE) -> dict:
  return {"done": done, "pick": pick, "ok": ok, "remote": remote if ok else None}


def staged_record(branch="release", commit=STAGED, version="2026.12.1", notes=READY_NOTES) -> dict:
  return {"branch": branch, "commit": commit, "version": version, "notes": list(notes)}


def device(branch="release", commit=INSTALLED, adopted=None, slot=None) -> Params:
  params = Params()
  params.put("GitBranch", branch)
  params.put("GitCommit", commit)
  params.put("UpdaterState", "idle")
  if adopted is not None:
    params.put("IonpilotTargetBranch", adopted)
  if slot is not None:
    params.put("UpdaterTargetBranch", slot)
  return params


def card(params, staged=None, pending=None, now=0.0):
  return update_view(read_snapshot(params, staged), "0.0.0-dev", tr=ko_tr, pending=pending, now=now)


@pytest.mark.parametrize("language,translated,expected", [
  ("main_ko", True, (("준비",), ("새 버전",))),
  ("main_en", True, (("Ready",), ("New version",))),
  ("main_en", False, ((), ())),
])
def test_the_update_card_reads_release_notes_in_the_device_language(language, translated, expected):
  params = device()
  params.put("LanguageSetting", language)
  params.put("IonpilotUpdaterPass", pass_record())
  staged = staged_record(notes=("준비",))
  release = {"branch": "release", "commit": REMOTE, "version": "2026.12.2", "notes": ["새 버전"]}
  if translated:
    staged["notes_en"] = ["Ready"]
    release["notes_en"] = ["New version"]
  params.put("IonpilotNewRelease", release)
  snapshot = read_snapshot(params, staged)
  assert (snapshot.ready_notes, snapshot.new_notes) == expected
  assert snapshot.update_ready and snapshot.fetch_available


# --- the card and its buttons (replan §3a): S = an installable staged build that is not what runs, R = this pick's remote


S_SAME = staged_record(commit=REMOTE)  # staged and the remote are the same build
S_OLDER = staged_record(commit=STAGED)  # staged B while the remote has C


@pytest.mark.parametrize("name,setup,staged,status,buttons_", [
  ("pending pick", {"slot": "agnos-stock-test", "adopted": "release"}, None, "확인하는 중…", (False, False, False)),
  ("no pass", {}, None, "확인 전", (True, False, False)),
  ("no pass, staged", {}, S_SAME, "업데이트 준비됨 · 재부팅하면 적용돼요", (True, False, True)),
  ("failed", {"record": pass_record(ok=False), "failed": True}, None, "업데이트를 확인하지 못했어요", (True, False, False)),
  ("failed, staged", {"record": pass_record(ok=False), "failed": True}, S_SAME, "업데이트 준비됨 · 재부팅하면 적용돼요", (True, False, True)),
  ("missing", {"record": pass_record(remote=None)}, None, "이 채널에는 아직 버전이 없어요", (True, False, False)),
  ("missing, staged", {"record": pass_record(remote=None)}, S_SAME, "업데이트 준비됨 · 재부팅하면 적용돼요", (True, False, True)),
  ("staged is the remote", {"record": pass_record()}, S_SAME, "업데이트 준비됨 · 재부팅하면 적용돼요", (True, False, True)),
  ("staged B, remote C", {"record": pass_record()}, S_OLDER, "업데이트 준비됨 · 재부팅하면 적용돼요", (True, True, True)),
  ("remote is new", {"record": pass_record()}, None, "새 버전 있음", (True, True, False)),
  ("up to date", {"record": pass_record(remote=INSTALLED)}, None, "최신 버전이에요", (True, False, False)),
  ("same commit, another branch", {"adopted": "agnos-stock-test", "record": pass_record(pick="agnos-stock-test", remote=INSTALLED)}, None,
   "새 버전 있음", (True, True, False)),
  ("staged is what runs", {"record": pass_record(remote=INSTALLED)}, staged_record(commit=INSTALLED), "최신 버전이에요",
   (True, False, False)),
  ("another pick's pass", {"adopted": "agnos-stock-test", "record": pass_record(pick="release")}, None, "확인 전", (True, False, False)),
  ("another pick's build", {"adopted": "agnos-stock-test", "record": pass_record(pick="agnos-stock-test")}, S_SAME, "새 버전 있음",
   (True, True, False)),
  ("busy", {"record": pass_record(), "state": "checking..."}, S_OLDER, "확인하는 중…", (False, False, False)),
])
def test_truth_table(name, setup, staged, status, buttons_):
  params = device(adopted=setup.get("adopted"), slot=setup.get("slot"))
  if "record" in setup:
    params.put("IonpilotUpdaterPass", setup["record"])
  if setup.get("failed"):
    params.put("UpdateFailedCount", 1)
  if "state" in setup:
    params.put("UpdaterState", setup["state"])
  v = card(params, staged)
  assert (v.status.split(" · ")[0] if status == "새 버전 있음" else v.status, buttons(v)) == (status, buttons_), name


def test_the_snapshot_reads_the_records_for_the_current_pick():
  params = device()
  assert read_snapshot(params, None) == snap(updater_state="idle", checked=False)
  params.put("UpdaterState", "downloading...")
  params.put("UpdateFailedCount", 2)
  params.put("IonpilotUpdaterPass", pass_record(done=5, remote=NEWER))
  params.put("IonpilotNewRelease", {"branch": "release", "commit": NEWER, "version": "2026.12.2", "notes": list(NOTES)})
  params.put("LastUpdateException", "command failed: ['git', 'fetch']\nfatal: unable to access")
  assert read_snapshot(params, S_OLDER) == UpdateSnapshot("downloading...", True, True, True, True, "2026.12.2", NOTES,
                                                          "2026.12.1", READY_NOTES, "command failed: ['git', 'fetch']",
                                                          channel_missing=False, done=5, pending_pick=False,
                                                          new_commit=NEWER, ready_commit=STAGED)


def test_the_stock_flags_are_not_read():
  """UpdaterFetchAvailable / UpdateAvailable are untagged; the card derives its facts itself."""
  params = device()
  params.put_bool("UpdaterFetchAvailable", True)
  params.put_bool("UpdateAvailable", True)
  s = read_snapshot(params, None)
  assert (s.fetch_available, s.update_ready) == (False, False)


def test_records_for_another_pick_are_ignored_but_still_acknowledge_requests():
  params = device(adopted="agnos-stock-test")
  params.put("IonpilotUpdaterPass", pass_record(pick="release", done=7, remote=NEWER))
  params.put("IonpilotNewRelease", {"branch": "release", "commit": NEWER, "version": "2026.12.2", "notes": []})
  s = read_snapshot(params, None)
  assert (s.fetch_available, s.update_ready, s.checked, s.new_version, s.ready_version) == (False, False, False, None, None)
  assert s.done == 7, "acknowledging a request does not depend on the pick"


def test_release_info_only_for_pick_and_remote_commit():
  """r2 scenario 5, and the release of a remote commit that moved on: neither is this pick's pending version."""
  params = device(adopted="agnos-stock-test")
  params.put("IonpilotUpdaterPass", pass_record(pick="agnos-stock-test", remote=NEWER))
  params.put("IonpilotNewRelease", {"branch": "release", "commit": NEWER, "version": "LTS", "notes": ["LTS 변경"]})
  assert (read_snapshot(params, None).new_version, read_snapshot(params, None).new_notes) == (None, ())
  params.put("IonpilotNewRelease", {"branch": "agnos-stock-test", "commit": REMOTE, "version": "OLD", "notes": []})
  assert read_snapshot(params, None).new_version is None
  params.put("IonpilotNewRelease", {"branch": "agnos-stock-test", "commit": NEWER, "version": "BETA", "notes": []})
  assert read_snapshot(params, None).new_version == "BETA"


@pytest.mark.parametrize("notes", [[1, 2], ["ok", None], None, {"a": 1}])
def test_odd_notes_are_ignored(notes):
  params = device()
  params.put("IonpilotUpdaterPass", pass_record())
  params.put("IonpilotNewRelease", {"branch": "release", "commit": REMOTE, "version": "2026.12.2", "notes": notes})
  assert read_snapshot(params, None).new_notes == ()


@pytest.mark.parametrize("record", [["release"], {"pick": "release"}, {"done": "x", "pick": "release", "ok": True},
                                    {"done": 3, "ok": True}, {"done": 3, "pick": "release", "ok": "yes"},
                                    {"done": 3, "pick": "release", "ok": True, "remote": 5}])
def test_an_odd_pass_record_is_no_record(record):
  params = device()
  params.put("IonpilotUpdaterPass", record)
  s = read_snapshot(params, None)
  assert (s.checked, s.done, s.fetch_available, s.channel_missing) == (False, 0, False, False)


# The names come from the channel-name table (selfdrive/hioniq/channels.py): the same English word in every language.
@pytest.mark.parametrize("adopted,slot,git_branch,value", [
  ("release", None, "release", "Release"),
  ("agnos-stock-test", "agnos-stock-test", "release", "agnos-stock-test"),
  ("release", "agnos-stock-test", "release", "agnos-stock-test"),          # just picked, not adopted yet: the user's choice
  ("master", None, "release", "master"),                     # a stock-selector pick, shown as is
  (None, None, "feature/staging", "feature/staging"),                   # never picked: show the checked-out branch
  (None, None, "local/dev", "local/dev"),
])
def test_the_channel_row_shows_the_adopted_or_the_pending_pick(adopted, slot, git_branch, value):
  params = device(branch=git_branch, adopted=adopted, slot=slot)
  assert channel_value(shown_pick(params)) == value


def test_ui_resolver_passes_device_type():
  params = device(branch="release", adopted="release3")
  assert effective_pick(params, "tizi") == "release-tizi"
  assert effective_pick(params, "mici") == "release3"
  params.put("IonpilotUpdaterPass", pass_record(pick="release-tizi"))
  assert read_snapshot(params, None, "tizi").checked is True
  assert read_snapshot(params, None, "mici").checked is False


# --- requests: written before the wake, acknowledged by the pass that took them


def test_write_request_counts_up():
  params = device()
  assert write_request(params, "check", "release") == 1
  assert write_request(params, "fetch", "agnos-stock-test") == 2
  assert params.get("IonpilotUpdateRequest") == {"id": 2, "kind": "fetch", "pick": "agnos-stock-test"}
  params.put("IonpilotUpdateRequest", ["odd"])
  assert write_request(params, "check", "release") == 1


def test_request_pending_until_done_id():
  pending = PendingRequest("check", since=1.0, id=4)
  assert follow_request(pending, "idle", done=3) == pending, "the pass that finished took an older request"
  assert follow_request(pending, "idle", done=4) is None
  assert follow_request(pending, "idle", done=9) is None


def test_pending_pick_shows_checking_and_no_buttons():
  params = device(adopted="release", slot="agnos-stock-test")
  params.put("IonpilotUpdaterPass", pass_record())
  v = card(params, S_OLDER, now=1000.0)
  assert (v.status, buttons(v)) == ("확인하는 중…", (False, False, False)), "no button acts on a pick being adopted"


# --- the reboot button: only the on-disk record, by the launcher's own check (gate r3 finding 3)


@pytest.fixture
def finalized(tmp_path):
  path = tmp_path / "finalized"
  path.mkdir()
  (path / MARKER).touch()
  write_record(str(path), "release", STAGED, "2026.12.1", list(READY_NOTES))
  return path


def test_reboot_only_when_installable_on_disk(finalized):
  check = StagedCheck(str(finalized), head=lambda: STAGED)
  params = device()
  assert buttons(card(params, check("release")))[2] is True
  assert check("agnos-stock-test") is None, "a build for another pick"
  (finalized / MARKER).unlink()
  assert check("release") is None, "no marker"
  (finalized / MARKER).touch()
  stale = StagedCheck(str(finalized), head=lambda: NEWER)
  assert stale("release") is None, "the record names another commit than the staged tree"


def test_reboot_hidden_after_record_removed_even_with_old_pass(finalized):
  """updated restarted (onroad and back): it removes the record before its first wait. The last pass is still the
  one that staged the build, and no new pass has run."""
  check = StagedCheck(str(finalized), head=lambda: STAGED)
  params = device()
  params.put("IonpilotUpdaterPass", pass_record(remote=STAGED))
  assert buttons(card(params, check("release"))) == (True, False, True)
  clear_record(str(finalized))
  assert buttons(card(params, check("release"))) == (True, True, False), "받기 again: the remote is not what runs"


def test_the_check_runs_git_only_when_the_files_change(finalized):
  heads = []
  check = StagedCheck(str(finalized), head=lambda: heads.append(1) or STAGED)
  for _ in range(5):
    assert check("release") is not None
  assert len(heads) == 1
  write_record(str(finalized), "release", STAGED, "2026.12.2", [])
  assert check("release")["version"] == "2026.12.2" and len(heads) == 2
  assert check.fresh("release") is not None and len(heads) == 3, "fresh() never uses the cache (the reboot tap)"


def test_fetch_offered_after_invalidation_in_manual_mode(finalized):
  """Stock invalidates the staged build when updated restarts; the merged overlay already holds the remote commit, so
  stock's fetch flag stays off. The card still offers 받기, and 받기 finalizes again."""
  params = device()
  params.put("IonpilotUpdateMode", 1)
  params.put_bool("UpdaterFetchAvailable", False)
  params.put("IonpilotUpdaterPass", pass_record(remote=STAGED))
  clear_record(str(finalized))
  (finalized / MARKER).unlink()
  v = card(params, StagedCheck(str(finalized), head=lambda: STAGED)("release"))
  assert buttons(v) == (True, True, False)


KO_STRINGS = [
  ("ionpilot update", "오닉파일럿\n업데이트"),
  ("Up to date", "최신 버전이에요"),
  ("New version available", "새 버전 있음"),
  ("Downloading...", "받는 중…"),
  ("Checking...", "확인하는 중…"),
  ("Update ready", "업데이트 준비됨"),
  ("Update ready - reboot to apply", "업데이트 준비됨 · 재부팅하면 적용돼요"),
  ("{} -> {}", "{} → {}"),
  ("{} - {}", "{} · {}"),
  ("Couldn't check for updates", "업데이트를 확인하지 못했어요"),
  ("check now", "지금 확인"),
  ("download", "받기"),
  ("reboot to apply", "재부팅해서 적용"),
  ("update method", "업데이트 방식"),
  ("download automatically", "자동으로 받아 두기"),
  ("check, then download", "확인 후 받기"),
  ("don't download automatically on mobile data (hotspot)", "모바일 데이터\n(핫스팟)에서는\n자동으로 받지 않기"),
  ("update channel", "업데이트 채널"),
  ("Not checked yet", "확인 전"),
  ("The updater did not respond", "업데이트 프로그램이 응답하지 않아요"),
  ("Updates are turned off on this device", "이 기기에서는 업데이트가 꺼져 있어요"),
  ("Connect to the internet to check for updates", "인터넷에 연결하면 업데이트를 확인할 수 있어요"),
  ("Newer version available - {}", "더 새 버전 있음 · {}"),
  ("Newer version available", "더 새 버전 있음"),
]


@pytest.mark.parametrize("msgid,ko", KO_STRINGS)
def test_every_string_is_in_korean(msgid, ko):
  assert KO[msgid] == ko


def test_the_device_font_atlas_has_the_separators():
  """The device builds its Korean atlas from app_ko.po's characters (assets/fonts/process.py): a glyph missing there draws as '?'."""
  po = (TRANSLATIONS_DIR / "app_ko.po").read_text(encoding="utf-8")
  for char in "·→…":
    assert char in po, char


def test_the_english_texts_draw_with_the_latin_atlas():
  """A device left in English draws these with the Latin atlas, which has no ·, → or … (only app_ko.po's atlas does)."""
  assert all(msgid.isascii() for msgid, _ in KO_STRINGS)
  v = update_view(snap(fetch_available=True, new_version="2026.12.1"), "0.0.0-dev", tr=lambda text: text)
  assert v.status.isascii() and v.versions.isascii()
  for state in ("checking...", "downloading..."):
    assert update_view(snap(updater_state=state), "0.0.0-dev", tr=lambda text: text).status.isascii()
  assert update_view(snap(update_ready=True), "0.0.0-dev", tr=lambda text: text).status.isascii()
  both = update_view(snap(update_ready=True, fetch_available=True, ready_version="1", new_version="2"), "0", tr=lambda text: text)
  assert all(line.isascii() for line in (both.versions, *both.notes))


def test_the_texts_go_through_tr():
  assert upd.MODE_LABELS == ("download automatically", "check, then download")


def test_the_picker_marks_the_current_channel_in_korean():
  assert KO["current channel"] == "지금 채널"



# --- the missing channel comes from this pick's successful pass only (r2 scenario 6)


@pytest.mark.parametrize("record,missing", [
  (pass_record(pick="agnos-stock-test", remote=None), True),
  (pass_record(pick="agnos-stock-test"), False),
  (pass_record(pick="agnos-stock-test", ok=False), False),   # a failed check knows nothing about the remote
  (pass_record(pick="release", remote=None), False),     # another pick's pass
  (None, False),
])
def test_a_channel_the_remote_lacks(record, missing):
  params = device(adopted="agnos-stock-test")
  params.put("UpdaterAvailableBranches", "release")  # the stock list is never read
  if record is not None:
    params.put("IonpilotUpdaterPass", record)
  assert read_snapshot(params, None).channel_missing is missing


def test_r2_scenario_6_a_failed_check_shows_the_connection_error_not_a_cached_missing_channel():
  """beta was missing on an earlier pass; beta is published; the device is offline and the check fails."""
  params = device(adopted="agnos-stock-test")
  params.put("IonpilotUpdaterPass", pass_record(pick="agnos-stock-test", done=1, remote=None))
  assert card(params).status == "이 채널에는 아직 버전이 없어요"
  params.put("IonpilotUpdaterPass", pass_record(pick="agnos-stock-test", done=2, ok=False))
  params.put("UpdateFailedCount", 1)
  params.put("LastUpdateException", "command failed: git ls-remote")
  v = card(params)
  assert v.status == "업데이트를 확인하지 못했어요" and v.notes == ("command failed: git ls-remote",)


def test_a_missing_channel_says_so_and_offers_no_download():
  v = view(channel_missing=True, fetch_available=True)
  assert (v.status, v.summary) == ("이 채널에는 아직 버전이 없어요", "이 채널에는 아직 버전이 없어요")
  assert buttons(v) == (True, False, False)


def test_a_missing_channel_is_in_korean():
  assert KO["No version on this channel yet"] == "이 채널에는 아직 버전이 없어요"


def test_the_snapshot_uses_the_pick_it_is_given():
  """One pick sample per render: the card and 받기's branch come from the same read (gate r4 open item a)."""
  params = device(adopted="agnos-stock-test")
  params.put("IonpilotUpdaterPass", pass_record(pick="release", remote=NEWER))
  s = read_snapshot(params, None, pick="release")
  assert (s.checked, s.fetch_available) == (True, True), "the card for the sampled pick, not a second read (beta)"


def test_failed_download_keeps_the_checked_commit_in_the_retry_offer():
  params = device()
  params.put("IonpilotUpdaterPass", pass_record(remote=REMOTE, done=1))
  params.put("IonpilotNewRelease", {"branch": "release", "commit": REMOTE, "version": "2026.12.2", "notes": ["새 버전"]})
  params.put("UpdateFailedCount", 1)
  params.put("LastUpdateException", "command failed: git fetch")

  actual = card(params)
  assert actual.can_fetch
  assert (actual.fetch_version, actual.target_commit) == ("2026.12.2", REMOTE[:7])


def test_download_tap_hides_both_commits_and_old_notes_while_updater_is_idle():
  params = device()
  params.put("IonpilotUpdaterPass", pass_record(remote=REMOTE, done=1))
  params.put("IonpilotNewRelease", {"branch": "release", "commit": REMOTE, "version": "2026.12.2", "notes": ["새 버전"]})
  params.put("IonpilotUpdateRequest", {"id": 1, "kind": "check", "pick": "release"})
  before = card(params, S_OLDER)
  assert before.can_fetch and before.notes
  assert (before.target_commit, before.newer_commit) == (STAGED[:7], REMOTE[:7])

  request_id = write_request(params, "fetch", "release")
  assert params.get("UpdaterState") == "idle"
  after = card(params, S_OLDER, pending=PendingRequest("fetch", since=2.0, id=request_id), now=2.0)
  assert after.status == "받는 중…"
  assert (after.target_commit, after.newer_commit, after.notes) == ("", "", ())


def test_a_taken_then_interrupted_download_clears_and_offers_download_again():
  """Gate r5, the screen: 받기 (id 2) was taken, updated was killed mid-download (UpdaterState left at downloading),
  then restarted (idle) and has not published yet. The tap is no longer pending, and the card offers 받기 again."""
  pending = PendingRequest("fetch", since=1.0, id=2)
  assert follow_request(pending, "idle", done=1, taken=1) == pending, "not taken yet: still waiting"
  assert follow_request(pending, "checking...", done=1, taken=1) == pending
  taken = follow_request(pending, "downloading...", done=1, taken=2)
  assert taken is not None and taken.responded
  assert follow_request(taken, "downloading...", done=1, taken=2) == taken, "killed: the stale busy state stays until restart"
  assert follow_request(pending, "idle", done=1, taken=2) is None, "taken, and updated is idle again: no 「받는 중…」 forever"
  params = device()
  params.put("IonpilotUpdaterPass", pass_record(done=1))
  params.put("IonpilotUpdateTaken", 2)
  assert buttons(card(params)) == (True, True, False)


# --- Item 7: the notice and the 「지금 업데이트할까요?」 prompt, from the card's own ready build


def test_ready_is_the_cards_staged_build():
  """Ready (the notice, the prompt) is exactly the card's S: the launcher would install it and it is not what runs."""
  params = device()
  for record, pick, ready in ((staged_record(), "release", True),
                              (None, "release", False),
                              (staged_record(commit=INSTALLED), "release", False),  # what runs: nothing to install
                              (staged_record(branch="agnos-stock-test"), "release", False),
                              (staged_record(branch="agnos-stock-test", commit=INSTALLED), "agnos-stock-test", True)):
    staged = upd.ready_build(params, record, pick)
    assert (staged is not None) is ready, (record, pick)
    assert read_snapshot(params, record, pick=pick).update_ready is ready, "one definition for the card and the prompt"
  staged = upd.ready_build(params, staged_record(), "release")
  assert (staged.branch, staged.commit, staged.version) == ("release", STAGED, "2026.12.1")


def test_ready_needs_a_build_unless_the_staged_tree_is_prebuilt(finalized):
  """The launcher builds after the swap when the tree has no `prebuilt` file (launch_chffrplus.sh)."""
  params = device()
  check = StagedCheck(str(finalized), head=lambda: STAGED)
  assert upd.ready_build(params, check.fresh("release"), "release").needs_build is True
  (finalized / "prebuilt").touch()
  assert upd.ready_build(params, check.fresh("release"), "release").needs_build is False
  assert upd.ready_build(params, staged_record(), "release").needs_build is True, "unknown: the longer estimate"


def test_the_prompt_says_how_long_from_the_one_estimate():
  from openpilot.selfdrive.hioniq.update_apply import APPLY_MINUTES, Staged
  (blo, bhi), (lo, hi) = APPLY_MINUTES[False], APPLY_MINUTES[True]
  prebuilt, source = Staged("release", STAGED, needs_build=False), Staged("release", STAGED, needs_build=True)
  assert upd.prompt_text(prebuilt, tr=ko_tr) == f"지금 업데이트할까요?\n약 {blo}–{bhi}분 걸려요"
  assert upd.prompt_text(source, tr=ko_tr) == f"지금 업데이트할까요?\n약 {lo}–{hi}분 걸려요\n(재부팅 후 빌드 포함)"
  for staged in (prebuilt, source):
    assert upd.prompt_text(staged, tr=lambda text: text).isascii()


def test_the_notice_names_the_staged_build():
  from openpilot.selfdrive.hioniq.update_apply import Staged
  assert upd.notice_text(Staged("release", STAGED, "2026.12.1"), "0.0.0-dev", tr=ko_tr) == \
    ("업데이트 준비됐어요", "0.0.0-dev → 2026.12.1\n눌러서 업데이트")
  assert upd.notice_text(Staged("release", STAGED), "0.0.0-dev", tr=ko_tr) == ("업데이트 준비됐어요", "눌러서 업데이트")
  title, body = upd.notice_text(Staged("release", STAGED, "2026.12.1"), "0.0.0-dev", tr=lambda text: text)
  assert title.isascii() and body.isascii()


APPLY_STRINGS = [
  ("Your update is ready", "업데이트 준비됐어요"),
  ("Tap to update", "눌러서 업데이트"),
  ("Update now?\nIt takes about {}-{} min", "지금 업데이트할까요?\n약 {}–{}분 걸려요"),
  ("Update now?\nIt takes about {}-{} min\n(with the build after the reboot)",
   "지금 업데이트할까요?\n약 {}–{}분 걸려요\n(재부팅 후 빌드 포함)"),
  ("update now", "지금 업데이트"),
  ("later", "나중에"),
]


@pytest.mark.parametrize("msgid,ko", APPLY_STRINGS)
def test_every_prompt_string_is_in_korean(msgid, ko):
  assert msgid.isascii()
  assert KO[msgid] == ko


def test_every_atlas_has_the_en_dash():
  """「약 1–3분」: U+2013 goes into every atlas the build generates (assets/fonts/process.py), Latin and Korean."""
  from openpilot.selfdrive.assets.fonts import process
  assert "–" in process.EXTRA_CHARS


@pytest.mark.parametrize("current,target,expected", [
  ("2026.12.1", "2026.12.2", "2026.12.1 → 2026.12.2"),
  ("2026.12.1", "2026.12.1", "2026.12.1"),
  ("0.0.0-dev", "0.0.0-dev", "0.0.0-dev"),
  ("0.0.0-dev", "2026.12.1", "0.0.0-dev → 2026.12.1"),
  ("2026.12.1", "0.0.0-dev", "2026.12.1 → 0.0.0-dev"),
  ("2026.12.1", None, "2026.12.1"),
])
def test_the_card_identifies_the_current_and_target_builds(current, target, expected):
  for fields in (
    {"fetch_available": True, "new_version": target, "new_commit": "c" * 40},
    {"update_ready": True, "ready_version": target, "ready_commit": "c" * 40},
  ):
    actual = update_view(snap(**fields), current, tr=ko_tr)
    assert (actual.versions, actual.target_commit) == (expected, "ccccccc")


def test_automatic_download_does_not_use_the_previous_pass_installed_commit():
  params = device()
  params.put("IonpilotUpdaterPass", pass_record(remote=INSTALLED))
  params.put("UpdaterState", "downloading...")
  snapshot = read_snapshot(params, None)
  assert snapshot.new_commit == INSTALLED
  actual = update_view(snapshot, "2026.12.1", tr=ko_tr)
  assert (actual.status, actual.versions, actual.target_commit) == ("받는 중…", "2026.12.1", "")


@pytest.mark.parametrize("legacy", ["ionpilot", "ionpilot-beta", "ionpilot-staging"])
def test_legacy_slot_has_release_label_before_adoption(legacy):
  params = Params()
  params.put("GitBranch", "local/dev")
  params.put("UpdaterTargetBranch", legacy)
  assert channel_value(shown_pick(params)) == "Release"


def test_notice_distinguishes_an_equal_version():
  from openpilot.selfdrive.hioniq.update_apply import Staged

  staged = Staged("release", STAGED, "0.0.0-dev")
  assert upd.notice_text(staged, "0.0.0-dev", tr=ko_tr)[1] == "0.0.0-dev (bbbbbbb)\n눌러서 업데이트"


# --- the home screen's mark beside the network icon


@pytest.mark.parametrize("kw,badge", [
  ({}, None),                                                               # up to date
  ({"fetch_available": True}, upd.BADGE_AVAILABLE),                        # 받기 offered
  ({"fetch_available": True, "failed": True}, upd.BADGE_AVAILABLE),        # a later check failed: still newer
  ({"update_ready": True}, upd.BADGE_READY),                               # only 재부팅해서 적용 left
  ({"update_ready": True, "fetch_available": True}, upd.BADGE_READY),      # staged installs; a newer one waits
  ({"updater_state": "downloading...", "fetch_available": True}, upd.BADGE_DOWNLOADING),
  ({"updater_state": "finalizing update...", "update_ready": True}, upd.BADGE_DOWNLOADING),
  ({"updater_state": "checking...", "fetch_available": True}, upd.BADGE_AVAILABLE),
  ({"fetch_available": True, "pending_pick": True}, None),                 # a new pick: nothing known for it yet
  ({"checked": False}, None),
])
def test_home_badge(kw, badge):
  assert upd.home_badge(snap(**kw)) == badge


def test_home_badge_labels_are_translated():
  assert {k: ko_tr(v) for k, v in upd.BADGE_LABELS.items()} == {
    upd.BADGE_AVAILABLE: "새 버전", upd.BADGE_DOWNLOADING: "받는 중…", upd.BADGE_READY: "설치 준비됨"}


def test_home_badge_follows_the_staged_record_and_the_remote(tmp_path):
  """From real params and a real staged record, as current_badge reads them."""
  params = Params()
  params.put("GitBranch", "release")
  params.put("GitCommit", "a" * 40)
  params.remove("IonpilotTargetBranch")
  params.remove("UpdaterTargetBranch")
  params.put("UpdaterState", "idle")
  params.put("IonpilotUpdaterPass", {"done": 0, "pick": "release", "ok": True, "remote": "b" * 40})
  assert upd.home_badge(read_snapshot(params, None, pick="release")) == upd.BADGE_AVAILABLE
  staged = {"branch": "release", "commit": "b" * 40, "version": "2026.12.13", "notes": []}
  assert upd.home_badge(read_snapshot(params, staged, pick="release")) == upd.BADGE_READY
  params.put("IonpilotUpdaterPass", {"done": 0, "pick": "release", "ok": True, "remote": "a" * 40})
  assert upd.home_badge(read_snapshot(params, None, pick="release")) is None
