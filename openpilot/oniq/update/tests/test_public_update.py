"""A public install updates itself, all the way: cloned as comma's installer clones it, checked, downloaded and staged by
updated's real main loop with real Git against a local bare repository, then installed by the real launcher.

Not real here: the overlay mount (a copy: macOS has none), HTTP (RELEASE.json comes from the bare repository), AGNOS,
the reboot, and the build after it (the trees are marked prebuilt; their manager only records which version started).
"""
import json
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import release_info, updater as oniq_updater
from openpilot.oniq.update.policy import FETCH, ONIQ_CHANNEL
from openpilot.oniq.update.release_info import RELEASE_PATH
from openpilot.oniq.update.staged_record import approve
from openpilot.oniq.update.tests.fakes import git
from openpilot.oniq.update.tests.test_launcher import launch, stubs, tree
from openpilot.oniq.update.ui import model
from openpilot.system.updated import updated


class Stop(Exception):
  pass


class World:
  """origin (bare) with a submodule beside it, and one device: its installed tree and its staging folder."""

  def __init__(self, tmp: Path):
    self.tmp, self.work, self.part = tmp, tmp / "work", tmp / "work-part"
    self.origin, self.install, self.staging = tmp / "origin.git", tmp / "openpilot", tmp / "staging"
    self.staging.mkdir()
    self.bin = stubs(tmp / "bin")
    for work, bare in ((self.work, self.origin), (self.part, tmp / "part.git")):
      subprocess.run(["git", "init", "-q", "--bare", "-b", ONIQ_CHANNEL, str(bare)], check=True)
      subprocess.run(["git", "init", "-q", "-b", ONIQ_CHANNEL, str(work)], check=True)
      git(work, "remote", "add", "origin", bare.as_uri())

  def _commit(self, repo: Path, message: str, branch: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    return git(repo, "rev-parse", "HEAD")

  def publish(self, version: str, branch: str = ONIQ_CHANNEL, release_path: str = RELEASE_PATH) -> str:
    """A release: every version also moves the submodule, as an opendbc change does."""
    (self.part / "version").write_text(version)
    self._commit(self.part, version, ONIQ_CHANNEL)
    if not (self.work / ".gitmodules").exists():
      git(self.work, "submodule", "add", "-q", "../part.git", "part")
    git(self.work / "part", "pull", "-q", "origin", ONIQ_CHANNEL)
    tree(self.work, version, self.staging)
    (self.work / "openpilot/common").mkdir(exist_ok=True)
    (self.work / "openpilot/common/version.h").write_text('#define COMMA_VERSION "1.0"\n')
    (self.work / RELEASE_PATH).unlink(missing_ok=True)
    path = self.work / release_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "channel": "release", "notes_ko": [f"{version} 새 기능"]}, ensure_ascii=False))
    return self._commit(self.work, version, branch)

  def clone(self) -> None:  # selfdrive/ui/installer/installer.cc: freshClone, cloneFinished
    subprocess.run(["git", "clone", "-q", self.origin.as_uri(), "-b", ONIQ_CHANNEL, "--depth=1", "--recurse-submodules",
                    str(self.install)], check=True)


@pytest.fixture
def world(tmp_path, monkeypatch):
  for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
    monkeypatch.delenv(name, raising=False)
  config = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow",
            "GIT_CONFIG_VALUE_0": "always", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com", "OPENPILOT_PREFIX": f"oniq-public-{uuid.uuid4().hex[:8]}"}
  for name, value in config.items():
    monkeypatch.setenv(name, value)
  w = World(tmp_path)
  yield w
  shutil.rmtree(Params().get_param_path(), ignore_errors=True)


