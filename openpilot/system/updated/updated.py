#!/usr/bin/env python3
import sys
import os
import re
import datetime
import subprocess
import shutil
import signal
import fcntl
import time
import threading
from collections.abc import Callable
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.time_helpers import system_time_valid
from openpilot.common.markdown import parse_markdown
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.common.hardware import AGNOS, HARDWARE
# oniq: the device update stack (openpilot/oniq/update): one channel, the update screen's requests, a staged-build record
from openpilot.oniq.update import updater as oniq_updater
from openpilot.oniq.update.policy import (CHECK, FETCH, auto_fetch_skip_reason, fetchable, new_request, pass_kind, resolve_pick,
                                          seed_done)
from openpilot.oniq.update.release_info import local_release, refresh_new_release, release_at
from openpilot.oniq.update.staged_record import clear_record, installable, installable_record, write_record
from openpilot.oniq.update.versions import is_oniq_version

LOCK_FILE = os.getenv("UPDATER_LOCK_FILE", "/tmp/safe_staging_overlay.lock")
STAGING_ROOT = os.getenv("UPDATER_STAGING_ROOT", "/data/safe_staging")

OVERLAY_UPPER = os.path.join(STAGING_ROOT, "upper")
OVERLAY_METADATA = os.path.join(STAGING_ROOT, "metadata")
OVERLAY_MERGED = os.path.join(STAGING_ROOT, "merged")
FINALIZED = os.path.join(STAGING_ROOT, "finalized")

OVERLAY_INIT = Path(os.path.join(BASEDIR, ".overlay_init"))

# do not allow to engage after this many hours onroad and this many routes
HOURS_NO_CONNECTIVITY_MAX = 27
ROUTES_NO_CONNECTIVITY_MAX = 84
# send an offroad prompt after this many hours onroad and this many routes
HOURS_NO_CONNECTIVITY_PROMPT = 23
ROUTES_NO_CONNECTIVITY_PROMPT = 80


class UserRequest:
  NONE = 0
  CHECK = 1
  FETCH = 2

class WaitTimeHelper:
  def __init__(self):
    self.ready_event = threading.Event()
    self.user_request = UserRequest.NONE
    signal.signal(signal.SIGHUP, self.update_now)
    signal.signal(signal.SIGUSR1, self.check_now)

  def update_now(self, signum: int, frame) -> None:
    cloudlog.info("caught SIGHUP, attempting to downloading update")
    self.user_request = UserRequest.FETCH
    self.ready_event.set()

  def check_now(self, signum: int, frame) -> None:
    cloudlog.info("caught SIGUSR1, checking for updates")
    self.user_request = UserRequest.CHECK
    self.ready_event.set()

  def sleep(self, t: float, wake: Callable[[], bool] | None = None) -> None:
    """oniq: also ends early once wake() holds (the update screen's request waits), checked every SLEEP_SLICE_S."""
    end = time.monotonic() + t
    while (remaining := end - time.monotonic()) > 0:
      if wake is not None and wake():
        return
      if self.ready_event.wait(timeout=min(remaining, oniq_updater.SLEEP_SLICE_S) if wake is not None else remaining):
        return

def write_time_to_param(params, param) -> None:
  t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
  params.put(param, t, block=True)

def run(cmd: list[str], cwd: str | None = None) -> str:
  return subprocess.check_output(cmd, cwd=cwd, stderr=subprocess.STDOUT, encoding='utf8')


def set_consistent_flag(consistent: bool) -> None:
  os.sync()
  consistent_file = Path(os.path.join(FINALIZED, ".overlay_consistent"))
  if consistent:
    consistent_file.touch()
  elif not consistent:
    clear_record(FINALIZED)  # oniq: the staged record (and any approval) first; the launcher needs both
    consistent_file.unlink(missing_ok=True)
  os.sync()

def parse_release_notes(basedir: str) -> bytes:
  try:
    with open(os.path.join(basedir, "RELEASES.md"), "rb") as f:
      r = f.read().split(b'\n\n', 1)[0]  # Slice latest release notes
    try:
      return bytes(parse_markdown(r.decode("utf-8")), encoding="utf-8")
    except Exception:
      return r + b"\n"
  except FileNotFoundError:
    pass
  except Exception:
    cloudlog.exception("failed to parse release notes")
  return b""

