#!/usr/bin/env python3
import os
import math
import re
import datetime
import subprocess
import psutil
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
from openpilot.selfdrive.hioniq.release_info import local_release, refresh_new_release
from openpilot.selfdrive.hioniq.staged_record import clear_record, installable, installable_record, write_record
from openpilot.selfdrive.hioniq.update_policy import (CHECK, FETCH, adopt_target, auto_fetch_skip_reason, new_request, pass_kind,
                                                       pick_moved, resolve_pick, seed_done)
from openpilot.system.hardware import AGNOS, HARDWARE
from openpilot.system.version import get_build_metadata
from openpilot.system.updated.process import run

LOCK_FILE = os.getenv("UPDATER_LOCK_FILE", "/tmp/safe_staging_overlay.lock")
STAGING_ROOT = os.getenv("UPDATER_STAGING_ROOT", "/data/safe_staging")

OVERLAY_UPPER = os.path.join(STAGING_ROOT, "upper")
OVERLAY_METADATA = os.path.join(STAGING_ROOT, "metadata")
OVERLAY_MERGED = os.path.join(STAGING_ROOT, "merged")
FINALIZED = os.path.join(STAGING_ROOT, "finalized")

OVERLAY_INIT = Path(os.path.join(BASEDIR, ".overlay_init"))

# do not allow to engage after this many hours onroad and this many routes
HOURS_NO_CONNECTIVITY_MAX = 2700
ROUTES_NO_CONNECTIVITY_MAX = 8400
# send an offroad prompt after this many hours onroad and this many routes
HOURS_NO_CONNECTIVITY_PROMPT = 2300
ROUTES_NO_CONNECTIVITY_PROMPT = 8000


class UserRequest:
  NONE = 0
  CHECK = 1
  FETCH = 2

SLEEP_SLICE_S = 2.0  # ionpilot: how often a sleep looks at the pick and the screen's request (no signal needed)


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
    """ionpilot: also ends early once wake() holds, checked every SLEEP_SLICE_S (the pick moved, a request waits)."""
    end = time.monotonic() + t
    while (remaining := end - time.monotonic()) > 0:
      if wake is not None and wake():
        return
      if self.ready_event.wait(timeout=min(remaining, SLEEP_SLICE_S) if wake is not None else remaining):
        return

def write_time_to_param(params, param) -> None:
  t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
  params.put(param, t)

def set_consistent_flag(consistent: bool) -> None:
  os.sync()
  consistent_file = Path(os.path.join(FINALIZED, ".overlay_consistent"))
  if consistent:
    consistent_file.touch()
  elif not consistent:
    clear_record(FINALIZED)  # ionpilot: the staged record first; the launcher needs both (staged_record.py)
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
  params.put_bool("UpdateAvailable", False)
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
  params.put("GitDiff", git_diff)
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

  # Fetch already downloads packed objects. Repacking every ref here is not
  # needed to install an update and can consume over 1 GiB on a 4 GiB device.
  # Keep LFS pruning, but leave full Git repository maintenance out of updates.
  cloudlog.info("Starting LFS cleanup in finalized update (Git repack skipped)")
  t = time.monotonic()
  try:
    run(["git", "lfs", "prune"], FINALIZED)
    cloudlog.event("Done LFS cleanup", duration=time.monotonic() - t)
  except subprocess.CalledProcessError:
    cloudlog.exception(f"Failed LFS cleanup, took {time.monotonic() - t:.3f} s")

  set_consistent_flag(True)
  cloudlog.info("done finalizing overlay")


AGNOS_EVIDENCE_TIMEOUT = 1.0
# ionpilot: stock waited 1.5 h between passes, longer than the 60 min a parked device stays on (MaxTimeOffroadMin), so a
# release published after the first pass of a parked session was never seen. A pass with nothing new is a cheap check.
AUTO_CHECK_INTERVAL_S = 30*60
FOLLOW_UP_S = 5.0  # after a check-only pass that found a download the automatic rules allow


