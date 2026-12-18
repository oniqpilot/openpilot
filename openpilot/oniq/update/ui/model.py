"""What the 오닉파일럿 / 버전 screen shows, from updated's params and the staged record on disk. No drawing here, so it is
testable without a window. Ported from the 12.16 release line (selfdrive/ui/ionpilot_update.py).

updated writes UpdaterState (idle / checking... / downloading... / finalizing update...), UpdateFailedCount and, per
finished pass, one OniqUpdaterPass record {done, pick, ok, remote}; release_info writes one OniqNewRelease record. The
pick is always the channel (policy.ONIQ_CHANNEL). What 재부팅해서 적용 installs is finalized/.oniq_staged.json, only
when the launcher's own check (staged_record.installable) passes. A tap writes OniqUpdateRequest {id, kind, pick}, then
wakes updated (SIGUSR1); the pass that took it publishes its id as done. The current version comes from RELEASE.json.
"""
from __future__ import annotations

import datetime
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

# English msgids stay ASCII: a device left in English draws them with the Latin atlas, which has no ·, → or …
# (assets/fonts/process.py puts app_ko.po's characters only into the Korean atlas). The Korean msgstrs use them.

from openpilot.oniq.boot import lang
from openpilot.oniq.update.apply import Staged, estimate
from openpilot.oniq.update.channels import channel_name
from openpilot.oniq.update.policy import request_id, resolve_pick
from openpilot.oniq.update.staged_record import MARKER, RECORD, installable_record, overlay_fresh
from openpilot.oniq.update.versions import is_older, same_version
from openpilot.system.ui.lib.multilang import tr as _tr, tr_noop

PREBUILT = "prebuilt"  # launch_chffrplus.sh skips build.py when the installed tree has it
MAX_NOTES = 3
ERROR_CHARS = 80
UPDATER_TIMEOUT = 10.0  # seconds for updated to leave idle after a tap, as the stock update button waited
BUSY_STATES = ("checking...", "downloading...", "finalizing update...")
WAKE_SIGNAL = "SIGUSR1"  # only wakes updated (a stock CHECK); what to do is in OniqUpdateRequest
UPDATER_MATCH = "system.updated.updated"  # pkill -f pattern for the managed updated process, as the stock button used

MODE_LABELS = (tr_noop("check, then download"), tr_noop("download automatically"))  # OniqUpdateAuto off (default), on


@dataclass(frozen=True)
class UpdateSnapshot:
  updater_state: str
  fetch_available: bool  # this pick's remote commit is not what runs, and not what is staged
  update_ready: bool     # the launcher would install the staged build at the next boot, and it is not what runs
  failed: bool
  checked: bool          # this pick's last pass reached the remote (OniqUpdaterPass.ok)
  new_version: str | None  # the release of this pick's remote commit (release_info)
  new_notes: tuple[str, ...]
  ready_version: str | None  # the staged build's own RELEASE.json, only while it installs
  ready_notes: tuple[str, ...]
  error: str  # the first line of LastUpdateException
  channel_missing: bool = False  # this pick's last successful check found nothing to offer: no such branch, or not an ONIQPILOT release
  done: int = 0  # the last request updated took (OniqUpdaterPass.done)
  pending_pick: bool = False  # a pick written and not adopted yet: no button acts on the old one
  new_commit: str = ""
  ready_commit: str = ""


@dataclass(frozen=True)
class PendingRequest:
  """A tap the updater has not finished: shown at once, and a timeout if updated never takes it."""
  kind: str  # "check" | "fetch"
  since: float
  responded: bool = False
  id: int = 0  # OniqUpdateRequest.id; the pass that publishes it as done acknowledges the tap


