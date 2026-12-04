"""When the device asks to install the staged update (Item 7: the user picks the moment). Pure: the UI passes in what
it read, so the table is testable without params, files or a window.

  not-ready  nothing to install: no staged build the launcher would take, or it is what runs
  ready      a staged build (the update card's S: staged_record.installable() for the one sampled pick, and not the
             running commit) - the notice 「업데이트 준비됐어요」 shows
  prompted   ready, offroad, and the user has not chosen 「나중에」 for this staged build - 「지금 업데이트할까요?」
  applying   the user confirmed offroad and the launcher's check passed once more on the tap; the caller writes DoReboot
             (manager reboots, launch_chffrplus.sh swaps the build in and builds it)

Nothing here reboots by itself, applies onroad, or waits for ignition-off: only confirm() reaches applying.
「나중에」 is kept per UI process (about one boot), keyed by the staged build (branch, commit): updated invalidates the
staged build at each start (every park) and stages the same commit again, which must not ask again.
"""
from dataclasses import dataclass, replace
from enum import StrEnum


class Phase(StrEnum):
  NOT_READY = "not-ready"
  READY = "ready"
  PROMPTED = "prompted"
  APPLYING = "applying"


@dataclass(frozen=True)
class Staged:
  """The staged build the launcher would install at the next boot."""
  branch: str
  commit: str
  version: str | None = None
  needs_build: bool = True  # no `prebuilt` file in the staged tree: launch_chffrplus.sh runs build.py after the swap

  @property
  def key(self) -> tuple[str, str]:
    return (self.branch, self.commit)


@dataclass(frozen=True)
class ApplyState:
  later: tuple[str, str] | None = None  # the staged build the user chose 「나중에」 for
  applying: bool = False


def phase(state: ApplyState, staged: Staged | None, offroad: bool) -> Phase:
  if state.applying:
    return Phase.APPLYING
  if staged is None:
    return Phase.NOT_READY
  if offroad and state.later != staged.key:
    return Phase.PROMPTED
  return Phase.READY


def choose_later(state: ApplyState, staged: Staged | None) -> ApplyState:
  """「나중에」: not asked again for this staged build. The notice and the settings card stay."""
  if staged is None or state.applying:
    return state
  return replace(state, later=staged.key)


def confirm(state: ApplyState, staged_now: Staged | None, offroad: bool) -> ApplyState:
  """「지금 업데이트」 or 재부팅해서 적용. staged_now: the launcher's check run again for the tap, not a cached one."""
  if state.applying or not offroad or staged_now is None:
    return state
  return replace(state, applying=True)


# ESTIMATE, not measured: minutes from the tap until the device is usable again, keyed by Staged.needs_build.
# False: reboot and swap only. True: reboot, swap and the on-device build (SCons with the shared /data/scons_cache).
# Measure both on the comma four (boot, then a build after an update) and replace these numbers.
APPLY_MINUTES = {False: (1, 3), True: (10, 30)}


def estimate(staged: Staged) -> tuple[int, int]:
  return APPLY_MINUTES[staged.needs_build]
