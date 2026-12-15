from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.hioniq import staged_record
from openpilot.system.updated import updated


@pytest.mark.parametrize("interrupted", [False, True])
def test_restart_rebuilds_interrupted_overlay_and_keeps_completed_stage(tmp_path, monkeypatch, interrupted):
  base = tmp_path / "base"
  base.mkdir()
  staging = tmp_path / "staging"
  staging.mkdir()
  canary = base / ".overlay_init"
  canary.touch()
  finalized = staging / "finalized"
  finalized.mkdir()
  marker = finalized / staged_record.MARKER
  marker.touch()
  branch, commit = "ionpilot", "a" * 40
  staged_record.write_record(str(finalized), branch, commit, "2026.12.1", [])
  in_progress = staging / ".fetch_in_progress"
  for key, path in {
    "BASEDIR": base, "STAGING_ROOT": staging, "FINALIZED": finalized,
    "OVERLAY_MERGED": staging / "merged", "OVERLAY_UPPER": staging / "upper",
    "OVERLAY_METADATA": staging / "metadata", "OVERLAY_INIT": canary,
  }.items():
    monkeypatch.setattr(updated, key, path if key == "OVERLAY_INIT" else str(path))
  monkeypatch.setattr(updated.os, "sync", lambda: None)
  monkeypatch.setattr(updated.os.path, "ismount", lambda _: True)
  commands = []
  merged = staging / "merged"
  merged.mkdir()
  lock = merged / "fetch.lock"

  def run(cmd, cwd=None):
    commands.append(cmd)
    if cmd[:2] == ["git", "fetch"]:
      assert cwd == str(merged)
      lock.touch()
      raise KeyboardInterrupt
    return ""

  monkeypatch.setattr(updated, "run", run)
  if interrupted:
    monkeypatch.setattr(updated, "setup_git_options", lambda _: None)
    updater = updated.Updater()
    monkeypatch.setattr(updater, "resolve_now", lambda: branch)
    with pytest.raises(KeyboardInterrupt):
      updater.fetch_update()
    assert in_progress.exists() and lock.exists()
    assert not marker.exists()
    commands.clear()

  updated.init_overlay()
  if interrupted:
    assert commands[0][:3] == ["sudo", "umount", "-l"]
    assert not in_progress.exists() and not lock.exists()
    assert not marker.exists()
    assert not Path(finalized, staged_record.RECORD).exists()
  else:
    assert commands[0][0] == "find" and len(commands) == 1
    assert staged_record.installable(str(finalized), branch, head=lambda: commit)


def test_interrupted_agnos_flash_clears_update_alert(monkeypatch):
  from openpilot.system.hardware.tici import agnos
  from openpilot.cereal import messaging
  from types import SimpleNamespace

  params = Params()
  alert = "Offroad_NeosUpdate"
  assert params.get(alert) is None
  monkeypatch.setattr(updated.HARDWARE, "get_os_version", lambda: "old")
  monkeypatch.setattr(updated, "run", lambda *_: "new\nagnos.json")
  monkeypatch.setattr(updated, "set_consistent_flag", lambda _: None)
  monkeypatch.setattr(agnos, "get_target_slot_number", lambda: 1)
  monkeypatch.setattr(messaging, "SubMaster", lambda _: SimpleNamespace(update=lambda timeout: None))
  monkeypatch.setattr(updated, "agnos_installation_allowed", lambda *_: True)

  def interrupt_flash(manifest, slot, _logger):
    assert manifest == f"{updated.OVERLAY_MERGED}/agnos.json" and slot == 1
    assert params.get(alert) is not None
    raise KeyboardInterrupt

  monkeypatch.setattr(agnos, "flash_agnos_update", interrupt_flash)
  with pytest.raises(KeyboardInterrupt):
    updated.handle_agnos_update()
  assert params.get(alert) is None


def test_an_automatic_download_unmarks_itself_before_the_local_finalize(tmp_path, monkeypatch):
  """IonpilotAutoFetch covers the network transfers only: during the local finalize the update screen keeps updated
  alive again, so leaving Park or losing Wi-Fi then does not throw away a finished download."""
  params = Params()
  merged = tmp_path / "merged"
  merged.mkdir()
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(merged))
  monkeypatch.setattr(updated, "set_consistent_flag", lambda _: None)
  monkeypatch.setattr(updated, "setup_git_options", lambda _: None)
  monkeypatch.setattr(updated, "AGNOS", True)
  seen = {}

  def run(cmd, cwd=None):
    if cmd[:2] == ["git", "fetch"]:
      seen["fetch"] = params.get_bool("IonpilotAutoFetch")
    if cmd[:3] == ["git", "submodule", "update"]:
      seen["submodules"] = params.get_bool("IonpilotAutoFetch")
    return ""
  monkeypatch.setattr(updated, "run", run)
  monkeypatch.setattr(updated, "handle_agnos_update", lambda: seen.setdefault("agnos", params.get_bool("IonpilotAutoFetch")))
  monkeypatch.setattr(updated, "finalize_update", lambda: seen.setdefault("finalize", params.get_bool("IonpilotAutoFetch")))
  updater = updated.Updater()
  monkeypatch.setattr(updater, "resolve_now", lambda: "release")
  monkeypatch.setattr(updater, "record_staged", lambda _: None)
  params.put_bool("IonpilotAutoFetch", True)
  updater.fetch_update()
  assert seen == {"fetch": True, "submodules": True, "agnos": True, "finalize": False}