def setup_git_options(cwd: str) -> None:
  # We sync FS object atimes (which NEOS doesn't use) and mtimes, but ctimes
  # are outside user control. Make sure Git is set up to ignore system ctimes,
  # because they change when we make hard links during finalize. Otherwise,
  # there is a lot of unnecessary churn. This appears to be a common need on
  # OSX as well: https://www.git-tower.com/blog/make-git-rebase-safe-on-osx/

  # We are using copytree to copy the directory, which also changes
  # inode numbers. Ignore those changes too.

  # Set protocol to the new version (default after git 2.26) to reduce data
  # usage on git fetch --dry-run from about 400KB to 18KB.
  git_cfg = [
    ("core.trustctime", "false"),
    ("core.checkStat", "minimal"),
    ("protocol.version", "2"),
    ("gc.auto", "0"),
    ("gc.autoDetach", "false"),
  ]
  for option, value in git_cfg:
    run(["git", "config", option, value], cwd)


def dismount_overlay() -> None:
  if os.path.ismount(OVERLAY_MERGED):
    cloudlog.info("unmounting existing overlay")
    run(["sudo", "umount", "-l", OVERLAY_MERGED])


def fetch_marker() -> Path:
  """oniq: present while git, AGNOS staging or finalize can leave partial work; the next start rebuilds the overlay."""
  return Path(OVERLAY_MERGED).with_name(".fetch_in_progress")


def init_overlay() -> None:

  # Re-create the overlay if BASEDIR/.git has changed since we created the overlay
  if not fetch_marker().exists() and OVERLAY_INIT.is_file() and os.path.ismount(OVERLAY_MERGED):
    git_dir_path = os.path.join(BASEDIR, ".git")
    new_files = run(["find", git_dir_path, "-newer", str(OVERLAY_INIT)])
    if not len(new_files.splitlines()):
      # A valid overlay already exists
      return
    else:
      cloudlog.info(".git directory changed, recreating overlay")

  cloudlog.info("preparing new safe staging area")

  params = Params()
  params.put_bool("UpdateAvailable", False, block=True)
  set_consistent_flag(False)
  dismount_overlay()
  run(["sudo", "rm", "-rf", STAGING_ROOT])
  if os.path.isdir(STAGING_ROOT):
    shutil.rmtree(STAGING_ROOT)

  for dirname in [STAGING_ROOT, OVERLAY_UPPER, OVERLAY_METADATA, OVERLAY_MERGED]:
    os.mkdir(dirname, 0o755)

  if os.lstat(BASEDIR).st_dev != os.lstat(OVERLAY_MERGED).st_dev:
    raise RuntimeError("base and overlay merge directories are on different filesystems; not valid for overlay FS!")

  # Leave a timestamped canary in BASEDIR to check at startup. The device clock
  # should be correct by the time we get here. If the init file disappears, or
  # critical mtimes in BASEDIR are newer than .overlay_init, continue.sh can
  # assume that BASEDIR has used for local development or otherwise modified,
  # and skips the update activation attempt.
  consistent_file = Path(os.path.join(BASEDIR, ".overlay_consistent"))
  if consistent_file.is_file():
    consistent_file.unlink()
  OVERLAY_INIT.touch()

  os.sync()
  overlay_opts = f"lowerdir={BASEDIR},upperdir={OVERLAY_UPPER},workdir={OVERLAY_METADATA}"

  mount_cmd = ["mount", "-t", "overlay", "-o", overlay_opts, "none", OVERLAY_MERGED]
  run(["sudo"] + mount_cmd)
  run(["sudo", "chmod", "755", os.path.join(OVERLAY_METADATA, "work")])

  git_diff = run(["git", "diff", "--submodule=diff"], OVERLAY_MERGED)
  params.put("GitDiff", git_diff, block=True)
  cloudlog.info(f"git diff output:\n{git_diff}")


