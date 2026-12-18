"""system/updated with the oniq deltas: the real main loop, with git, the overlay and the vehicle replaced by doubles."""
import shutil
import uuid

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import updater as oniq_updater
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.system.updated import updated

NEW = "b" * 40
RUNNING = "a" * 40


class Stop(Exception):
  pass


@pytest.fixture
def params(monkeypatch):
  monkeypatch.setenv("OPENPILOT_PREFIX", f"oniq-updated-{uuid.uuid4().hex[:8]}")
  p = Params()
  yield p
  shutil.rmtree(p.get_param_path(), ignore_errors=True)


@pytest.fixture
def loop(params, monkeypatch, tmp_path):
  """Run updated.main() for `passes` passes after the startup wait. Returns what happened."""
  monkeypatch.setattr(updated, "LOCK_FILE", str(tmp_path / "lock"))
  monkeypatch.setattr(updated, "STAGING_ROOT", str(tmp_path / "staging"))
  monkeypatch.setattr(updated, "init_overlay", lambda: None)
  monkeypatch.setattr(updated, "system_time_valid", lambda: True)
  monkeypatch.setattr(updated.os, "setpgrp", lambda: None)
  monkeypatch.setattr(updated.Updater, "set_params", lambda self, *a: None)
  state = {"fetches": [], "sleeps": [], "remote": {ONIQ_CHANNEL: NEW, "release": "c" * 40}, "block": None,
           "needed": True, "idle_at_publish": [], "signal": None, "expected": []}

  def check(self):
    self.branches = dict(state["remote"])
  monkeypatch.setattr(updated.Updater, "check_for_update", check)
  def fetch(self, expected=None):
    state["fetches"].append(self.target_branch)
    state["expected"].append(expected)
  monkeypatch.setattr(updated.Updater, "fetch_update", fetch)
  monkeypatch.setattr(updated.Updater, "download_needed", property(lambda self: state["needed"]))
  monkeypatch.setattr(oniq_updater, "auto_fetch_block", lambda: state["block"])
  real_publish = updated.Updater.publish_pass

  def publish(self, checked, done):
    state["idle_at_publish"].append(params.get("UpdaterState") == "idle")
    real_publish(self, checked, done)
  monkeypatch.setattr(updated.Updater, "publish_pass", publish)

  def run(passes=1):
    def sleep(self, t, wake=None):
      state["sleeps"].append(t)
      if len(state["sleeps"]) > passes:
        raise Stop
      if state["signal"] is not None and len(state["sleeps"]) == 1:
        self.user_request = state["signal"]
    monkeypatch.setattr(updated.WaitTimeHelper, "sleep", sleep)
    with pytest.raises(Stop):
      updated.main()
    return state
  run.state = state
  return run


def test_manual_by_default_checks_and_never_downloads(loop, params):
  state = loop()
  assert state["fetches"] == []
  assert params.get("OniqUpdaterPass") == {"done": 0, "pick": ONIQ_CHANNEL, "ok": True, "remote": NEW}
  assert params.get("UpdaterState") == "idle"
  assert state["sleeps"][-1] == oniq_updater.AUTO_CHECK_INTERVAL_S


def test_auto_downloads_when_nothing_blocks_it(loop, params):
  params.put_bool("OniqUpdateAuto", True, block=True)
  assert loop()["fetches"] == [ONIQ_CHANNEL]


@pytest.mark.parametrize("block", ["car is not parked", "ignition on without unmetered Wi-Fi"])
def test_auto_waits_for_the_car(loop, params, block):
  params.put_bool("OniqUpdateAuto", True, block=True)
  loop.state["block"] = block
  assert loop()["fetches"] == []


def test_auto_skips_what_is_already_staged_or_running(loop, params):
  params.put_bool("OniqUpdateAuto", True, block=True)
  loop.state["needed"] = False
  assert loop()["fetches"] == []


def test_metered_toggle(loop, params):
  params.put_bool("OniqUpdateAuto", True, block=True)
  params.put_bool("NetworkMetered", True, block=True)
  params.put_bool("OniqNoAutoOnMetered", True, block=True)
  assert loop()["fetches"] == []


def test_the_users_download_works_in_manual_mode(loop, params):
  params.put("OniqUpdateRequest", {"id": 7, "kind": "fetch", "pick": ONIQ_CHANNEL, "commit": NEW}, block=True)
  loop.state["block"] = "car is not parked"  # the user's tap is not an automatic download
  state = loop()
  assert state["fetches"] == [ONIQ_CHANNEL]
  assert params.get("OniqUpdateTaken") == 7
  assert params.get("OniqUpdaterPass")["done"] == 7


def test_results_are_published_before_idle(loop, params):
  params.put("OniqUpdateRequest", {"id": 1, "kind": "check", "pick": ONIQ_CHANNEL}, block=True)
  assert loop()["idle_at_publish"] == [False]
  assert params.get("UpdaterState") == "idle"


