"""One slot, one copy (replan after gate r3).

Every chooser writes the stock slot UpdaterTargetBranch: the ionpilot picker, the stock big-UI selector, carrot web.
adopt_target() copies a non-empty slot that differs into IonpilotTargetBranch (persistent); updated calls it at every
pass start and the manager loop calls it about once a second, so the last write wins and survives a reboot.
manager_init clears the slot (stock) and re-seeds it from the copy. updated never writes the slot.
"""
import ast
import inspect
import textwrap
from pathlib import Path

import pytest

from openpilot.common.params import Params, ParamKeyFlag
from openpilot.selfdrive.ionview import staged_record
from openpilot.selfdrive.ionview.update_policy import adopt_target, reseed_target

SLOT, ADOPTED = "UpdaterTargetBranch", "IonpilotTargetBranch"
REPO = Path(__file__).resolve().parents[4]


def boot(params: Params) -> None:
  """What manager_init does to these keys: the stock clear, then the re-seed."""
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  reseed_target(params)


def test_stock_selector_pick_after_ionpilot_pick_wins():
  """Gate r3 finding 4: a saved ionpilot pick no longer outranks a later stock selection."""
  params = Params()
  params.put(SLOT, "release")       # the ionpilot picker
  adopt_target(params)
  params.put(SLOT, "master")         # then the stock Software selector
  assert adopt_target(params) is True
  assert params.get(ADOPTED) == "master"


def test_carrot_web_pick_wins_and_persists_across_boot():
  params = Params()
  params.put(SLOT, "agnos-stock-test")  # /api/param_set, no signal
  adopt_target(params)
  boot(params)
  assert params.get(ADOPTED) == "agnos-stock-test"
  assert params.get(SLOT) == "agnos-stock-test", "re-seeded for the stock and carrot displays"


@pytest.mark.parametrize("writes", [
  ["release", "master", "agnos-stock-test"],
  ["master", "release", "release"],
  ["agnos-stock-test", "master", "agnos-stock-test"],
])
def test_latest_of_three_writers_wins(writes):
  params = Params()
  for branch in writes:
    params.put(SLOT, branch)
    adopt_target(params)
  assert params.get(ADOPTED) == writes[-1]


def test_writes_between_two_adoptions_leave_the_last_one():
  params = Params()
  params.put(SLOT, "release")
  adopt_target(params)
  params.put(SLOT, "agnos-stock-test")
  params.put(SLOT, "release")       # back again before the next adoption
  assert adopt_target(params) is False
  assert params.get(ADOPTED) == "release"


@pytest.mark.parametrize("slot", [None, ""])
def test_an_empty_slot_is_not_a_choice(slot):
  params = Params()
  params.put(ADOPTED, "agnos-stock-test")
  if slot is not None:
    params.put(SLOT, slot)
  assert adopt_target(params) is False
  assert params.get(ADOPTED) == "agnos-stock-test"


def test_adoption_runs_onroad_without_updated():
  """The manager loop adopts, whatever runs: carrot web works onroad, when updated is stopped."""
  from openpilot.system.manager import manager
  loop = ast.parse(textwrap.dedent(inspect.getsource(manager.manager_thread)))
  whiles = [node for node in ast.walk(loop) if isinstance(node, ast.While)]
  assert whiles, "manager_thread has its main loop"
  direct = [st.value.func.id for st in whiles[0].body
            if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and isinstance(st.value.func, ast.Name)]
  assert "adopt_target" in direct, "every loop, not behind started / ignition"


def test_interleaved_stale_adoption_converges():
  """updated and the manager both adopt; one that read the slot before a newer write is corrected by the next run."""
  params = Params()
  params.put(SLOT, "release")
  stale = params.get(SLOT)           # the manager read the slot ...
  params.put(SLOT, "agnos-stock-test")
  adopt_target(params)               # ... updated adopted the newer write ...
  params.put(ADOPTED, stale)         # ... and the manager's write landed last
  assert adopt_target(params) is True
  assert params.get(ADOPTED) == "agnos-stock-test"


def test_manager_init_reseeds_slot_from_adopted():
  from openpilot.system.manager import manager
  body = ast.parse(textwrap.dedent(inspect.getsource(manager.manager_init))).body[0].body
  lines = [ast.dump(stmt) for stmt in body]
  clear = next(i for i, line in enumerate(lines) if "CLEAR_ON_MANAGER_START" in line)
  reseed = next(i for i, line in enumerate(lines) if "reseed_target" in line)
  assert reseed == clear + 1, "right after the stock clear, before any process starts"
  params = Params()
  params.put(ADOPTED, "master")
  params.put(SLOT, "something-else")
  boot(params)
  assert params.get(SLOT) == "master"
  params.remove(ADOPTED)
  boot(params)
  assert params.get(SLOT) is None, "never picked: the slot stays empty (the stock row is blank until a pick)"


def test_launcher_ignores_a_leftover_slot_from_another_fork(tmp_path, monkeypatch):
  """Another fork's updated wrote its own branch into the slot on every pass; at the next boot that file is still there."""
  params_d = tmp_path / "params"
  params_d.mkdir()
  (params_d / SLOT).write_text("carrot-wip")
  monkeypatch.setattr(staged_record, "git_out", lambda repo, *args: "release")
  monkeypatch.setattr(staged_record, "device_type", lambda: "mici")
  assert staged_record.launcher_pick(str(tmp_path), str(params_d)) == "release"
  (params_d / ADOPTED).write_text("agnos-stock-test")
  assert staged_record.launcher_pick(str(tmp_path), str(params_d)) == "agnos-stock-test"


def test_default_reset_keeps_update_state():
  """carrot web's 「설정 초기화」 resets schema params that have a default; the update state is not among them."""
  from openpilot.selfdrive.carrot.server.features.system import _is_carrot_default_reset_param
  from openpilot.selfdrive.carrot.server.services.settings import get_settings_cached
  _, _, by_name, _ = get_settings_cached()
  for key in (SLOT, ADOPTED, "IonpilotCheckedPick", "IonpilotUpdateRequest", "IonpilotUpdaterPass"):
    assert not _is_carrot_default_reset_param(key, by_name.get(key)), key


@pytest.mark.parametrize("legacy", ["ionpilot", "ionpilot-beta", "ionpilot-staging"])
def test_retired_channels_migrate_at_boot_and_when_adopted(legacy):
  params = Params()
  params.put(ADOPTED, legacy)
  boot(params)
  assert (params.get(ADOPTED), params.get(SLOT)) == ("release", "release")

  params.put(ADOPTED, "master")
  params.put(SLOT, legacy)
  assert adopt_target(params)
  assert params.get(ADOPTED) == "release"
  assert not adopt_target(params)
  boot(params)
  assert params.get(SLOT) == "release"
