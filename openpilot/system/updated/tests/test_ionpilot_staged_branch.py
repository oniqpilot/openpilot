"""updated's side: one pick per pass (adopted at the pass start, then the shared resolver), UpdateAvailable from the
same installable predicate the launcher uses, the slot left alone, and one pass record. git is faked; the staging
directory is a temporary one."""
import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ionview.staged_record import MARKER, write_record
from openpilot.system.updated import updated

STAGED = "b" * 40


@pytest.fixture
def staged(monkeypatch, tmp_path):
  finalized = tmp_path / "finalized"
  finalized.mkdir()
  (finalized / MARKER).touch()
  write_record(str(finalized), "ionpilot", STAGED, "2026.12.1", [])
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  monkeypatch.setattr(updated.os, "sync", lambda: None)  # a whole-disk sync can take minutes on a dev machine
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(tmp_path / "merged"))
  checked_out = {"branch": "ionpilot"}

  def run(cmd, cwd=None):
    if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
      return checked_out["branch"] + "\n"  # the running tree (BASEDIR) and the staged one
    if cmd == ["git", "rev-parse", "HEAD"]:
      return (STAGED if cwd == str(finalized) else "a" * 40) + "\n"
    if cmd[:3] == ["git", "show", "-s"]:
      return "1700000000\n"
    raise AssertionError(cmd)
  monkeypatch.setattr(updated, "run", run)
  return finalized, checked_out


def pass_with_pick(pick: str) -> bool:
  Params().put("IonpilotTargetBranch", pick)
  updater = updated.Updater()
  updater.begin_pass()
  updater.branches = {"ionpilot": STAGED, "ionpilot-beta": "c" * 40}
  updater.set_params(False, 0, None)
  return Params().get_bool("UpdateAvailable")


def test_another_pick_hides_the_staged_build_but_keeps_it(staged):
  finalized, _ = staged
  assert pass_with_pick("ionpilot-beta") is False
  assert (finalized / MARKER).exists() and (finalized / ".ionpilot_staged.json").exists()


def test_switching_back_makes_the_staged_build_ready_again(staged):
  assert pass_with_pick("ionpilot") is True
  assert pass_with_pick("ionpilot-beta") is False
  assert pass_with_pick("ionpilot") is True


def test_a_stale_record_is_not_ready(staged):
  finalized, _ = staged
  write_record(str(finalized), "ionpilot", "0" * 40, None, [])  # left from the previous install
  assert pass_with_pick("ionpilot") is False


def test_marker_without_record_is_not_update_available(staged):
  """A marker without a whole record (a cut between them, or a refused oversize record): the launcher refuses it, so
  the stock flag must not say ready either."""
  finalized, _ = staged
  (finalized / ".ionpilot_staged.json").unlink()
  assert pass_with_pick("ionpilot") is False


# --- one slot, one copy: updated adopts at the pass start and never writes the slot


def test_signal_before_manager_adoption_runs_the_new_pick(staged):
  """The picker's SIGUSR1 usually wakes updated before the manager loop has adopted: the pass adopts it itself."""
  params = Params()
  params.put("IonpilotTargetBranch", "ionpilot")
  params.put("UpdaterTargetBranch", "ionpilot-beta")
  updater = updated.Updater()
  assert updater.begin_pass() == "ionpilot-beta"
  assert updater.target_branch == "ionpilot-beta" and params.get("IonpilotTargetBranch") == "ionpilot-beta"


def test_the_pass_pick_is_fixed_for_the_pass(staged):
  params = Params()
  params.put("IonpilotTargetBranch", "ionpilot")
  updater = updated.Updater()
  updater.begin_pass()
  params.put("IonpilotTargetBranch", "ionpilot-beta")  # adopted by the manager mid-pass
  assert updater.target_branch == "ionpilot"
  assert updater.resolve_now() == "ionpilot-beta", "the fetch guard sees it"


@pytest.mark.parametrize("slot", [None, "master"])
def test_updated_never_writes_the_slot(staged, slot):
  params = Params()
  if slot is not None:
    params.put("UpdaterTargetBranch", slot)
  updater = updated.Updater()
  updater.begin_pass()
  updater.branches = {"ionpilot": STAGED}
  if slot is not None:
    params.put("UpdaterTargetBranch", "ionpilot-beta")  # a write during the pass
  updater.set_params(False, 0, None)
  updater.publish_pass(True, 0)
  assert params.get("UpdaterTargetBranch") == ("ionpilot-beta" if slot is not None else None)


def test_each_pass_publishes_done_pick_ok_remote(staged):
  params = Params()
  params.put("IonpilotTargetBranch", "ionpilot")
  updater = updated.Updater()
  updater.begin_pass()
  updater.branches = {"ionpilot": "c" * 40}
  updater.publish_pass(True, 3)
  assert params.get("IonpilotUpdaterPass") == {"done": 3, "pick": "ionpilot", "ok": True, "remote": "c" * 40}
  params.put("IonpilotTargetBranch", "ionpilot-beta")
  updater.begin_pass()
  updater.publish_pass(True, 3)
  assert params.get("IonpilotUpdaterPass") == {"done": 3, "pick": "ionpilot-beta", "ok": True, "remote": None}, \
    "checked, and the remote lacks beta"
  updater.publish_pass(False, 4)
  assert params.get("IonpilotUpdaterPass") == {"done": 4, "pick": "ionpilot-beta", "ok": False, "remote": None}, \
    "a failed check knows nothing about the remote"


def test_begin_pass_resolves_the_pick_and_its_baseline_from_one_read(staged, monkeypatch):
  """Gate r4 item 2 on the real Updater: the manager adopts beta while begin_pass runs git. The pass's pick and the
  baseline for "did the pick move" both stay LTS, so the end of the pass sees the move."""
  from openpilot.selfdrive.ionview.update_policy import adopt_target
  params = Params()
  params.put("IonpilotTargetBranch", "ionpilot")
  real_run = updated.run

  def run(cmd, cwd=None):
    if "--abbrev-ref" in cmd and params.get("UpdaterTargetBranch") != "ionpilot-beta":
      params.put("UpdaterTargetBranch", "ionpilot-beta")
      adopt_target(params)  # the manager loop, mid begin_pass
    return real_run(cmd, cwd)
  monkeypatch.setattr(updated, "run", run)
  updater = updated.Updater()
  assert updater.begin_pass() == "ionpilot"
  assert updater.pass_adopted == "ionpilot"
  assert params.get("IonpilotTargetBranch") == "ionpilot-beta"