def test_a_check_never_downloads_but_follows_up_when_auto_would(loop, params):
  params.put_bool("OniqUpdateAuto", True, block=True)
  params.put("OniqUpdateRequest", {"id": 1, "kind": "check", "pick": ONIQ_CHANNEL}, block=True)
  state = loop()
  assert state["fetches"] == []
  assert state["sleeps"][-1] == oniq_updater.FOLLOW_UP_S


def test_missing_channel_is_nothing_to_download_not_a_failure(loop, params):
  loop.state["remote"] = {"release": "c" * 40, "master": "d" * 40}
  params.put("OniqUpdateRequest", {"id": 2, "kind": "fetch", "pick": ONIQ_CHANNEL, "commit": NEW}, block=True)
  state = loop()
  assert state["fetches"] == []
  assert params.get("OniqUpdaterPass") == {"done": 2, "pick": ONIQ_CHANNEL, "ok": True, "remote": None}
  assert state["sleeps"][-1] == oniq_updater.AUTO_CHECK_INTERVAL_S  # not the failed-retry interval


@pytest.mark.parametrize("slot", ["release", "ionpilot", "master"])
def test_the_stock_slot_never_changes_the_target(loop, params, slot):
  params.put("UpdaterTargetBranch", slot, block=True)
  params.put("OniqUpdateRequest", {"id": 1, "kind": "fetch", "pick": slot}, block=True)  # a request for another branch
  state = loop()
  assert state["fetches"] == []  # only a check: the offer named another pick
  assert params.get("OniqUpdaterPass")["pick"] == ONIQ_CHANNEL


def test_stock_sighup_downloads_the_channel(loop, params):
  loop.state["signal"] = updated.UserRequest.FETCH
  assert loop(passes=2)["fetches"] == [ONIQ_CHANNEL]


@pytest.mark.parametrize("branch", ["release", "ionpilot", "master"])
def test_fetch_update_refuses_any_other_branch(monkeypatch, params, branch):
  calls = []
  monkeypatch.setattr(updated, "resolve_pick", lambda *a: branch)
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: calls.append(cmd) or "")
  with pytest.raises(RuntimeError, match="not the update channel"):
    updated.Updater().fetch_update()
  assert calls == []
  assert params.get("UpdaterState") is None


def test_target_is_the_channel_whatever_is_checked_out(monkeypatch, params):
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: "release\n")
  params.put("UpdaterTargetBranch", "release", block=True)
  u = updated.Updater()
  assert u.target_branch == ONIQ_CHANNEL
  u.branches = {"release": "c" * 40}
  assert not u.target_on_remote and not u.download_needed


def test_download_needed(monkeypatch, params, tmp_path):
  monkeypatch.setattr(updated, "FINALIZED", str(tmp_path / "none"))
  heads = {updated.BASEDIR: RUNNING}
  monkeypatch.setattr(updated.Updater, "get_commit_hash", lambda self, path=None: heads.get(path, ""))
  monkeypatch.setattr(updated.Updater, "get_branch", lambda self, path: ONIQ_CHANNEL)
  u = updated.Updater()
  u.branches = {ONIQ_CHANNEL: RUNNING}
  assert not u.download_needed  # what runs
  u.branches = {ONIQ_CHANNEL: NEW}
  assert u.download_needed


@pytest.fixture
def staging(monkeypatch, tmp_path):
  root = tmp_path / "staging"
  for name in ("merged", "finalized"):
    (root / name).mkdir(parents=True)
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(root / "merged"))
  monkeypatch.setattr(updated, "FINALIZED", str(root / "finalized"))
  monkeypatch.setattr(updated, "AGNOS", False)
  monkeypatch.setattr(updated.os, "sync", lambda: None)
  return root


def test_a_download_marks_itself_until_the_record_is_written(monkeypatch, params, staging):
  seen = {}
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: "")
  monkeypatch.setattr(updated.Updater, "get_commit_hash", lambda self, path=None: NEW)

  def finalize():
    seen["marker_during_finalize"] = updated.fetch_marker().exists()
    seen["auto_flag_during_finalize"] = params.get_bool("OniqAutoFetch")
    (staging / "finalized" / ".overlay_consistent").touch()
  monkeypatch.setattr(updated, "finalize_update", finalize)
  params.put_bool("OniqAutoFetch", True, block=True)
  updated.Updater().fetch_update()
  assert seen == {"marker_during_finalize": True, "auto_flag_during_finalize": False}
  assert not updated.fetch_marker().exists()
  from openpilot.oniq.update.staged_record import read_record
  assert read_record(str(staging / "finalized"))["branch"] == ONIQ_CHANNEL


def test_an_interrupted_download_leaves_its_marker_and_the_next_start_rebuilds(monkeypatch, params, staging):
  def fail(cmd, cwd=None):
    if cmd[:2] == ["git", "fetch"]:
      raise KeyboardInterrupt  # the manager's SIGINT
    return ""
  monkeypatch.setattr(updated, "run", fail)
  with pytest.raises(KeyboardInterrupt):
    updated.Updater().fetch_update()
  assert updated.fetch_marker().exists()
  rebuilt = []
  monkeypatch.setattr(updated.os.path, "ismount", lambda p: True)
  monkeypatch.setattr(updated, "OVERLAY_INIT", staging / "init")
  (staging / "init").touch()
  monkeypatch.setattr(updated, "dismount_overlay", lambda: rebuilt.append("dismount") or (_ for _ in ()).throw(Stop()))
  with pytest.raises(Stop):
    updated.init_overlay()
  assert rebuilt == ["dismount"]


