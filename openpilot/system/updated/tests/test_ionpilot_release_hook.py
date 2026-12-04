"""check_for_update hands the target branch's remote commit and the running commit to release_info; git is faked."""
import io
import json
import subprocess

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ionview import release_info
from openpilot.system.updated import updated

RUNNING = "a" * 40
REMOTE = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def git(monkeypatch):
  state = {"remote": REMOTE}

  def run(cmd, cwd=None):
    if cmd[:2] == ["git", "ls-remote"]:
      return f"{state['remote']}\trefs/heads/ionpilot\n{'b' * 40}\trefs/heads/ionpilot-beta\n" if "--heads" in cmd else ""
    if cmd[:2] == ["git", "config"]:
      return ""
    if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
      return "ionpilot\n"
    if cmd == ["git", "rev-parse", "HEAD"]:
      # the staging overlay already holds the fetched commit; the running tree (BASEDIR) does not
      return (REMOTE if cwd == updated.OVERLAY_MERGED else RUNNING) + "\n"
    raise AssertionError(cmd)

  monkeypatch.setattr(updated, "run", run)
  calls = []
  monkeypatch.setattr(release_info, "fetch_release",
                      lambda commit, repo_dir=None: calls.append(commit) or release_info.Release("2026.12.1", "lts", "0.11.1", ("고친 점",)))
  release_info.forget()
  yield state, calls
  release_info.forget()


def check(channel: str | None = None) -> updated.Updater:
  if channel is not None:
    Params().put("IonpilotTargetBranch", channel)
  updater = updated.Updater()
  updater.begin_pass()
  updater.check_for_update()
  return updater


def test_a_fetched_but_not_applied_update_keeps_its_info(git):
  """The overlay is already on the remote commit (mode A downloaded it); the running tree is not, so it is still pending."""
  _, calls = git
  check()
  assert calls == [REMOTE]
  assert Params().get("IonpilotNewRelease") == {"branch": "ionpilot", "commit": REMOTE, "version": "2026.12.1", "notes": ["고친 점"]}


def test_up_to_date_clears_the_info(git):
  state, calls = git
  Params().put("IonpilotNewRelease", {"branch": "ionpilot", "commit": "9" * 40, "version": "2026.12.0", "notes": []})
  state["remote"] = RUNNING
  check()
  assert calls == []
  assert Params().get("IonpilotNewRelease") is None


def test_the_record_is_tagged_with_the_passs_pick_even_if_the_pick_changes_during_the_fetch(git, monkeypatch):
  """r2 scenario 5 on updated's side: the record carries the branch the pass checked, so the screen can tell."""
  _, calls = git

  def fetch_while_picking(commit, repo_dir=None):
    calls.append(commit)
    Params().put("IonpilotTargetBranch", "ionpilot-beta")  # adopted, while LTS's RELEASE.json downloads
    return release_info.Release("2026.12.1", "lts", "0.11.1", ("LTS 변경",))
  monkeypatch.setattr(release_info, "fetch_release", fetch_while_picking)
  check("ionpilot")
  assert Params().get("IonpilotNewRelease")["branch"] == "ionpilot"


def test_a_channel_missing_on_the_remote_is_not_a_download(git, monkeypatch, tmp_path):
  state, calls = git
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(tmp_path))  # exists, as on the device
  Params().put("UpdaterTargetBranch", "ionpilot-staging")  # a stock-selector pick the remote lacks (adopted at the pass start)
  updater = check()
  assert "ionpilot-staging" not in updater.branches, "no ref with a None commit"
  assert updater.target_on_remote is False
  assert updater.update_available is False
  assert "ionpilot-staging" not in updater.branches
  assert calls == [] and Params().get("IonpilotNewRelease") is None


@pytest.mark.parametrize("overlay_has_target", [False, True], ids=["unfetched", "overlay-only"])
def test_check_now_publishes_release_notes_before_target_is_finalized(tmp_path, monkeypatch, overlay_has_target):
  remote, running, overlay = (tmp_path / name for name in ("remote", "running", "overlay"))
  subprocess.run(["git", "init", "-q", "-b", "release", str(remote)], check=True)
  def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
  path = remote / release_info.RELEASE_PATH
  path.parent.mkdir(parents=True)
  path.write_text('{}')
  git(remote, "add", ".")
  git(remote, "-c", "user.name=Release test", "-c", "user.email=release@example.invalid", "commit", "-qm", "base")
  for checkout in (running, overlay):
    subprocess.run(["git", "clone", "-q", "--no-local", str(remote), str(checkout)], check=True)
  body = {"version": "next", "channel": "release", "carrot": "0.11.1", "notes_ko": ["변경"], "notes_en": ["Change"]}
  path.write_text(json.dumps(body))
  git(remote, "-c", "user.name=Release test", "-c", "user.email=release@example.invalid", "commit", "-qam", "target")
  target = git(remote, "rev-parse", "HEAD")
  if overlay_has_target:
    git(overlay, "fetch", "-q", "origin", "release")
  for checkout, has_target in ((running, False), (overlay, overlay_has_target)):
    exists = subprocess.run(["git", "cat-file", "-e", target], cwd=checkout, stderr=subprocess.DEVNULL).returncode == 0
    assert exists is has_target
  monkeypatch.setattr(updated, "BASEDIR", str(running))
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(overlay))
  monkeypatch.setattr(release_info, "REPO_ROOT", running)
  requests = []
  def metadata(url, *, timeout):
    requests.append((url, timeout))
    if overlay_has_target:
      raise OSError("HTTP unavailable")
    return io.BytesIO(json.dumps(body).encode())
  monkeypatch.setattr(release_info, "_urlopen", metadata)
  release_info.forget()
  try:
    updater = updated.Updater()
    updater._pass_target = "release"
    updater.check_for_update()
    assert updater.branches["release"] == target
    assert Params().get("IonpilotNewRelease") == {
      "branch": "release", "commit": target, "version": "next", "notes": ["변경"], "notes_en": ["Change"],
    }
    assert requests == ([] if overlay_has_target else [(release_info.RELEASE_URL.format(commit=target), release_info.TIMEOUT_S)])
    assert subprocess.run(["git", "cat-file", "-e", target], cwd=running, stderr=subprocess.DEVNULL).returncode != 0
  finally:
    release_info.forget()