@dataclass(frozen=True)
class UpdateView:
  status: str      # the card's headline
  summary: str     # the device panel button's value
  versions: str    # current → the build this card is about
  notes: tuple[str, ...]
  can_check: bool  # [지금 확인]
  can_fetch: bool  # [받기]: the remote commit is not downloaded yet
  can_reboot: bool  # [재부팅해서 적용]: a finalized build is staged
  fetch_version: str = ""   # what 받기 downloads
  reboot_version: str = ""  # what 재부팅해서 적용 installs
  pick: str | None = None   # the branch this view is about: 받기 asks for this one, whatever was picked since
  staged_key: tuple[str, str] | None = None
  shows_staged_build: bool = False
  staged_note_count: int = 0
  shown_staged_note_count: int = 0
  installed_version: str = ""
  has_update: bool = False
  target_commit: str = ""  # the build named by the version row
  newer_commit: str = ""  # the separate download offer while a build is staged
  busy_status: str = ""  # visible on the disabled primary button
  fetch_commit: str = ""  # the full commit 받기 downloads: the download request names it


def _notes(raw) -> tuple[str, ...]:
  return tuple(raw) if isinstance(raw, (list, tuple)) and all(isinstance(n, str) for n in raw) else ()


def effective_pick(params=None, device_type: str | None = None) -> str:
  """The branch updates follow: the same resolver as system/updated and the launcher (always the channel)."""
  return resolve_pick()


def shown_pick(params=None, device_type: str | None = None) -> str:
  return effective_pick()


def _pass_record(params) -> dict | None:
  record = params.get("OniqUpdaterPass")
  if not isinstance(record, dict) or not isinstance(record.get("pick"), str) or not isinstance(record.get("ok"), bool):
    return None
  done, remote = record.get("done"), record.get("remote")
  if not isinstance(done, int) or isinstance(done, bool) or not (remote is None or isinstance(remote, str)):
    return None
  return record


_SAMPLE = object()


def read_snapshot(params, staged: dict | None, device_type: str | None = None, pick=_SAMPLE) -> UpdateSnapshot:
  """staged: the staged record, only if the launcher would install it for this pick (StagedCheck). Every per-branch fact
  comes from a record tagged with its branch and counts only for the current pick; the untagged stock flags are not read.
  S = staged and not what runs; R = this pick's remote commit. 받기 when R is not what runs and not what is staged.
  pick: the screen's one sample for this render (the card and 받기 share it); read here only when not given."""
  if pick is _SAMPLE:
    pick = effective_pick(params, device_type)
  last = _pass_record(params)
  record = last if last is not None and last["pick"] == pick else None
  ok = bool(record and record["ok"])
  remote = record["remote"] if ok else None
  installed_commit, installed_branch = params.get("GitCommit"), params.get("GitBranch")
  staged = staged if ready_build(params, staged, pick) is not None else None
  differs = remote is not None and (remote != installed_commit or pick != installed_branch)
  release = params.get("OniqNewRelease")
  release = release if isinstance(release, dict) and remote is not None and release.get("branch") == pick and \
    release.get("commit") == remote else None
  notes_key = "notes_en" if lang.read(params) == lang.EN else "notes"
  return UpdateSnapshot(
    updater_state=params.get("UpdaterState") or "",
    fetch_available=differs and not (staged is not None and staged.get("commit") == remote),
    update_ready=staged is not None,
    failed=(params.get("UpdateFailedCount") or 0) > 0,
    checked=ok,
    new_version=(release.get("version") or None) if release and isinstance(release.get("version"), str) else None,
    new_notes=_notes(release.get(notes_key)) if release else (),
    ready_version=staged.get("version") if staged else None,
    ready_notes=_notes(staged.get(notes_key)) if staged else (),
    error=(params.get("LastUpdateException") or "").strip().split("\n", 1)[0][:ERROR_CHARS],
    channel_missing=ok and remote is None,  # this pick's successful pass only
    done=last["done"] if last is not None else 0,  # any pass acknowledges a request, whatever its pick
    pending_pick=False,  # one channel: a pick never waits for adoption
    new_commit=remote or "",
    ready_commit=staged["commit"] if staged else "",
  )