def finalize_update() -> None:
  """Take the current OverlayFS merged view and finalize a copy outside of
  OverlayFS, ready to be swapped-in at BASEDIR. Copy using shutil.copytree"""

  # Remove the update ready flag and any old updates
  cloudlog.info("creating finalized version of the overlay")
  set_consistent_flag(False)

  # Copy the merged overlay view and set the update ready flag
  if os.path.exists(FINALIZED):
    shutil.rmtree(FINALIZED)
  shutil.copytree(OVERLAY_MERGED, FINALIZED, symlinks=True)

  run(["git", "reset", "--hard"], FINALIZED)
  run(["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"], FINALIZED)

  cloudlog.info("Starting git cleanup in finalized update")
  t = time.monotonic()
  try:
    run(["git", "gc"], FINALIZED)
    lfs = os.path.join(FINALIZED, "tools/lfs.sh")
    run([lfs, "prune"] if os.path.isfile(lfs) else ["git", "lfs", "prune"], FINALIZED)
    cloudlog.event("Done git cleanup", duration=time.monotonic() - t)
  except subprocess.CalledProcessError:
    cloudlog.exception(f"Failed git cleanup, took {time.monotonic() - t:.3f} s")

  set_consistent_flag(True)
  cloudlog.info("done finalizing overlay")


def handle_agnos_update() -> None:
  from openpilot.common.hardware.comma.agnos import flash_agnos_update, get_target_slot_number

  cur_version = HARDWARE.get_os_version()
  updated_version = run(["bash", "-c", r"unset AGNOS_VERSION && source launch_env.sh && \
                          echo -n $AGNOS_VERSION"], OVERLAY_MERGED).strip()

  cloudlog.info(f"AGNOS version check: {cur_version} vs {updated_version}")
  if cur_version == updated_version:
    return

  # prevent an openpilot getting swapped in with a mismatched or partially downloaded agnos
  set_consistent_flag(False)

  cloudlog.info(f"Beginning background installation for AGNOS {updated_version}")

  manifest_path = os.path.join(OVERLAY_MERGED, "openpilot/system/hardware/comma/agnos.json")
  if not os.path.isfile(manifest_path):  # releases before the openpilot/ move
    manifest_path = os.path.join(OVERLAY_MERGED, "system/hardware/tici/agnos.json")
  target_slot_number = get_target_slot_number()
  if not oniq_updater.agnos_flash_allowed():  # oniq: flash only while parked or off
    raise RuntimeError("AGNOS를 설치하려면 주차하거나 시동을 꺼야 합니다.")
  flash_agnos_update(manifest_path, target_slot_number, cloudlog)