class Device:
  def __init__(self, world: World, monkeypatch):
    self.world, self.monkeypatch, self.params = world, monkeypatch, Params()
    self.finalized, self.merged = world.staging / "finalized", world.staging / "merged"
    self.mounted = False
    for name, value in {"BASEDIR": world.install, "STAGING_ROOT": world.staging, "OVERLAY_UPPER": world.staging / "upper",
                        "OVERLAY_METADATA": world.staging / "metadata", "OVERLAY_MERGED": self.merged, "FINALIZED": self.finalized,
                        "LOCK_FILE": world.tmp / "lock"}.items():
      monkeypatch.setattr(updated, name, str(value))
    monkeypatch.setattr(updated, "OVERLAY_INIT", world.install / ".overlay_init")
    monkeypatch.setattr(updated, "AGNOS", False)
    monkeypatch.setattr(updated, "system_time_valid", lambda: True)
    monkeypatch.setattr(updated.os, "setpgrp", lambda: None)
    monkeypatch.setattr(updated.os.path, "ismount", lambda path: self.mounted)
    monkeypatch.setattr(oniq_updater, "auto_fetch_block", lambda: None)  # parked, on Wi-Fi
    monkeypatch.setattr(release_info, "REPO_ROOT", world.install)
    monkeypatch.setattr(release_info, "_http_release", lambda commit: release_info.release_at(commit, world.origin))
    real_run = updated.run

    def run(cmd, cwd=None):
      if cmd[0] != "sudo":
        return real_run(cmd, cwd)
      if cmd[1] == "mount":
        shutil.copytree(world.install, self.merged, symlinks=True, dirs_exist_ok=True)
        (Path(updated.OVERLAY_METADATA) / "work").mkdir()
        self.mounted = True
      elif cmd[1] == "umount":
        self.mounted = False
      else:
        assert cmd[1] in ("rm", "chmod") and Path(cmd[-1]).is_relative_to(world.staging), cmd
        real_run(cmd[1:])
      return ""
    monkeypatch.setattr(updated, "run", run)
    self.boot()

  def boot(self) -> None:
    """What the manager writes at its start."""
    self.commit = git(self.world.install, "rev-parse", "HEAD")
    self.version = json.loads((self.world.install / RELEASE_PATH).read_text())["version"]
    self.params.put("GitCommit", self.commit, block=True)
    self.params.put("GitBranch", git(self.world.install, "rev-parse", "--abbrev-ref", "HEAD"), block=True)

  def updated_pass(self) -> None:
    sleeps = []

    def sleep(waiter, t, wake=None):
      sleeps.append(t)
      if len(sleeps) > 1:  # the first is the wait after the start
        raise Stop
    self.monkeypatch.setattr(updated.WaitTimeHelper, "sleep", sleep)
    with pytest.raises(Stop):
      updated.main()
    assert self.params.get("LastUpdateException") is None

  def screen(self) -> model.UpdateView:
    staged = model.StagedCheck(str(self.finalized), install_dir=str(self.world.install))(ONIQ_CHANNEL)
    return model.update_view(model.read_snapshot(self.params, staged), self.version, tr=lambda s: s)

  def tap_download(self) -> None:
    view = self.screen()
    assert view.can_fetch
    model.write_request(self.params, FETCH, view.pick or ONIQ_CHANNEL, view.fetch_commit)
    self.updated_pass()

  def tap_reboot(self) -> list[str]:
    """The user's 재부팅해서 적용, then the launcher at the next start. Returns which versions started."""
    assert self.screen().can_reboot
    approve(str(self.finalized), ONIQ_CHANNEL, git(self.finalized, "rev-parse", "HEAD"))
    started, _ = launch({"install": self.world.install, "staging": self.world.staging, "bin": self.world.bin})
    self.boot()
    return started


@pytest.mark.parametrize("auto", [False, True], ids=["tap", "automatic"])
def test_a_public_install_gets_the_next_release(world, monkeypatch, auto):
  world.publish("1.0.28")
  world.clone()
  device = Device(world, monkeypatch)
  device.updated_pass()
  assert (device.screen().status, device.screen().has_update) == ("Up to date", False)

  new = world.publish("1.0.29")
  if auto:
    device.params.put_bool("OniqUpdateAuto", True, block=True)
    device.updated_pass()
  else:
    device.updated_pass()
    view = device.screen()
    assert view.status == "New version available - 1.0.29" and view.versions == "1.0.28 -> 1.0.29" and view.has_update
    assert not device.finalized.exists()  # by default nothing is downloaded before the tap
    device.tap_download()
  view = device.screen()
  assert view.can_reboot and not view.can_fetch and view.reboot_version == "1.0.29"
  assert device.commit != new and (world.install / "part/version").read_text() == "1.0.28"  # what runs is untouched

  assert device.tap_reboot() == ["1.0.29"]
  assert (device.commit, device.version, device.params.get("GitBranch")) == (new, "1.0.29", ONIQ_CHANNEL)
  assert (world.install / "part/version").read_text() == "1.0.29"  # the submodule moved with it
  assert git(world.install, "status", "--porcelain", "--untracked-files=no") == ""
  assert json.loads((world.staging / "old_openpilot" / RELEASE_PATH).read_text())["version"] == "1.0.28"

  device.updated_pass()  # the new version finds itself up to date, and the one after it
  assert device.screen().status == "Up to date"
  assert not (world.staging / "old_openpilot").exists()
  world.publish("1.0.30")
  device.params.put_bool("OniqUpdateAuto", False, block=True)
  device.updated_pass()
  device.tap_download()
  assert device.tap_reboot() == ["1.0.30"]