def ready_build(params, staged: dict | None, pick: str | None) -> Staged | None:
  """S, the build 재부팅해서 적용 installs: the staged record the launcher would install for this pick (StagedCheck),
  unless it is what runs. The card, the notice and the 「지금 업데이트할까요?」 prompt all mean this one."""
  if staged is None or staged.get("branch") != pick or \
     (staged.get("commit") == params.get("GitCommit") and pick == params.get("GitBranch")):
    return None
  version = staged.get("version")
  return Staged(staged["branch"], staged["commit"], version if isinstance(version, str) and version else None,
                needs_build=not staged.get("prebuilt", False))


def notice_text(staged: Staged, current_version: str | None, tr: Callable[[str], str] = _tr) -> tuple[str, str]:
  """The notice (the offroad alert's title and body)."""
  body = tr("Tap to update")
  if staged.version:
    version = f"{staged.version} ({staged.commit[:7]})" if same_version(staged.version, current_version) else \
      tr("{} -> {}").format(current_version or "-", staged.version)
    body = version + "\n" + body
  return tr("Your update is ready"), body


def prompt_text(staged: Staged, tr: Callable[[str], str] = _tr) -> str:
  """The question, with the estimate (update_apply.APPLY_MINUTES); says so when a build follows the reboot."""
  lo, hi = estimate(staged)
  if staged.needs_build:
    return tr("Update now?\nIt takes about {}-{} min\n(with the build after the reboot)").format(lo, hi)
  return tr("Update now?\nIt takes about {}-{} min").format(lo, hi)


class StagedCheck:
  """The launcher's install check (staged_record.installable) on the staged build, for the screen. Cached by the marker's
  and the record's stat, so git runs only when they change: updated removes the record before touching the build and
  writes a new one after. fresh() skips the cache (the reboot tap)."""

  def __init__(self, finalized: str, head: Callable[[], str | None] | None = None, *, install_dir: str | None = None):
    self._finalized = finalized
    self._head = head
    self._install_dir = install_dir
    self._overlay_fresh = False
    self._next_overlay_check = 0.0
    self._key: tuple | None = None
    self._value: dict | None = None

  def _signature(self, pick: str | None) -> tuple:
    stats = []
    for name in (MARKER, RECORD):
      try:
        st = os.stat(Path(self._finalized, name))
        stats.append((st.st_ino, st.st_mtime_ns, st.st_size))
      except OSError:
        stats.append(None)
    return (pick, *stats)

  def _can_swap(self, *, fresh: bool = False) -> bool:
    if self._install_dir is None:
      return True
    now = time.monotonic()
    if fresh or now >= self._next_overlay_check:
      self._overlay_fresh = overlay_fresh(self._install_dir)
      self._next_overlay_check = now + 1.0
    return self._overlay_fresh

  def _record(self, pick: str | None) -> dict | None:
    """The record, plus whether the staged tree is prebuilt (the launcher builds after the swap unless it is)."""
    record = installable_record(self._finalized, pick, head=self._head)
    return {**record, "prebuilt": Path(self._finalized, PREBUILT).is_file()} if record is not None else None

  def fresh(self, pick: str | None) -> dict | None:
    record = self._record(pick)
    return record if record is not None and self._can_swap(fresh=True) else None

  def __call__(self, pick: str | None) -> dict | None:
    key = self._signature(pick)
    if key != self._key:
      self._key, self._value = key, self._record(pick)
    return self._value if self._value is not None and self._can_swap() else None


def write_request(params, kind: str, pick: str | None, commit: str | None = None) -> int:
  """The tap, for updated to take at its next pass; written before the wake signal. Returns its id. A download names the
  commit the card offered: updated fetches that one or nothing (the card then shows the new offer)."""
  rid = request_id(params.get("OniqUpdateRequest")) + 1
  request = {"id": rid, "kind": kind, "pick": pick or ""}
  if commit:
    request["commit"] = commit
  params.put("OniqUpdateRequest", request, block=True)
  return rid


