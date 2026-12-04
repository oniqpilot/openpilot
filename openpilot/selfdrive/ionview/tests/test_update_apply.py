"""When the device asks to install the staged update (Item 7): not-ready -> ready -> prompted -> applying, as a table."""
import itertools

import pytest

from openpilot.selfdrive.ionview import update_apply
from openpilot.selfdrive.ionview.update_apply import APPLY_MINUTES, ApplyState, Phase, Staged, choose_later, confirm, estimate, phase

B1 = Staged("ionpilot", "b" * 40, "2026.12.1")
B2 = Staged("ionpilot", "c" * 40, "2026.12.2")       # a newer build staged on the same branch
B1_BETA = Staged("ionpilot-beta", "b" * 40, "2026.12.1")  # the same commit staged for another pick

LATER_B1 = ApplyState(later=B1.key)
APPLYING = ApplyState(applying=True)


@pytest.mark.parametrize("state,staged,offroad,expected", [
  (ApplyState(), None, True, Phase.NOT_READY),
  (ApplyState(), None, False, Phase.NOT_READY),
  (ApplyState(), B1, False, Phase.READY),           # onroad: the notice only, never the question
  (ApplyState(), B1, True, Phase.PROMPTED),
  (LATER_B1, B1, True, Phase.READY),                # 「나중에」 for this build: not asked again
  (LATER_B1, B1, False, Phase.READY),
  (LATER_B1, B2, True, Phase.PROMPTED),             # a new staged commit asks again
  (LATER_B1, B1_BETA, True, Phase.PROMPTED),        # same commit for another pick is another staged build
  (LATER_B1, None, True, Phase.NOT_READY),
  (APPLYING, B1, True, Phase.APPLYING),
  (APPLYING, None, False, Phase.APPLYING),          # confirmed: the reboot is under way, whatever happens next
])
def test_phase_table(state, staged, offroad, expected):
  assert phase(state, staged, offroad) == expected


def test_nothing_but_a_confirm_applies():
  """No input reaches applying by itself: no auto-reboot, whatever is staged, on- or offroad, chosen later or not."""
  for staged, offroad, later in itertools.product((None, B1, B2), (True, False), (None, B1.key, B2.key)):
    state = choose_later(ApplyState(later=later), staged)
    assert phase(state, staged, offroad) != Phase.APPLYING
    assert not state.applying


@pytest.mark.parametrize("staged_now,offroad,applies", [
  (B1, True, True),
  (B1, False, False),   # never onroad
  (None, True, False),  # the launcher's check failed on the tap (updated restarted): no reboot into nothing
  (None, False, False),
])
def test_confirm_applies_only_offroad_with_a_fresh_ready_build(staged_now, offroad, applies):
  state = confirm(ApplyState(), staged_now, offroad)
  assert state.applying is applies
  assert (phase(state, staged_now, offroad) == Phase.APPLYING) is applies


def test_confirm_after_later_still_applies():
  """「나중에」 keeps the notice and the settings card; confirming from there applies."""
  assert confirm(choose_later(ApplyState(), B1), B1, True).applying


def test_later_records_this_staged_build_only():
  state = choose_later(ApplyState(), B1)
  assert state.later == B1.key
  assert choose_later(ApplyState(), None) == ApplyState(), "nothing staged: nothing to postpone"
  assert choose_later(APPLYING, B1) == APPLYING


def test_later_survives_the_build_going_and_coming_back():
  """updated invalidates the staged build at every start (each park) and re-stages the same commit minutes later."""
  state = choose_later(ApplyState(), B1)
  assert phase(state, None, True) == Phase.NOT_READY
  assert phase(state, B1, True) == Phase.READY, "the same build again: still postponed"
  assert phase(state, B2, True) == Phase.PROMPTED


def test_next_boot_asks_again():
  """「나중에」 lives in the UI process only: a new boot starts from ApplyState()."""
  choose_later(ApplyState(), B1)
  assert phase(ApplyState(), B1, True) == Phase.PROMPTED


def test_the_estimate_comes_from_one_constant():
  """Boot only for a prebuilt build, boot + the on-device build otherwise (measured on the comma four later)."""
  assert set(APPLY_MINUTES) == {False, True}
  for needs_build in (False, True):
    lo, hi = APPLY_MINUTES[needs_build]
    assert 0 < lo < hi
    assert estimate(Staged("ionpilot", "b" * 40, needs_build=needs_build)) == (lo, hi)
  assert APPLY_MINUTES[True][0] > APPLY_MINUTES[False][1], "a build takes longer than a boot"
  assert Staged("ionpilot", "b" * 40).needs_build, "unknown means a build: the longer estimate"


def test_the_module_is_pure():
  """No params, files or UI: the screen, the notice and the prompt pass everything in."""
  source = update_apply.__file__
  with open(source) as f:
    imports = [line for line in f if line.startswith(("import ", "from "))]
  assert all(("dataclasses" in line or "enum" in line or "__future__" in line) for line in imports), imports