@pytest.mark.parametrize("shallow", [True, False], ids=["comma's installer", "full clone"])
def test_a_submodule_commit_that_was_never_published_in_between_does_not_stop_the_download(world, monkeypatch, shallow):
  """1.0.27's history pins an opendbc commit that is not on GitHub, between two that are. Only a full clone gets that history."""
  world.publish("1.0.28")
  world.clone()
  if not shallow:
    git(world.install, "fetch", "-q", "--unshallow")
  device = Device(world, monkeypatch)
  (world.part / "version").write_text("private")
  git(world.part, "commit", "-q", "-a", "-m", "private")
  git(world.work / "part", "fetch", "-q", world.part.as_uri(), "HEAD")
  git(world.work / "part", "checkout", "-q", "FETCH_HEAD")
  git(world.work, "commit", "-q", "-a", "-m", "pins it")
  git(world.part, "reset", "-q", "--hard", "HEAD~1")
  git(world.work / "part", "checkout", "-q", ONIQ_CHANNEL)
  world.publish("1.0.29")
  device.updated_pass()
  device.tap_download()
  assert device.tap_reboot() == ["1.0.29"]


@pytest.mark.parametrize("shallow", [True, False], ids=["comma's installer", "full clone"])
def test_only_the_new_version_is_downloaded_not_the_history_behind_it(world, monkeypatch, shallow):
  """Our releases merge branches that started before the installed version. Asked plainly, git then sends a shallow install
  everything since the first commit. A full clone keeps its history."""
  first = world.publish("1.0.27")
  world.publish("1.0.28")
  world.clone()
  if not shallow:
    git(world.install, "fetch", "-q", "--unshallow")
  git(world.work, "checkout", "-q", "-b", "feature", first)
  git(world.work, "commit", "-q", "--allow-empty", "-m", "started before 1.0.28")
  git(world.work, "checkout", "-q", ONIQ_CHANNEL)
  git(world.work, "merge", "-q", "--no-ff", "-m", "merge", "feature")
  new = world.publish("1.0.29")
  device = Device(world, monkeypatch)
  device.updated_pass()
  device.tap_download()
  assert device.tap_reboot() == ["1.0.29"]
  assert git(world.install, "status", "--porcelain", "--untracked-files=no") == ""
  assert git(world.install, "rev-list", "HEAD").split() == ([new] if shallow else git(world.work, "rev-list", "HEAD").split())
  assert (first in git(world.install, "cat-file", "--batch-all-objects", "--batch-check")) is not shallow


def test_without_the_reboot_tap_the_old_version_starts(world, monkeypatch):
  world.publish("1.0.28")
  world.clone()
  device = Device(world, monkeypatch)
  world.publish("1.0.29")
  device.updated_pass()
  device.tap_download()
  started, _ = launch({"install": world.install, "staging": world.staging, "bin": world.bin})
  assert started == ["1.0.28"]
  assert device.screen().can_reboot  # still ready


@pytest.mark.parametrize("auto", [False, True], ids=["manual", "automatic"])
def test_the_12_16_line_on_the_release_branch_is_never_looked_at(world, monkeypatch, auto):
  world.publish("1.0.28")
  world.clone()
  world.publish("2026.12.16", branch="release", release_path="openpilot/selfdrive/hioniq/RELEASE.json")
  device = Device(world, monkeypatch)
  device.params.put_bool("OniqUpdateAuto", auto, block=True)
  device.updated_pass()
  view = device.screen()
  assert (view.status, view.can_fetch, view.can_reboot, view.has_update) == ("Up to date", False, False, False)
  assert not device.finalized.exists()


@pytest.mark.parametrize("path", ["openpilot/selfdrive/hioniq/RELEASE.json", RELEASE_PATH], ids=["its-own-file", "our-file"])
@pytest.mark.parametrize("auto", [False, True], ids=["manual", "automatic"])
def test_the_12_16_line_on_the_channel_branch_is_not_offered(world, monkeypatch, auto, path):
  world.publish("1.0.28")
  world.clone()
  world.publish("2026.12.16", release_path=path)
  device = Device(world, monkeypatch)
  device.params.put_bool("OniqUpdateAuto", auto, block=True)
  device.updated_pass()
  view = device.screen()
  assert (view.status, view.can_fetch, view.can_reboot, view.has_update) == ("No update to download", False, False, False)
  assert not device.finalized.exists()