def agnos_installation_allowed(sm, params: Params) -> bool:
  """Wait for current vehicle evidence, including publishers delayed behind deviceState."""
  from openpilot.cereal.services import SERVICE_LIST
  from openpilot.common.vehicle_parked import car_is_unrecognized, car_state_fresh
  from openpilot.selfdrive.hioniq.parked_update import ignition_status, offroad_source_ready, update_allowed

  deadline = time.monotonic() + AGNOS_EVIDENCE_TIMEOUT
  while True:
    remaining = deadline - time.monotonic()
    sm.update(max(0, min(50, int(remaining * 1000))))
    expired = time.monotonic() >= deadline
    now = time.monotonic_ns()
    device_stamp = sm.logMonoTime["deviceState"]
    device_fresh = (sm.valid["deviceState"] and device_stamp
                    and 0 <= now - device_stamp < int(10e9 / SERVICE_LIST["deviceState"].frequency))
    if device_fresh:
      started = sm["deviceState"].started
      ignition = ignition_status(sm)
      if car_state_fresh(sm, time.monotonic_ns()) and sm.valid["carState"] and ignition is not None:
        speed = sm["carState"].vEgo
        if car_is_unrecognized(params) and (not math.isfinite(speed) or speed != 0):
          return False
        return update_allowed(sm, params)
      # card runs only onroad. Absence is admissible only after the bounded wait,
      # with fresh ignition-off evidence. NOBOARD still requires an unobserved
      # vehicle and cannot substitute for ignition evidence on a known MOCK.
      if (expired and not started and not sm.seen["carState"]
          and (ignition is False or (not car_is_unrecognized(params) and offroad_source_ready(sm)))):
        return update_allowed(sm, params)
    if expired:
      return False


def auto_fetch_block() -> str | None:
  """ionpilot: why an automatic download must not start now, or None. It needs the car parked or off, by the AGNOS
  admission's own evidence (a device alone on a desk reads as ignition off), and with the ignition on unmetered Wi-Fi or
  ethernet, whatever IonpilotNoAutoOnMetered says: the update screen keeps updated alive in any state, and only the
  user's tap downloads then. A panda reporting ignition on counts as on even while deviceState.started lags it during
  the onroad/offroad transitions; a missing panda report (a NOBOARD bench device) does not, so the toggle decides."""
  from openpilot.cereal import messaging
  from openpilot.selfdrive.hioniq.parked_update import ignition_status, unmetered_network
  sm = messaging.SubMaster(["deviceState", "pandaStates", "carState"])
  if not agnos_installation_allowed(sm, Params()):
    return "car is not parked"
  ignition_on = sm["deviceState"].started or ignition_status(sm) is True
  if ignition_on and not unmetered_network(sm["deviceState"]):
    return "ignition on without unmetered Wi-Fi"
  return None


def handle_agnos_update() -> None:
  from openpilot.system.hardware.tici.agnos import flash_agnos_update, get_target_slot_number

  cur_version = HARDWARE.get_os_version()
  agnos_config = run(["bash", "-c", r"""unset AGNOS_VERSION AGNOS_MANIFEST_PATH
source launch_env.sh && printf '%s\n%s' "$AGNOS_VERSION" "$AGNOS_MANIFEST_PATH"
"""], OVERLAY_MERGED).strip()
  updated_version, _, staged_manifest = agnos_config.partition("\n")

  cloudlog.info(f"AGNOS version check: {cur_version} vs {updated_version}")
  if cur_version == updated_version:
    return

  # prevent an openpilot getting swapped in with a mismatched or partially downloaded agnos
  set_consistent_flag(False)

  cloudlog.info(f"Beginning background installation for AGNOS {updated_version}")

  if not staged_manifest:
    staged_manifest = "openpilot/system/hardware/tici/agnos.json"
    try:
      with open("/sys/firmware/devicetree/base/model") as f:
        model = f.read().replace("\x00", "").strip().lower().removeprefix("comma ")
      print(f"[agnos] device model: {model}", flush=True)

      if model in ("c3", "tici"):
        staged_manifest = "openpilot/system/hardware/tici/agnos-tici.json"
    except OSError as e:
      print(f"[agnos] model read failed: {e}", flush=True)
  manifest_path = os.path.join(OVERLAY_MERGED, staged_manifest)
  print(f"[agnos] manifest_path: {manifest_path}", flush=True)
  target_slot_number = get_target_slot_number()
  try:
    set_offroad_alert("Offroad_NeosUpdate", True)
    params = Params()
    if params.get("Offroad_NeosUpdate") is None:
      raise RuntimeError("AGNOS 설치 상태를 기록할 수 없습니다.")
    # Manager revokes the update-screen permission while this alert marks an OS flash.
    # Publish the marker before sampling so motion cannot gain admission through the screen lease.
    from openpilot.cereal import messaging
    sm = messaging.SubMaster(["deviceState", "pandaStates", "carState"])
    if not agnos_installation_allowed(sm, params):
      raise RuntimeError("AGNOS를 설치하려면 주차해야 합니다.")
    flash_agnos_update(manifest_path, target_slot_number, cloudlog)
  finally:
    set_offroad_alert("Offroad_NeosUpdate", False)



