"""launch_chffrplus.sh's install step, run for real in a sandbox: a fake installed tree and a staged tree, each with a
manager.py that only records which tree started.

The copy under test differs from the real launcher in its absolute /data paths only (/data/safe_staging and
/data/pythonpath point into the sandbox); the sandbox's launch_env.sh sets STAGING_ROOT the same way. `sleep` (the
launcher's final keep-alive loop) ends the run, and `timeout`/`tmux` are stubs (macOS has neither).
"""
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.staged_record import APPROVAL, MARKER, approve, write_record
from openpilot.oniq.update.tests.fakes import make_repo

ROOT = Path(__file__).resolve().parents[4]
CORE = ("openpilot/__init__.py", "openpilot/oniq/__init__.py", "openpilot/oniq/update/__init__.py",
        "openpilot/oniq/update/policy.py", "openpilot/oniq/update/staged_record.py", "openpilot/oniq/update/versions.py")


def executable(path: Path, text: str) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(text)
  path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def tree(path: Path, tag: str, staging: Path) -> None:
  """An openpilot tree: the launcher, its env, the oniq install check and a manager that records `tag`."""
  launcher = (ROOT / "launch_chffrplus.sh").read_text()
  launcher = launcher.replace("/data/safe_staging", "${STAGING_ROOT}").replace("/data/pythonpath", "${STAGING_ROOT}/pythonpath")
  executable(path / "launch_chffrplus.sh", launcher)
  (path / "launch_env.sh").write_text(f'export STAGING_ROOT="{staging}"\n')
  for rel in CORE:
    (path / rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / rel, path / rel)
  (path / "prebuilt").touch()
  executable(path / "openpilot/system/manager/manager.py", f'#!/bin/sh\necho {tag} >> "{staging}/started"\n')


def stubs(bin_dir: Path) -> Path:
  executable(bin_dir / "sleep", "#!/bin/sh\nkill -TERM $PPID\n")
  executable(bin_dir / "timeout", '#!/bin/sh\nshift\nexec "$@"\n')
  executable(bin_dir / "tmux", "#!/bin/sh\nexit 0\n")
  executable(bin_dir / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
  return bin_dir


@pytest.fixture
def sandbox(tmp_path):
  staging = tmp_path / "staging"
  staging.mkdir()
  install = tmp_path / "openpilot"
  install.mkdir()
  make_repo(install, branch="installer-export")
  tree(install, "old", staging)
  old = 1_000_000_000
  for p in (install / ".git").rglob("*"):
    os.utime(p, (old, old))
  os.utime(install / ".git", (old, old))
  (install / ".overlay_init").touch()

  finalized = staging / "finalized"
  head = make_repo(finalized)
  tree(finalized, "new", staging)
  subprocess.run(["git", "-C", str(finalized), "add", "-A"], check=True)
  subprocess.run(["git", "-C", str(finalized), "commit", "-q", "-m", "tree"], check=True)
  head = subprocess.run(["git", "-C", str(finalized), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
  (finalized / MARKER).touch()
  write_record(str(finalized), ONIQ_CHANNEL, head, "1.0.2", [])

  return {"install": install, "staging": staging, "finalized": finalized, "head": head, "bin": stubs(tmp_path / "bin")}


def launch(box) -> tuple[list[str], str]:
  env = {"PATH": f"{box['bin']}:/usr/bin:/bin", "HOME": str(box["staging"])}
  out = subprocess.run(["bash", str(box["install"] / "launch_chffrplus.sh")], env=env, capture_output=True, text=True,
                       timeout=60, cwd=box["install"])
  started = (box["staging"] / "started").read_text().split() if (box["staging"] / "started").exists() else []
  return started, out.stdout + out.stderr


def test_approved_build_installs(sandbox):
  approve(str(sandbox["finalized"]), ONIQ_CHANNEL, sandbox["head"])
  started, log = launch(sandbox)
  assert started == ["new"], log
  assert (sandbox["staging"] / "old_openpilot" / "prebuilt").exists()
  assert not (sandbox["install"] / APPROVAL).exists()  # consumed with the swap


def test_unapproved_build_stays_staged(sandbox):
  started, log = launch(sandbox)
  assert started == ["old"], log
  assert "not approved" in log
  assert (sandbox["finalized"] / MARKER).exists()


def test_approval_for_another_build_does_not_install(sandbox):
  approve(str(sandbox["finalized"]), ONIQ_CHANNEL, "e" * 40)
  assert launch(sandbox)[0] == ["old"]


def test_corrupt_record_keeps_the_installed_tree(sandbox):
  approve(str(sandbox["finalized"]), ONIQ_CHANNEL, sandbox["head"])
  (sandbox["finalized"] / ".oniq_staged.json").write_bytes(b"\x00{not json")
  assert launch(sandbox)[0] == ["old"]


@pytest.mark.parametrize("python3", ["#!/bin/sh\nexit 127\n",                  # not installed
                                     "#!/bin/sh\nkill -SEGV $$\n",             # crashes
                                     "#!/bin/sh\necho Traceback >&2\nexit 1\n"])
def test_a_broken_python_keeps_the_installed_tree(sandbox, python3):
  approve(str(sandbox["finalized"]), ONIQ_CHANNEL, sandbox["head"])
  executable(sandbox["bin"] / "python3", python3)
  assert launch(sandbox)[0] == ["old"]
  assert (sandbox["finalized"] / APPROVAL).exists()  # nothing consumed: a working boot can still install it


def test_existing_backup_blocks_the_swap_without_consuming_the_approval(sandbox):
  approve(str(sandbox["finalized"]), ONIQ_CHANNEL, sandbox["head"])
  (sandbox["staging"] / "old_openpilot").mkdir()
  started, log = launch(sandbox)
  assert started == ["old"] and "backup found" in log
  assert (sandbox["finalized"] / APPROVAL).exists()


def test_a_carrot_lineage_build_never_installs(sandbox):
  """The 12.16 line on the channel branch, approved: its calendar version is not ours, so it never installs."""
  finalized = sandbox["finalized"]
  write_record(str(finalized), ONIQ_CHANNEL, sandbox["head"], "2026.12.16", [])
  approve(str(finalized), ONIQ_CHANNEL, sandbox["head"])
  assert launch(sandbox)[0] == ["old"]
