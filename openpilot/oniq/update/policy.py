"""The update rules: the one channel, the update mode and the update screen's request handshake.

Ported from the 12.16 release line (selfdrive/hioniq/update_policy.py) with two changes the PM set (2026-12-18):
- one channel. Every pick resolves to ONIQ_CHANNEL: never the checked-out branch, never the stock slot
  UpdaterTargetBranch.
- manual is the default: only an explicit OniqUpdateAuto = 1 downloads by itself.

No imports beyond the standard library: system/updated, the manager and the launcher's install check (staged_record) all
use it.
"""
import re

# origin's (oniqpilot/openpilot) `release-1.0` branch, where every release is published. The updater fetches this branch
# and nothing else; while the remote lacks it, or its commit is not an ONIQPILOT release (no RELEASE.json, or a version
# that is not MAJOR.MINOR.PATCH), the screen says there is nothing to download. Releases up to 1.0.27 followed `release`,
# which holds the 12.16 line: they never see an update and need one install by hand.
ONIQ_CHANNEL = "release-1.0"
CHANNEL_NAMES = {ONIQ_CHANNEL: "Release"}
CHANNEL_BRANCHES = tuple(CHANNEL_NAMES)


def auto_download(raw) -> bool:
  """OniqUpdateAuto as read by params.get_bool: True only for an explicit on. Unset, unreadable or anything else is
  manual (check and show, download only on the user's 받기)."""
  return raw is True


def auto_fetch_skip_reason(auto: bool, metered: bool, no_auto_on_metered: bool) -> str | None:
  """Why updated must not download by itself on this pass, or None when it may. The user's 받기 overrides it."""
  if not auto_download(auto):
    return "update mode is manual"
  if metered and no_auto_on_metered:
    return "connection metered"
  return None


def parked_auto_fetch(auto: bool, network_unmetered: bool) -> bool:
  """Whether updated may run with the ignition on while the car is in Park, so a new build downloads in the garage:
  automatic mode on unmetered Wi-Fi or ethernet only. The manager stops updated as soon as the car leaves Park;
  installing still waits for the user's tap."""
  return auto_download(auto) and network_unmetered


def channel_branch(choice) -> str | None:
  """The branch for a picked channel, or None for anything outside the allow-list."""
  return choice if isinstance(choice, str) and choice in CHANNEL_BRANCHES else None


def resolve_pick(*_ignored) -> str:
  """The branch updates follow, shared by system/updated, the manager, the launcher's install check and the screen.
  Always ONIQ_CHANNEL: whatever is checked out or written into UpdaterTargetBranch, the updater never follows it."""
  return ONIQ_CHANNEL


def fetchable(branch) -> bool:
  """The last guard before git fetch: only the channel branch is ever downloaded."""
  return branch == ONIQ_CHANNEL


# --- the request handshake. The update screen writes OniqUpdateRequest {id, kind, pick}, then wakes updated with
# SIGUSR1; updated acknowledges by publishing the id in OniqUpdaterPass.done. What a pass does comes from these
# records, never from when a signal arrived.
CHECK, FETCH = "check", "fetch"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")


def request_id(raw) -> int:
  rid = raw.get("id") if isinstance(raw, dict) else None
  return rid if isinstance(rid, int) and not isinstance(rid, bool) and rid > 0 else 0


def new_request(raw, last_done: int) -> dict | None:
  """The screen's request if it is whole and not handled yet. A download names the commit the screen offered."""
  rid = request_id(raw)
  if rid <= last_done or raw.get("kind") not in (CHECK, FETCH) or not isinstance(raw.get("pick"), str):
    return None
  commit = raw.get("commit")
  return {"id": rid, "kind": raw["kind"], "pick": raw["pick"],
          "commit": commit if isinstance(commit, str) and FULL_COMMIT.fullmatch(commit) else None}


def _positive(value) -> int:
  return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def seed_done(last_pass, taken) -> int:
  """updated's starting point: a request is consumed when a pass takes it (OniqUpdateTaken, written before the pass
  checks), not when the pass ends. So a tap made while updated restarted is served, and one a killed pass had taken is
  not replayed (the card offers 받기 again). Both params are cleared at every manager start."""
  return max(_positive(last_pass.get("done") if isinstance(last_pass, dict) else None), _positive(taken))


def pass_kind(request: dict | None, stock: str | None, pick: str) -> str | None:
  """What this pass does: FETCH downloads whatever the rules, CHECK never downloads, None follows the automatic rules.
  request: new_request(); stock: the stock signal (SIGUSR1 = CHECK, SIGHUP = FETCH). A fetch must name this pass's
  pick and the commit the user saw (updated downloads only that commit)."""
  if (request and request["kind"] == FETCH and request["pick"] == pick and request["commit"]) or stock == FETCH:
    return FETCH
  if request or stock == CHECK:
    return CHECK
  return None