class Updater:
  def __init__(self):
    self.params = Params()
    self.branches: dict[str, str] = {}  # oniq: a plain dict, never a None ref for a missing branch
    self._has_internet: bool = False

  @property
  def has_internet(self) -> bool:
    return self._has_internet

  @property
  def target_branch(self) -> str:
    # oniq: always the one channel (policy.ONIQ_CHANNEL), never UpdaterTargetBranch or the checked-out branch
    return resolve_pick()

  @property
  def target_on_remote(self) -> bool:
    return self.target_branch in self.branches

  @property
  def update_ready(self) -> bool:
    consistent_file = Path(os.path.join(FINALIZED, ".overlay_consistent"))
    if consistent_file.is_file():
      hash_mismatch = self.get_commit_hash(BASEDIR) != self.branches.get(self.target_branch)
      branch_mismatch = self.get_branch(BASEDIR) != self.target_branch
      on_target_branch = self.get_branch(FINALIZED) == self.target_branch
      # oniq: and the launcher would install it (the same predicate it runs)
      installs = installable(FINALIZED, self.target_branch, head=lambda: self.get_commit_hash(FINALIZED))
      return ((hash_mismatch or branch_mismatch) and on_target_branch and installs)
    return False

  @property
  def update_available(self) -> bool:
    if os.path.isdir(OVERLAY_MERGED) and len(self.branches) > 0:
      remote = self.branches.get(self.target_branch)
      if remote is None:  # oniq: nothing to download while the remote lacks the channel
        return False
      hash_mismatch = self.get_commit_hash(OVERLAY_MERGED) != remote
      branch_mismatch = self.get_branch(OVERLAY_MERGED) != self.target_branch
      return hash_mismatch or branch_mismatch
    return False

  @property
  def download_needed(self) -> bool:
    """oniq: the channel's remote commit is neither what runs nor the staged build the launcher would install. Stock
    downloaded and re-finalized (a full copy of the tree, the staged build gone meanwhile) on every automatic pass."""
    remote = self.branches.get(self.target_branch)
    if remote is None:
      return False
    record = installable_record(FINALIZED, self.target_branch, head=lambda: self.get_commit_hash(FINALIZED))
    if record is not None:  # a staged build that is not the remote (newer, or the branch moved back) is replaced
      return record["commit"] != remote
    return remote != self.get_commit_hash(BASEDIR) or self.get_branch(BASEDIR) != self.target_branch

  def record_staged(self, branch: str) -> None:
    """oniq: what is staged and for which channel, written last (the launcher installs nothing without it). A tree that
    is not an ONIQPILOT release (no RELEASE.json, or not MAJOR.MINOR.PATCH) gets no record, so it never installs."""
    release = local_release(Path(FINALIZED))
    if release is None or not is_oniq_version(release.version):
      raise RuntimeError("refusing to stage a build without an ONIQPILOT release version")
    write_record(FINALIZED, branch, self.get_commit_hash(FINALIZED), release.version, release.notes_ko,
                 notes_en=release.notes_en)

  def screen_remote(self) -> None:
    """oniq: right after every check, before any download: publish the channel's pending release (release_info). A
    remote commit that is not an ONIQPILOT release (no RELEASE.json, a calendar version of the 12.16 line, or unreadable)
    counts as absent: no 받기, no automatic download, no dot, and the screen says 받을 업데이트 없음."""
    branch = self.target_branch
    remote = self.branches.get(branch)
    running = self.get_commit_hash(BASEDIR)
    release = refresh_new_release(self.params, running, remote, branch, repo_dir=OVERLAY_MERGED)
    if remote is not None and remote != running and (release is None or not is_oniq_version(release.version)):
      cloudlog.warning(f"{branch} ({remote[:7]}) is not an ONIQPILOT release, nothing to download")
      del self.branches[branch]

  def publish_pass(self, checked: bool, done: int) -> None:
    """oniq: one record per finished pass: the last request it took, its pick, and that pick's remote commit (None when
    the remote lacks the branch or its commit is not an ONIQPILOT release, or the check failed). Whether anything is staged is read from disk, not here."""
    self.params.put("OniqUpdaterPass", {"done": done, "pick": self.target_branch, "ok": checked,
                                        "remote": self.branches.get(self.target_branch) if checked else None}, block=True)

  def get_branch(self, path: str) -> str:
    return run(["git", "rev-parse", "--abbrev-ref", "HEAD"], path).rstrip()

  def get_commit_hash(self, path: str = OVERLAY_MERGED) -> str:
    return run(["git", "rev-parse", "HEAD"], path).rstrip()

  def set_params(self, update_success: bool, failed_count: int, exception: str | None) -> None:
    self.params.put("UpdateFailedCount", failed_count, block=True)
    self.params.put("UpdaterTargetBranch", self.target_branch, block=True)

    self.params.put_bool("UpdaterFetchAvailable", self.update_available, block=True)
    if len(self.branches):
      self.params.put("UpdaterAvailableBranches", ','.join(self.branches.keys()), block=True)

    last_uptime_onroad = self.params.get("UptimeOnroad", return_default=True)
    last_route_count = self.params.get("RouteCount", return_default=True)
    if update_success:
      self.params.put("LastUpdateTime", datetime.datetime.now(datetime.UTC).replace(tzinfo=None), block=True)
      self.params.put("LastUpdateUptimeOnroad", last_uptime_onroad, block=True)
      self.params.put("LastUpdateRouteCount", last_route_count, block=True)
    else:
      last_uptime_onroad = self.params.get("LastUpdateUptimeOnroad", return_default=True)
      last_route_count = self.params.get("LastUpdateRouteCount", return_default=True)

    if exception is None:
      self.params.remove("LastUpdateException")
    else:
      self.params.put("LastUpdateException", exception, block=True)

    # Write out current and new version info
    def get_description(basedir: str) -> str:
      if not os.path.exists(basedir):
        return ""

      version = ""
      branch = ""
      commit = ""
      commit_date = ""
      try:
        branch = self.get_branch(basedir)
        commit = self.get_commit_hash(basedir)[:7]
        with open(os.path.join(basedir, "openpilot", "common", "version.h")) as f:
          version = f.read().split('"')[1]

        commit_unix_ts = run(["git", "show", "-s", "--format=%ct", "HEAD"], basedir).rstrip()
        dt = datetime.datetime.fromtimestamp(int(commit_unix_ts))
        commit_date = dt.strftime("%b %d")
      except Exception:
        cloudlog.exception("updater.get_description")
      return f"{version} / {branch} / {commit} / {commit_date}"
    self.params.put("UpdaterCurrentDescription", get_description(BASEDIR), block=True)
    self.params.put("UpdaterCurrentReleaseNotes", parse_release_notes(BASEDIR), block=True)
    self.params.put("UpdaterNewDescription", get_description(FINALIZED), block=True)
    self.params.put("UpdaterNewReleaseNotes", parse_release_notes(FINALIZED), block=True)
    self.params.put_bool("UpdateAvailable", self.update_ready, block=True)

    # Handle user prompt
    for alert in ("Offroad_UpdateFailed", "Offroad_ConnectivityNeeded", "Offroad_ConnectivityNeededPrompt"):
      set_offroad_alert(alert, False)

    dt_uptime_onroad = (self.params.get("UptimeOnroad", return_default=True) - last_uptime_onroad) / (60*60)
    dt_route_count = self.params.get("RouteCount", return_default=True) - last_route_count
    if failed_count > 15 and exception is not None and self.has_internet:
      set_offroad_alert("Offroad_UpdateFailed", True)
    elif failed_count > 0:
      if dt_uptime_onroad > HOURS_NO_CONNECTIVITY_MAX and dt_route_count > ROUTES_NO_CONNECTIVITY_MAX:
        set_offroad_alert("Offroad_ConnectivityNeeded", True)
      elif dt_uptime_onroad > HOURS_NO_CONNECTIVITY_PROMPT and dt_route_count > ROUTES_NO_CONNECTIVITY_PROMPT:
        remaining = max(round(HOURS_NO_CONNECTIVITY_MAX - dt_uptime_onroad), 1)
        set_offroad_alert("Offroad_ConnectivityNeededPrompt", True, extra_text=f"{remaining} hour{'' if remaining == 1 else 's'}")

  def check_for_update(self) -> None:
    cloudlog.info("checking for updates")

    excluded_branches = ('release2', 'release2-staging')

    try:
      run(["git", "ls-remote", "origin", "HEAD"], OVERLAY_MERGED)
      self._has_internet = True
    except subprocess.CalledProcessError:
      self._has_internet = False

    setup_git_options(OVERLAY_MERGED)
    output = run(["git", "ls-remote", "--heads"], OVERLAY_MERGED)

    self.branches = {}
    for line in output.split('\n'):
      ls_remotes_re = r'(?P<commit_sha>\b[0-9a-f]{5,40}\b)(\s+)(refs\/heads\/)(?P<branch_name>.*$)'
      x = re.fullmatch(ls_remotes_re, line.strip())
      if x is not None and x.group('branch_name') not in excluded_branches:
        self.branches[x.group('branch_name')] = x.group('commit_sha')

    cur_branch = self.get_branch(OVERLAY_MERGED)
    cur_commit = self.get_commit_hash(OVERLAY_MERGED)
    new_branch = self.target_branch
    new_commit = self.branches.get(new_branch)  # oniq: never insert a missing branch with a None commit
    if (cur_branch, cur_commit) != (new_branch, new_commit):
      cloudlog.info(f"update available, {cur_branch} ({str(cur_commit)[:7]}) -> {new_branch} ({str(new_commit)[:7]})")
    else:
      cloudlog.info(f"up to date on {cur_branch} ({str(cur_commit)[:7]})")

  def fetch_update(self, expected: str | None = None) -> None:
    """expected (oniq): the commit the user's 받기 offered; anything else on the remote is not checked out."""
    cloudlog.info("attempting git fetch inside staging overlay")

    branch = self.target_branch
    if not fetchable(branch):  # oniq: the last guard, only the channel is ever downloaded
      raise RuntimeError(f"refusing to download {branch!r}: not the update channel")

    self.params.put("UpdaterState", "downloading...", block=True)

    set_consistent_flag(False)
    self.params.put_bool("UpdateAvailable", False, block=True)
    # oniq: a killed git command can leave locks or an incomplete worktree; the marker rebuilds that overlay on restart
    in_progress = fetch_marker()
    in_progress.touch()

    setup_git_options(OVERLAY_MERGED)

    run(["git", "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"], OVERLAY_MERGED)

    # oniq: only the submodule commits of the new version are needed, and the update below gets them. By default git also asks
    # for each one the history in between ever pinned, and fails when one of those was never published.
    # comma's installer clones without history. Such an install stays that way: asked plainly, git sends all of the history as
    # soon as the new version merges a branch that started before the installed one.
    shallow = run(["git", "rev-parse", "--is-shallow-repository"], OVERLAY_MERGED).strip() == "true"
    git_fetch_output = run(["git", "fetch", "--no-recurse-submodules", *(["--depth=1"] if shallow else []), "origin", branch], OVERLAY_MERGED)
    cloudlog.info("git fetch success: %s", git_fetch_output)
    if expected is not None and (fetched := run(["git", "rev-parse", "FETCH_HEAD"], OVERLAY_MERGED).strip()) != expected:
      raise RuntimeError(f"{branch} moved to {fetched[:7]} after the offer of {expected[:7]}")  # oniq: never another build
    # oniq: the check screened the commit it saw; the branch may have moved since (an automatic or stock download)
    if not is_oniq_version(getattr(release_at("FETCH_HEAD", OVERLAY_MERGED), "version", None)):
      raise RuntimeError(f"refusing to check out {branch}: not an ONIQPILOT release")

    cloudlog.info("git reset in progress")
    # Check out without running the installed LFS client, the new checkout installs its own below
    nolfs = ["-c", "filter.lfs.process=", "-c", "filter.lfs.required=false", "-c", "core.hooksPath=/dev/null"]
    cmds = [
      ["git", *nolfs, "checkout", "--force", "--no-recurse-submodules", "-B", branch, "FETCH_HEAD"],
      ["git", "branch", "--set-upstream-to", f"origin/{branch}"],
      ["git", *nolfs, "reset", "--hard"],
      ["git", "clean", "-xdff"],
      ["git", "submodule", "sync"],
      ["git", "submodule", "update", "--init", "--recursive"],
      ["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"],
    ]
    r = [run(cmd, OVERLAY_MERGED) for cmd in cmds]
    cloudlog.info("git reset success: %s", '\n'.join(r))

    # Only checkouts with LFS files need a client, so release updates don't depend on git-lfs
    if run(["git", "ls-files", ":(attr:filter=lfs)"], OVERLAY_MERGED):
      lfs = os.path.join(OVERLAY_MERGED, "tools/lfs.sh")
      run([lfs, "pull"] if os.path.isfile(lfs) else ["git", "lfs", "pull"], OVERLAY_MERGED)

    # TODO: show agnos download progress
    if AGNOS:
      handle_agnos_update()

    # oniq: every network transfer is done; the rest is a local copy, so an automatic download no longer stops when the
    # car leaves Park: the update screen keeps it alive like the user's tap
    self.params.remove("OniqAutoFetch")

    # Create the finalized, ready-to-swap update
    self.params.put("UpdaterState", "finalizing update...", block=True)
    finalize_update()
    in_progress.unlink()
    self.record_staged(branch)  # oniq: last, atomically: what is staged and for which channel
    cloudlog.info("finalize success!")