def check_blocker(disable_updates: bool, time_valid: bool, tr: Callable[[str], str] = _tr) -> str | None:
  """Why a tap cannot reach updated: it exits at start with DisableUpdates, and waits while the clock is invalid."""
  if disable_updates:
    return tr("Updates are turned off on this device")
  if not time_valid:
    return tr("Connect to the internet to check for updates")
  return None


def follow_request(pending: PendingRequest | None, updater_state: str, done: int | None = None,
                   taken: int | None = None) -> PendingRequest | None:
  """done: the last request a finished pass took; the pass that took this one acknowledges it, even if this screen never
  saw the busy state (it was away, or the pass ran between two polls). taken: the request a pass took
  (OniqUpdateTaken): from then on it ends when updated is idle, even if that pass was killed and never published."""
  if pending is None:
    return None
  if done is not None and done >= pending.id > 0:
    return None
  if isinstance(taken, int) and taken >= pending.id > 0 and not pending.responded:
    pending = replace(pending, responded=True)
  if updater_state in BUSY_STATES:
    return replace(pending, responded=True) if pending.id == 0 else pending
  return None if pending.responded else pending  # back to idle after working: done


def installed_build_text(params) -> str:
  branch = params.get("GitBranch") or ""
  channel = channel_name(branch)
  branch_text = f"{channel} ({branch})" if channel.casefold() != branch.casefold() else channel  # not "Release (release)"
  commit = (params.get("GitCommit") or "")[:7]
  try:
    timestamp = int((params.get("GitCommitDate") or "").strip("'").split()[0])
    date = datetime.datetime.fromtimestamp(timestamp).strftime("%Y/%m/%d")
  except (IndexError, ValueError, OverflowError, OSError):
    date = ""
  return " | ".join(part for part in (branch_text, commit, date) if part)