def test_invalidating_removes_the_record_and_the_approval(staging):
  from openpilot.oniq.update.staged_record import APPROVAL, RECORD, approve, write_record
  finalized = str(staging / "finalized")
  write_record(finalized, ONIQ_CHANNEL, NEW, None, [])
  approve(finalized, ONIQ_CHANNEL, NEW)
  updated.set_consistent_flag(False)
  assert not (staging / "finalized" / RECORD).exists() and not (staging / "finalized" / APPROVAL).exists()


def test_agnos_flash_needs_a_parked_or_off_car(monkeypatch, staging):
  monkeypatch.setattr(updated.HARDWARE, "get_os_version", lambda: "20.8")
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: "20.9")
  flashed = []
  import openpilot.common.hardware.comma.agnos as agnos
  monkeypatch.setattr(agnos, "flash_agnos_update", lambda *a: flashed.append(a))
  monkeypatch.setattr(agnos, "get_target_slot_number", lambda: 1)
  monkeypatch.setattr(oniq_updater, "agnos_flash_allowed", lambda: False)
  with pytest.raises(RuntimeError):
    updated.handle_agnos_update()
  assert flashed == []
  monkeypatch.setattr(oniq_updater, "agnos_flash_allowed", lambda: True)
  updated.handle_agnos_update()
  assert len(flashed) == 1


def overlay_init(monkeypatch, tmp_path):
  path = tmp_path / ".overlay_init"
  path.touch()
  monkeypatch.setattr(updated, "OVERLAY_INIT", path)
  return path


@pytest.mark.parametrize("error", [updated.subprocess.CalledProcessError(128, ["git", "ls-remote", "--heads"]),
                                   OSError("network is unreachable")])
def test_a_failed_check_keeps_the_overlay_and_the_staged_build(loop, params, monkeypatch, tmp_path, error):
  """Offline, the user's 지금 확인 fails: the complete staged build must stay installable. Stock dropped .overlay_init on
  any failure, which hid 재부팅해서 적용 at once and made the next pass rebuild the overlay and wipe finalized."""
  marker = overlay_init(monkeypatch, tmp_path)

  def offline(self):
    raise error
  monkeypatch.setattr(updated.Updater, "check_for_update", offline)
  params.put("OniqUpdateRequest", {"id": 1, "kind": "check", "pick": ONIQ_CHANNEL}, block=True)
  loop()
  assert marker.exists()
  assert params.get("OniqUpdaterPass")["ok"] is False


def test_a_failed_download_still_rebuilds_the_overlay(loop, params, monkeypatch, tmp_path):
  marker = overlay_init(monkeypatch, tmp_path)

  def broken(self, expected=None):
    raise updated.subprocess.CalledProcessError(1, ["git", "fetch"])
  monkeypatch.setattr(updated.Updater, "fetch_update", broken)
  params.put("OniqUpdateRequest", {"id": 1, "kind": "fetch", "pick": ONIQ_CHANNEL, "commit": NEW}, block=True)
  loop()
  assert not marker.exists()  # the overlay may hold a half-done checkout: stock's rebuild stays


def test_download_fetches_only_the_commit_the_user_saw(loop, params):
  params.put("OniqUpdateRequest", {"id": 3, "kind": "fetch", "pick": ONIQ_CHANNEL, "commit": "c" * 40}, block=True)
  state = loop()  # the channel moved from C (on screen) to NEW meanwhile
  assert state["fetches"] == []
  assert params.get("OniqUpdaterPass")["remote"] == NEW  # the card shows the new offer; 받기 asks again


def test_download_fetches_the_commit_the_user_saw(loop, params):
  params.put("OniqUpdateRequest", {"id": 3, "kind": "fetch", "pick": ONIQ_CHANNEL, "commit": NEW}, block=True)
  assert loop()["fetches"] == [ONIQ_CHANNEL]
  assert loop.state["expected"] == [NEW]


def test_fetch_refuses_a_branch_that_moved_after_the_check(params, monkeypatch, tmp_path):
  """Between the check and git fetch the channel can move again: FETCH_HEAD must be the commit the user saw."""
  merged = tmp_path / "staging" / "merged"
  merged.mkdir(parents=True)
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(merged))
  monkeypatch.setattr(updated, "FINALIZED", str(tmp_path / "staging" / "finalized"))
  ran = []

  def run(cmd, cwd=None):
    ran.append(cmd)
    return "d" * 40 if cmd[:2] == ["git", "rev-parse"] else ""
  monkeypatch.setattr(updated, "run", run)
  with pytest.raises(RuntimeError, match="moved"):
    updated.Updater().fetch_update(expected=NEW)
  assert not any("checkout" in cmd for cmd in ran)