class Updater:
  def __init__(self):
    self.params = Params()
    self.branches: dict[str, str] = {}  # ionpilot: a plain dict, never a None ref for a missing branch
    self._has_internet: bool = False
    self._pass_target: str | None = None
    self.pass_adopted: str | None = None  # the adopted pick this pass's pick was resolved from

  @property
  def has_internet(self) -> bool:
    return self._has_internet

  def resolve_now(self) -> str:
    """ionpilot: the shared resolver (update_policy.resolve_pick) over the adopted pick, as the launcher runs it."""
    checked_out = self.get_branch(BASEDIR)
    return resolve_pick(self.params.get("IonpilotTargetBranch"), checked_out, HARDWARE.get_device_type()) or checked_out

  def begin_pass(self) -> str:
    """ionpilot: adopt the slot (a pick whose wake beat the manager loop), then fix this pass's pick from one read of
    the adopted pick, kept in pass_adopted: the baseline for "did the pick move" at the end of the pass."""
    adopt_target(self.params)
    self.pass_adopted = self.params.get("IonpilotTargetBranch")
    checked_out = self.get_branch(BASEDIR)
    self._pass_target = resolve_pick(self.pass_adopted, checked_out, HARDWARE.get_device_type()) or checked_out
    return self._pass_target

  @property
  def target_branch(self) -> str:
    # ionpilot: one pick per pass, so a pick during the pass never reaches its lookups
    return self._pass_target if self._pass_target is not None else self.resolve_now()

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
      # ionpilot: and the launcher would install it (the same predicate it runs)
      installs = installable(FINALIZED, self.target_branch, head=lambda: self.get_commit_hash(FINALIZED))
      return ((hash_mismatch or branch_mismatch) and on_target_branch and installs)
    return False

  @property
  def update_available(self) -> bool:
    if os.path.isdir(OVERLAY_MERGED) and len(self.branches) > 0:
      remote = self.branches.get(self.target_branch)
      if remote is None:  # ionpilot: nothing to download for a branch the remote lacks
        return False
      hash_mismatch = self.get_commit_hash(OVERLAY_MERGED) != remote
      branch_mismatch = self.get_branch(OVERLAY_MERGED) != self.target_branch
      return hash_mismatch or branch_mismatch
    return False

  @property
  def download_needed(self) -> bool:
    """ionpilot: this pick's remote commit is neither what runs nor the staged build the launcher would install. Stock
    downloaded and re-finalized (a full copy of the tree, the staged build gone meanwhile) on every automatic pass."""
    remote = self.branches.get(self.target_branch)
    if remote is None:
      return False
    record = installable_record(FINALIZED, self.target_branch, head=lambda: self.get_commit_hash(FINALIZED))
    if record is not None:  # a staged build that is not the remote (newer, or the branch moved back) is replaced
      return record["commit"] != remote
    return remote != self.get_commit_hash(BASEDIR) or self.get_branch(BASEDIR) != self.target_branch

  def record_staged(self, branch: str) -> None:
    release = local_release(Path(FINALIZED))
    write_record(FINALIZED, branch, self.get_commit_hash(FINALIZED), release.version if release else None,
                 release.notes_ko if release else (), notes_en=release.notes_en if release else None)

  def publish_pass(self, checked: bool, done: int) -> None:
    """ionpilot: one record per finished pass: the last request it took, its pick, and that pick's remote commit (None
    when the remote lacks the branch, or the check failed). Whether anything is staged is read from disk, not here."""
    self.params.put("IonpilotUpdaterPass", {"done": done, "pick": self.target_branch, "ok": checked,
                                            "remote": self.branches.get(self.target_branch) if checked else None})

  def get_branch(self, path: str) -> str:
    return run(["git", "rev-parse", "--abbrev-ref", "HEAD"], path).rstrip()

  def get_commit_hash(self, path: str = OVERLAY_MERGED) -> str:
    return run(["git", "rev-parse", "HEAD"], path).rstrip()

  def set_params(self, update_success: bool, failed_count: int, exception: str | None) -> None:
    self.params.put("UpdateFailedCount", failed_count)
    # ionpilot: UpdaterTargetBranch is the choosers' slot; updated never writes it (update_policy.adopt_target)

    self.params.put_bool("UpdaterFetchAvailable", self.update_available)
    if len(self.branches):
      self.params.put("UpdaterAvailableBranches", ','.join(self.branches.keys()))

    last_uptime_onroad = self.params.get("UptimeOnroad", return_default=True)
    last_route_count = self.params.get("RouteCount", return_default=True)
    if update_success:
      self.params.put("LastUpdateTime", datetime.datetime.now(datetime.UTC).replace(tzinfo=None))
      self.params.put("LastUpdateUptimeOnroad", last_uptime_onroad)
      self.params.put("LastUpdateRouteCount", last_route_count)
    else:
      last_uptime_onroad = self.params.get("LastUpdateUptimeOnroad", return_default=True)
      last_route_count = self.params.get("LastUpdateRouteCount", return_default=True)

    if exception is None:
      self.params.remove("LastUpdateException")
    else:
      self.params.put("LastUpdateException", exception)

    # Write out current and new version info
    def get_description(basedir: str) -> str:
      if not os.path.exists(basedir):
        return ""

      def read_version(path: str) -> str:
        for rel_path in ("common/version.h", "openpilot/common/version.h"):
          version_path = os.path.join(path, rel_path)
          if os.path.exists(version_path):
            with open(version_path) as f:
              return f.read().split('"')[1]
        return ""

      version = ""
      branch = ""
      commit = ""
      commit_date = ""
      try:
        branch = self.get_branch(basedir)
        commit = self.get_commit_hash(basedir)[:7]
        version = read_version(basedir)

        commit_unix_ts = run(["git", "show", "-s", "--format=%ct", "HEAD"], basedir).rstrip()
        dt = datetime.datetime.fromtimestamp(int(commit_unix_ts))
        commit_date = dt.strftime("%b %d")
      except Exception:
        cloudlog.exception("updater.get_description")
      return f"{version} / {branch} / {commit} / {commit_date}"
    self.params.put("UpdaterCurrentDescription", get_description(BASEDIR))
    self.params.put("UpdaterCurrentReleaseNotes", parse_release_notes(BASEDIR))
    self.params.put("UpdaterNewDescription", get_description(FINALIZED))
    self.params.put("UpdaterNewReleaseNotes", parse_release_notes(FINALIZED))
    self.params.put_bool("UpdateAvailable", self.update_ready)

    # Handle user prompt
    for alert in ("Offroad_UpdateFailed", "Offroad_ConnectivityNeeded", "Offroad_ConnectivityNeededPrompt"):
      set_offroad_alert(alert, False)

    dt_uptime_onroad = (self.params.get("UptimeOnroad", return_default=True) - last_uptime_onroad) / (60*60)
    dt_route_count = self.params.get("RouteCount", return_default=True) - last_route_count
    build_metadata = get_build_metadata()
    if failed_count > 15 and exception is not None and self.has_internet:
      if build_metadata.tested_channel:
        extra_text = "Ensure the software is correctly installed. Uninstall and re-install if this error persists."
      else:
        extra_text = exception
      set_offroad_alert("Offroad_UpdateFailed", True, extra_text=extra_text)
    elif failed_count > 0:
      if dt_uptime_onroad > HOURS_NO_CONNECTIVITY_MAX and dt_route_count > ROUTES_NO_CONNECTIVITY_MAX:
        set_offroad_alert("Offroad_ConnectivityNeeded", True)
      elif dt_uptime_onroad > HOURS_NO_CONNECTIVITY_PROMPT and dt_route_count > ROUTES_NO_CONNECTIVITY_PROMPT:
        remaining = max(HOURS_NO_CONNECTIVITY_MAX - dt_uptime_onroad, 1)
        set_offroad_alert("Offroad_ConnectivityNeededPrompt", True, extra_text=f"{remaining} hour{'' if remaining == 1 else 's'}.")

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
    new_commit = self.branches.get(new_branch)  # ionpilot: never insert a missing branch with a None commit
    if (cur_branch, cur_commit) != (new_branch, new_commit):
      cloudlog.info(f"update available, {cur_branch} ({str(cur_commit)[:7]}) -> {new_branch} ({str(new_commit)[:7]})")
    else:
      cloudlog.info(f"up to date on {cur_branch} ({str(cur_commit)[:7]})")
    refresh_new_release(self.params, self.get_commit_hash(BASEDIR), new_commit, new_branch, repo_dir=OVERLAY_MERGED)  # ionpilot: one record, tagged

  def fetch_update(self) -> None:
    cloudlog.info("attempting git fetch inside staging overlay")

    self.params.put("UpdaterState", "downloading...")

    set_consistent_flag(False)
    self.params.put_bool("UpdateAvailable", False)
    # A killed Git command can leave locks or an incomplete worktree. Rebuild that overlay on restart.
    in_progress = fetch_marker()
    in_progress.touch()

    setup_git_options(OVERLAY_MERGED)

    run(["git", "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"], OVERLAY_MERGED)

    branch = self.target_branch
    git_fetch_output = run(["git", "fetch", "origin", branch], OVERLAY_MERGED)
    cloudlog.info("git fetch success: %s", git_fetch_output)

    cloudlog.info("git reset in progress")
    cmds = [
      ["git", "checkout", "--force", "--no-recurse-submodules", "-B", branch, "FETCH_HEAD"],
      ["git", "branch", "--set-upstream-to", f"origin/{branch}"],
      ["git", "reset", "--hard"],
      ["git", "clean", "-xdff"],
      ["git", "submodule", "sync"],
      ["git", "submodule", "update", "--init", "--recursive"],
      ["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"],
    ]
    r = [run(cmd, OVERLAY_MERGED) for cmd in cmds]
    cloudlog.info("git reset success: %s", '\n'.join(r))

    # TODO: show agnos download progress
    if AGNOS:
      handle_agnos_update()

    # ionpilot: every network transfer is done; the rest is a local copy, so an automatic download no longer has to stop
    # when the car leaves Park or the network changes: the update screen keeps it alive like the user's tap
    self.params.remove("IonpilotAutoFetch")

    # Create the finalized, ready-to-swap update
    self.params.put("UpdaterState", "finalizing update...")
    finalize_update()
    in_progress.unlink()
    self.record_staged(branch)  # ionpilot: last, atomically: what is staged and for which pick
    cloudlog.info("finalize success!")