def update_view(s: UpdateSnapshot, current_version: str | None, tr: Callable[[str], str] = _tr,
                pending: PendingRequest | None = None, now: float = 0.0) -> UpdateView:
  current = current_version or "-"

  def arrow(version: str | None) -> str:
    return tr("{} -> {}").format(current, version) if version and not same_version(version, current) else current

  # What a reboot installs: the finalized build. The remote info describes it only when the remote is that build.
  if s.ready_version:
    ready_version, ready_notes = s.ready_version, s.ready_notes
  elif not s.fetch_available:
    ready_version, ready_notes = s.new_version, s.new_notes
  else:
    ready_version, ready_notes = None, ()

  if s.update_ready:  # what is staged still installs, whatever the last check did
    extra = []
    if s.fetch_available:
      extra.append(tr("Newer version available - {}").format(s.new_version) if s.new_version else tr("Newer version available"))
    if s.failed:
      extra.append(tr("Couldn't check for updates"))
    release_notes = ready_notes[:MAX_NOTES - len(extra)]
    notes = (*release_notes, *extra)
    staged_notes = bool(s.ready_version)
    status, summary = tr("Update ready - reboot to apply"), tr("Update ready")
    view = UpdateView(status, summary, arrow(ready_version), notes, True, s.fetch_available, True,
                      (s.new_version or "") if s.fetch_available else "", ready_version or "", shows_staged_build=True,
                      staged_note_count=min(MAX_NOTES, len(ready_notes)) if staged_notes else 0,
                      shown_staged_note_count=len(release_notes) if staged_notes else 0, target_commit=s.ready_commit[:7],
                      newer_commit=s.new_commit[:7] if s.fetch_available else "")
  elif s.channel_missing:  # no channel branch, or its commit is not an ONIQPILOT release: nothing to download, no 받기
    text = tr("No update to download")
    view = UpdateView(text, text, current, (), True, False, False)
  elif s.failed:  # before 「새 버전 있음」: updated keeps the last branches it saw, so a failed check leaves that flag on
    text = tr("Couldn't check for updates")
    versions = arrow(s.new_version) if s.fetch_available else current
    view = UpdateView(text, text, versions, (s.error,) if s.error else (), True, s.fetch_available, False,
                      (s.new_version or "") if s.fetch_available else "", target_commit=s.new_commit[:7] if s.fetch_available else "")
  elif s.fetch_available:
    status = tr("New version available")
    for detail in (s.new_version, s.new_notes[0] if s.new_notes else None):
      if detail:
        status = tr("{} - {}").format(status, detail)
    view = UpdateView(status, tr("New version available"), arrow(s.new_version), s.new_notes[:MAX_NOTES], True, True, False,
                      s.new_version or "", target_commit=s.new_commit[:7])
  elif not s.checked:
    text = tr("Not checked yet")
    view = UpdateView(text, text, current, (), True, False, False)
  else:
    text = tr("Up to date")
    view = UpdateView(text, text, current, (), True, False, False)

  # The mark (the device entry's dot) is for a newer build: not for a remote that sorts before what runs (an old calendar
  # version after 1.0.1). 받기 still offers any other commit on the channel.
  newer_remote = s.fetch_available and not is_older(s.new_version, current_version)
  view = replace(view, installed_version=current, has_update=(newer_remote or s.update_ready) and not s.pending_pick,
                 fetch_commit=s.new_commit if view.can_fetch else "")
  busy = s.updater_state in BUSY_STATES
  waiting = pending is not None and not pending.responded and not busy
  if waiting and now - pending.since >= UPDATER_TIMEOUT:
    text = tr("The updater did not respond")
    if s.pending_pick:  # nothing for the old pick, nothing known for the new one
      return replace(view, status=text, summary=text, can_fetch=False, can_reboot=False)
    return replace(view, status=text, summary=text)
  if busy or waiting or s.pending_pick:
    fetch = (s.updater_state in ("downloading...", "finalizing update...")
             or (pending is not None and pending.kind == "fetch"))
    if fetch:
      text = tr("Preparing update...") if s.updater_state == "finalizing update..." else tr("Downloading...")
      # The completed-pass record may still describe a different commit. updated publishes this pass's remote
      # only after fetching, so there is no verified download target to display while it is in flight.
      return replace(view, status=text, summary=text, versions=current, notes=(), target_commit="", newer_commit="",
                     can_check=False, can_fetch=False, can_reboot=False, shows_staged_build=False, busy_status=text)
    text = tr("Checking...")
    return replace(view, status=text, summary=text, can_check=False, can_fetch=False, can_reboot=False, busy_status=text)
  return view


BADGE_AVAILABLE, BADGE_DOWNLOADING, BADGE_READY = "available", "downloading", "ready"
BADGE_LABELS = {BADGE_AVAILABLE: tr_noop("New version"), BADGE_DOWNLOADING: tr_noop("Downloading..."),
                BADGE_READY: tr_noop("Ready to install")}


def home_badge(s: UpdateSnapshot) -> str | None:
  """The home screen's mark beside the network icon, from the same snapshot as the update card: a build staged to install
  (only 재부팅해서 적용 is left), a download in progress, or a newer build to download. Nothing while a new pick waits."""
  if s.pending_pick:
    return None
  if s.updater_state in ("downloading...", "finalizing update..."):
    return BADGE_DOWNLOADING
  if s.update_ready:
    return BADGE_READY
  if s.fetch_available:
    return BADGE_AVAILABLE
  return None


def channel_value(pick: str | None) -> str:
  """The channel row's value: the channel's name, or any other branch as is (shown, never rewritten)."""
  return channel_name(pick) or "-"


def signal_updater() -> None:
  """Wake system/updated after writing a request, the way the stock update button signals it."""
  threading.Thread(target=os.system, args=(f"pkill -{WAKE_SIGNAL} -f {UPDATER_MATCH}",), daemon=True).start()
