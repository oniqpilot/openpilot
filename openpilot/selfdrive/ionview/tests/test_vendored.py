"""ionview_bridge/ is a copy of ionview's bridge package made by sync_bridge.sh. Nobody edits it here: BRIDGE_SOURCE holds the
ionview commit it came from and a sha256 per file, and any difference fails."""
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
STAMP_LINE = re.compile(r"^([0-9a-f]{64})  (ionview_bridge/\S+)$")


def vendored_files(root: Path) -> set[str]:
  return {p.relative_to(root).as_posix() for p in (root / "ionview_bridge").rglob("*")
          if p.is_file() and "__pycache__" not in p.parts}


def differences(root: Path) -> list[str]:
  """What in root/ionview_bridge differs from root/BRIDGE_SOURCE."""
  lines = (root / "BRIDGE_SOURCE").read_text().splitlines()
  if not lines or not re.fullmatch(r"ionview [0-9a-f]{40}", lines[0]):
    return [f"BRIDGE_SOURCE line 1 is not 'ionview <sha>': {lines[:1]}"]
  stamped = {}
  for line in lines[1:]:
    m = STAMP_LINE.match(line)
    if m is None:
      return [f"unreadable BRIDGE_SOURCE line: {line!r}"]
    stamped[m.group(2)] = m.group(1)
  found = []
  on_disk = vendored_files(root)
  found += [f"{name}: not in BRIDGE_SOURCE" for name in sorted(on_disk - stamped.keys())]
  found += [f"{name}: missing" for name in sorted(stamped.keys() - on_disk)]
  for name in sorted(on_disk & stamped.keys()):
    if hashlib.sha256((root / name).read_bytes()).hexdigest() != stamped[name]:
      found.append(f"{name}: edited by hand (sha256 differs); re-run sync_bridge.sh instead")
  return found


def test_the_vendored_bridge_matches_its_stamp():
  assert len(vendored_files(HERE)) >= 10
  assert differences(HERE) == []


def test_the_vendored_package_is_the_whole_package_and_nothing_else():
  names = vendored_files(HERE)
  assert "ionview_bridge/server.py" in names and "ionview_bridge/live.py" in names
  assert not any("/tests/" in n or "/tools/" in n for n in names)


@pytest.fixture
def copy(tmp_path):
  for name in ("BRIDGE_SOURCE", "ionview_bridge"):
    src = HERE / name
    if src.is_dir():
      shutil.copytree(src, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    else:
      shutil.copy(src, tmp_path / name)
  assert differences(tmp_path) == []
  return tmp_path


def test_a_one_byte_edit_fails(copy):
  path = copy / "ionview_bridge" / "server.py"
  data = bytearray(path.read_bytes())
  data[100] ^= 0x01
  path.write_bytes(bytes(data))
  assert differences(copy) == ["ionview_bridge/server.py: edited by hand (sha256 differs); re-run sync_bridge.sh instead"]


def test_an_added_or_removed_file_fails(copy):
  (copy / "ionview_bridge" / "extra.py").write_text("")
  (copy / "ionview_bridge" / "zones.py").unlink()
  assert differences(copy) == ["ionview_bridge/extra.py: not in BRIDGE_SOURCE", "ionview_bridge/zones.py: missing"]


IONVIEW = Path(os.environ.get("IONVIEW_REPO", "/nonexistent"))


@pytest.mark.skipif(not (IONVIEW / ".git").exists(), reason="set IONVIEW_REPO to an ionview checkout")
def test_the_sync_script_reproduces_the_stamp_from_the_stamped_commit(tmp_path):
  """sync_bridge.sh into a scratch copy of this folder, from the commit BRIDGE_SOURCE names: byte-identical.

  It reads a private clone holding only that commit, fetched through git's own transport: other sessions work in the
  ionview checkout, and its working tree, refs and loose objects can change while this runs."""
  sha = (HERE / "BRIDGE_SOURCE").read_text().split()[1]
  clone = tmp_path / "ionview"
  subprocess.run(["git", "init", "-q", str(clone)], check=True, capture_output=True)
  fetched = subprocess.run(["git", "-C", str(clone), "fetch", "-q", "--depth", "1", IONVIEW.resolve().as_uri(), sha],
                           capture_output=True, text=True)
  assert fetched.returncode == 0, f"cannot fetch {sha} from IONVIEW_REPO: {fetched.stderr.strip()}"
  copy = tmp_path / "copy"
  copy.mkdir()
  shutil.copy(HERE / "sync_bridge.sh", copy / "sync_bridge.sh")
  synced = subprocess.run(["bash", str(copy / "sync_bridge.sh"), str(clone), sha], capture_output=True, text=True)
  assert synced.returncode == 0, synced.stderr
  assert (copy / "BRIDGE_SOURCE").read_text() == (HERE / "BRIDGE_SOURCE").read_text()
  assert differences(copy) == []