def main() -> None:
  params = Params()

  if params.get_bool("DisableUpdates"):
    cloudlog.warning("updates are disabled by the DisableUpdates param")
    exit(0)

  with open(LOCK_FILE, 'w') as ov_lock_fd:
    try:
      fcntl.flock(ov_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
      raise RuntimeError("couldn't get overlay lock; is another instance running?") from e

    # A terminated flash leaves its marker fail-closed until a safely admitted restart owns the lock.
    set_offroad_alert("Offroad_NeosUpdate", False)

    # Set low io priority
    proc = psutil.Process()
    if psutil.LINUX:
      proc.ionice(psutil.IOPRIO_CLASS_BE, value=7)

    # Check if we just performed an update
    if Path(os.path.join(STAGING_ROOT, "old_openpilot")).is_dir():
      cloudlog.event("update installed")

    if not params.get("InstallDate"):
      t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
      params.put("InstallDate", t)

    updater = Updater()
    update_failed_count = 0 # TODO: Load from param?
    wait_helper = WaitTimeHelper()

    # set initial state
    params.put("UpdaterState", "idle")

    # ionpilot: requests after the last published pass are served, even one tapped while this updated started
    last_done = seed_done(params.get("IonpilotUpdaterPass"), params.get("IonpilotUpdateTaken"))

    # Run the update loop
    first_run = True
    while True:
      wait_helper.ready_event.clear()

      # Attempt an update
      exception = None
      checked = False
      follow_up = False
      adopted = params.get("IonpilotTargetBranch")
      try:
        # ionpilot: adopt the slot and fix this pass's pick (git on the installed tree: inside the try)
        pick = updater.begin_pass()
        adopted = updater.pass_adopted  # what the pick was frozen from, never a later read
        # TODO: reuse overlay from previous updated instance if it looks clean
        init_overlay()

        # ensure we have some params written soon after startup
        updater.set_params(False, update_failed_count, exception)

        if not system_time_valid() or first_run:
          first_run = False
          def wake_startup(adopted=adopted, done=last_done) -> bool:
            return pick_moved(params, adopted) or (
              system_time_valid() and new_request(params.get("IonpilotUpdateRequest"), done) is not None
            )
          wait_helper.sleep(60, wake=wake_startup)
          continue

        update_failed_count += 1
        # ionpilot: this pass's request, the stock signal's request and whether the pick was ever checked, together
        request = new_request(params.get("IonpilotUpdateRequest"), last_done)
        if request is not None:
          last_done = request["id"]
        stock = {UserRequest.CHECK: CHECK, UserRequest.FETCH: FETCH}.get(wait_helper.user_request)
        wait_helper.user_request = UserRequest.NONE
        kind = pass_kind(request, stock, pick, adopted, params.get("IonpilotCheckedPick"))

        # check for update
        params.put("UpdaterState", "checking...")
        if request is not None:
          params.put("IonpilotUpdateTaken", request["id"])  # ionpilot: consumed now; a killed pass never replays it
        updater.check_for_update()
        checked = True
        if params.get("IonpilotCheckedPick") != pick:
          params.put("IonpilotCheckedPick", pick)

        # download update: ionpilot's update mode, metered toggle and the car's state decide the automatic fetch
        adopt_target(params)
        if updater.resolve_now() != pick:
          # ionpilot: picked another branch during this pass: no download; the next pass checks the new pick
          cloudlog.info(f"skipping fetch, the pick moved from {pick}")
        elif not updater.target_on_remote:
          cloudlog.info(f"skipping fetch, {pick} is not on the remote")
        elif kind == FETCH:
          updater.fetch_update()
          write_time_to_param(params, "UpdaterLastFetchTime")
        else:
          skip = auto_fetch_skip_reason(params.get("IonpilotUpdateMode"), params.get_bool("NetworkMetered"),
                                        params.get("IonpilotNoAutoOnMetered", return_default=True))
          if skip is None and not updater.download_needed:
            skip = "nothing new to download"
          if skip is None:
            skip = auto_fetch_block()
          if kind == CHECK:
            cloudlog.info("skipping fetch, only checking")
            # ionpilot: what this check found, the automatic rules would download: the next pass does it now
            follow_up = skip is None
          elif skip:
            cloudlog.info(f"skipping fetch, {skip}")
          else:
            # ionpilot: marked, so the manager stops it once the car leaves Park even with the update screen open
            params.put_bool("IonpilotAutoFetch", True)
            try:
              updater.fetch_update()
            finally:
              params.remove("IonpilotAutoFetch")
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
        OVERLAY_INIT.unlink(missing_ok=True)
      except Exception as e:
        cloudlog.exception("uncaught updated exception, shouldn't happen")
        exception = str(e)
        OVERLAY_INIT.unlink(missing_ok=True)

      try:
        update_successful = (update_failed_count == 0)
        updater.set_params(update_successful, update_failed_count, exception)
        updater.publish_pass(checked, last_done)  # ionpilot
      except Exception:
        cloudlog.exception("uncaught updated exception while setting params, shouldn't happen")
      finally:
        params.put("UpdaterState", "idle")

      # infrequent attempts if we successfully updated recently
      # ionpilot: sooner when the pick moves or the screen's request waits, signal or not
      def wake(adopted=adopted, done=last_done) -> bool:
        return pick_moved(params, adopted) or new_request(params.get("IonpilotUpdateRequest"), done) is not None
      wait_helper.sleep(FOLLOW_UP_S if follow_up else 5*60 if update_failed_count > 0 else AUTO_CHECK_INTERVAL_S, wake=wake)


if __name__ == "__main__":
  main()