def main() -> None:
  # own process group, so manager also stops git gc's children
  os.setpgrp()
  params = Params()

  if params.get_bool("DisableUpdates"):
    cloudlog.warning("updates are disabled by the DisableUpdates param")
    sys.exit(0)

  with open(LOCK_FILE, 'w') as ov_lock_fd:
    try:
      fcntl.flock(ov_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
      raise RuntimeError("couldn't get overlay lock; is another instance running?") from e

    # Check if we just performed an update
    if Path(os.path.join(STAGING_ROOT, "old_openpilot")).is_dir():
      cloudlog.event("update installed")

    if not params.get("InstallDate"):
      t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
      params.put("InstallDate", t, block=True)

    updater = Updater()
    update_failed_count = 0 # TODO: Load from param?
    wait_helper = WaitTimeHelper()

    # oniq: a finalized update is kept across updated restarts (the manager starts and stops it with the update screen
    # and the vehicle state); it installs only with its record and the user's approval (staged_record.py)

    # set initial state
    params.put("UpdaterState", "idle", block=True)

    # oniq: requests after the last published pass are served, even one tapped while this updated started
    last_done = seed_done(params.get("OniqUpdaterPass"), params.get("OniqUpdateTaken"))

    # Run the update loop
    first_run = True
    while True:
      wait_helper.ready_event.clear()

      # Attempt an update
      exception = None
      checked = False
      follow_up = False
      checking = False  # oniq: a failed check leaves the overlay (and the staged build) as it was
      try:
        # TODO: reuse overlay from previous updated instance if it looks clean
        init_overlay()

        # ensure we have some params written soon after startup
        updater.set_params(False, update_failed_count, exception)

        if not system_time_valid() or first_run:
          first_run = False
          def wake_startup(done=last_done) -> bool:
            return system_time_valid() and new_request(params.get("OniqUpdateRequest"), done) is not None
          wait_helper.sleep(60, wake=wake_startup)
          continue

        update_failed_count += 1
        # oniq: this pass's request (the update screen) and the stock signal's, together
        pick = updater.target_branch
        request = new_request(params.get("OniqUpdateRequest"), last_done)
        if request is not None:
          last_done = request["id"]
        stock = {UserRequest.CHECK: CHECK, UserRequest.FETCH: FETCH}.get(wait_helper.user_request)
        wait_helper.user_request = UserRequest.NONE
        kind = pass_kind(request, stock, pick)

        # check for update
        params.put("UpdaterState", "checking...", block=True)
        if request is not None:
          params.put("OniqUpdateTaken", request["id"], block=True)  # oniq: consumed now; a killed pass never replays it
        checking = True
        updater.check_for_update()
        updater.screen_remote()  # oniq: a remote commit that is not an ONIQPILOT release is never offered or downloaded
        checked = True
        checking = False

        # download update: oniq's update mode (manual by default), the metered toggle and the car decide an automatic one
        offered = request["commit"] if request is not None and kind == FETCH else None
        if not updater.target_on_remote:
          cloudlog.info(f"skipping fetch, {pick} is not on the remote")
        elif offered is not None and updater.branches.get(pick) != offered:
          cloudlog.info(f"skipping fetch, the channel moved from the offered {offered[:7]}")  # oniq: the card shows the new one
        elif kind == FETCH:
          updater.fetch_update(offered)
          write_time_to_param(params, "UpdaterLastFetchTime")
        else:
          skip = auto_fetch_skip_reason(params.get_bool("OniqUpdateAuto"), params.get_bool("NetworkMetered"),
                                        params.get_bool("OniqNoAutoOnMetered"))
          if skip is None and not updater.download_needed:
            skip = "nothing new to download"
          if skip is None:
            skip = oniq_updater.auto_fetch_block()
          if kind == CHECK:
            cloudlog.info("skipping fetch, only checking")
            follow_up = skip is None  # what this check found, the automatic rules would download: the next pass does
          elif skip:
            cloudlog.info(f"skipping fetch, {skip}")
          else:
            # marked, so the manager stops it once the car leaves Park even with the update screen open
            params.put_bool("OniqAutoFetch", True, block=True)
            try:
              updater.fetch_update()
            finally:
              params.remove("OniqAutoFetch")
            write_time_to_param(params, "UpdaterLastFetchTime")
        update_failed_count = 0
      except subprocess.CalledProcessError as e:
        cloudlog.event(
          "update process failed",
          cmd=e.cmd,
          output=e.output,
          returncode=e.returncode
        )
        exception = f"command failed: {e.cmd}\n{e.output}"
        if not checking:  # oniq: only read-only git ran (ls-remote); dropping the canary would wipe the staged build
          OVERLAY_INIT.unlink(missing_ok=True)
      except Exception as e:
        cloudlog.exception("uncaught updated exception, shouldn't happen")
        exception = str(e)
        if not checking:
          OVERLAY_INIT.unlink(missing_ok=True)

      try:
        update_successful = (update_failed_count == 0)
        updater.set_params(update_successful, update_failed_count, exception)
        updater.publish_pass(checked, last_done)  # oniq: results first, then idle (the screen reads them on idle)
      except Exception:
        cloudlog.exception("uncaught updated exception while setting params, shouldn't happen")
      finally:
        params.put("UpdaterState", "idle", block=True)

      # oniq: sooner when the update screen's request waits, signal or not; a pass every 30 min otherwise
      def wake(done=last_done) -> bool:
        return new_request(params.get("OniqUpdateRequest"), done) is not None
      if follow_up:
        delay = oniq_updater.FOLLOW_UP_S
      else:
        delay = oniq_updater.FAILED_RETRY_S if update_failed_count > 0 else oniq_updater.AUTO_CHECK_INTERVAL_S
      wait_helper.sleep(delay, wake=wake)


if __name__ == "__main__":
  main()
