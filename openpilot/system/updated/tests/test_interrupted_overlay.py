from pathlib import Path

import pytest

from openpilot.selfdrive.ionview import staged_record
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
  if interrupted:
    in_progress.touch()
  for key, path in {
    "BASEDIR": base, "STAGING_ROOT": staging, "FINALIZED": finalized,
    "OVERLAY_MERGED": staging / "merged", "OVERLAY_UPPER": staging / "upper",
    "OVERLAY_METADATA": staging / "metadata", "OVERLAY_INIT": canary,
  }.items():
    monkeypatch.setattr(updated, key, path if key == "OVERLAY_INIT" else str(path))
  monkeypatch.setattr(updated.os, "sync", lambda: None)
  monkeypatch.setattr(updated.os.path, "ismount", lambda _: True)
  commands = []
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: commands.append(cmd) or "")
  updated.init_overlay()
  if interrupted:
    assert commands[0][:3] == ["sudo", "umount", "-l"]
    assert not in_progress.exists()
    assert not marker.exists()
    assert not Path(finalized, staged_record.RECORD).exists()
  else:
    assert commands[0][0] == "find" and len(commands) == 1
    assert staged_record.installable(str(finalized), branch, head=lambda: commit)
