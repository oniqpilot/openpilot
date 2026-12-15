"""ionpilot's update rules (plan C4), the one pick and the request handshake (replan after gate r3).

No imports: system/updated, the manager and the launcher's install check (staged_record) all use it; params are
passed in.
"""

# IonpilotUpdateMode
AUTO = 0    # 자동으로 받아 두기: stock background fetch
MANUAL = 1  # 확인 후 받기: check and notify, fetch only when the user taps 받기


def auto_fetch_skip_reason(mode, metered: bool, no_auto_on_metered: bool) -> str | None:
  """Why updated must not fetch by itself on this pass, or None when it may. A user's fetch request overrides it.

  Only 1 means manual: carrot web can write any value, and anything else is the default.
  The stock 3-day forced fetch is gone: while a rule applies, only the user's tap downloads.
  """
  if mode == MANUAL:
    return "update mode is manual"
  if metered and no_auto_on_metered:
    return "connection metered"
  return None


def parked_auto_fetch(mode, network_unmetered: bool) -> bool:
  """Whether updated may run with the ignition on while the car is in Park, so a new build downloads in the garage:
  automatic mode on unmetered Wi-Fi or ethernet only, whatever IonpilotNoAutoOnMetered says. The manager stops updated
  as soon as the car leaves Park; installing still waits for the user's tap."""
  return mode != MANUAL and network_unmetered


CHANNEL_NAMES = {"release": "Release"}
CHANNEL_BRANCHES = tuple(CHANNEL_NAMES)
LEGACY_CHANNEL_BRANCHES = {"ionpilot": "release", "ionpilot-beta": "release", "ionpilot-staging": "release"}


def migrate_target(branch) -> str | None:
  """Normalize retired channel picks while leaving other Git branches available to the stock selector."""
  if not isinstance(branch, str) or not branch or branch == "HEAD":
    return None
  return LEGACY_CHANNEL_BRANCHES.get(branch, branch)


def channel_branch(choice) -> str | None:
  """The branch to write for a picked channel, or None for anything outside the allow-list."""
  return choice if isinstance(choice, str) and choice in CHANNEL_BRANCHES else None


# stock updated maps a tizi on release3 to its own release branch
DEVICE_BRANCHES = {("tizi", "release3"): "release-tizi"}


def resolve_pick(adopted, checked_out, device_type: str | None = None) -> str | None:
  """The branch updates follow, shared by system/updated, the launcher's install check and the update screen: the
  adopted pick (IonpilotTargetBranch), else the checked-out branch. None when nothing names a branch (detached HEAD)."""
  branch = migrate_target(adopted) or migrate_target(checked_out)
  return DEVICE_BRANCHES.get((device_type, branch), branch) if branch else None


# --- one slot, one copy. Every chooser writes the stock slot UpdaterTargetBranch (the ionpilot picker, the stock
# selector, carrot web), so the last write wins. The slot is cleared at every manager start (stock), so its last value
# is kept in IonpilotTargetBranch. updated never writes the slot.


def adopt_target(params) -> bool:
  """Copy a non-empty slot that differs into the adopted pick. Called by updated at every pass start and by the manager
  loop; idempotent, so the two callers converge (a stale copy is corrected by the next call). True if it changed."""
  slot = migrate_target(params.get("UpdaterTargetBranch"))
  if slot is None or slot == params.get("IonpilotTargetBranch"):
    return False
  params.put("IonpilotTargetBranch", slot)
  return True


def reseed_target(params) -> None:
  """manager_init, right after the stock clear: the slot shows the adopted pick again (the stock and carrot rows)."""
  adopted = params.get("IonpilotTargetBranch")
  branch = migrate_target(adopted)
  if branch is not None:
    if branch != adopted:
      params.put("IonpilotTargetBranch", branch)
    params.put("UpdaterTargetBranch", branch)


# --- the request handshake. The update screen writes IonpilotUpdateRequest {id, kind, pick}, then wakes updated with
# SIGUSR1; updated acknowledges by publishing the id in IonpilotUpdaterPass.done. What a pass does comes from these
# records, never from when a signal arrived.
CHECK, FETCH = "check", "fetch"


def request_id(raw) -> int:
  rid = raw.get("id") if isinstance(raw, dict) else None
  return rid if isinstance(rid, int) and not isinstance(rid, bool) and rid > 0 else 0


def new_request(raw, last_done: int) -> dict | None:
  """The screen's request if it is whole and not handled yet."""
  rid = request_id(raw)
  if rid <= last_done or raw.get("kind") not in (CHECK, FETCH) or not isinstance(raw.get("pick"), str):
    return None
  return {"id": rid, "kind": raw["kind"], "pick": raw["pick"]}


def _positive(value) -> int:
  return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def seed_done(last_pass, taken) -> int:
  """updated's starting point: a request is consumed when a pass takes it (IonpilotUpdateTaken, written before the pass
  checks), not when the pass ends. So a tap made while updated restarted is served, and one a killed pass had taken is
  not replayed (the card offers 받기 again). Both params are cleared at every manager start."""
  return max(_positive(last_pass.get("done") if isinstance(last_pass, dict) else None), _positive(taken))


def pass_kind(request: dict | None, stock: str | None, pick: str, adopted, checked) -> str | None:
  """What this pass does: FETCH downloads whatever the rules, CHECK never downloads, None follows the automatic rules.
  request: new_request(); stock: the stock signal (SIGUSR1 = CHECK, SIGHUP = FETCH); checked: IonpilotCheckedPick.
  A fetch must name this pass's pick (the offer the user saw); an adopted pick never checked yet is checked first."""
  if (request and request["kind"] == FETCH and request["pick"] == pick) or stock == FETCH:
    return FETCH
  if request or stock == CHECK or (isinstance(adopted, str) and adopted and pick != checked):
    return CHECK
  return None


def pick_moved(params, adopted_at_start) -> bool:
  """The pick changed since the pass started: adopted since, or written and not adopted yet."""
  adopted = params.get("IonpilotTargetBranch")
  slot = migrate_target(params.get("UpdaterTargetBranch"))
  return adopted != adopted_at_start or (slot is not None and slot != migrate_target(adopted))
