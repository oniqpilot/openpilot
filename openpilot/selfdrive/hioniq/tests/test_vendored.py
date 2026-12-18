"""hioniq_bridge/ is a copy of hioniq's bridge package made by sync_bridge.sh. Nobody edits it here: BRIDGE_SOURCE holds the
hioniq commit it came from and a sha256 per file, and any difference fails."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
STAMP_LINE = re.compile(r"^([0-9a-f]{64})  (hioniq_bridge/\S+)$")


def vendored_files(root: Path) -> set[str]:
  return {p.relative_to(root).as_posix() for p in (root / "hioniq_bridge").rglob("*")
          if p.is_file() and "__pycache__" not in p.parts}


def differences(root: Path) -> list[str]:
  """What in root/hioniq_bridge differs from root/BRIDGE_SOURCE."""
  lines = (root / "BRIDGE_SOURCE").read_text().splitlines()
  if not lines or not re.fullmatch(r"hioniq [0-9a-f]{40}", lines[0]):
    return [f"BRIDGE_SOURCE line 1 is not 'hioniq <sha>': {lines[:1]}"]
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


HIONIQ = Path(os.environ.get("HIONIQ_REPO", "/nonexistent"))


class TestVendored(unittest.TestCase):
  def test_the_vendored_bridge_matches_its_stamp(self):
    self.assertGreaterEqual(len(vendored_files(HERE)), 10)
    self.assertEqual(differences(HERE), [])

  def test_the_vendored_package_is_the_whole_package_and_nothing_else(self):
    names = vendored_files(HERE)
    self.assertTrue("hioniq_bridge/server.py" in names and "hioniq_bridge/live.py" in names)
    self.assertFalse(any("/tests/" in n or "/tools/" in n for n in names))

  def copy(self) -> Path:
    tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
    for name in ("BRIDGE_SOURCE", "hioniq_bridge"):
      src = HERE / name
      if src.is_dir():
        shutil.copytree(src, tmp / name, ignore=shutil.ignore_patterns("__pycache__"))
      else:
        shutil.copy(src, tmp / name)
    self.assertEqual(differences(tmp), [])
    return tmp

  def test_a_one_byte_edit_fails(self):
    copy = self.copy()
    path = copy / "hioniq_bridge" / "server.py"
    data = bytearray(path.read_bytes())
    data[100] ^= 0x01
    path.write_bytes(bytes(data))
    self.assertEqual(differences(copy), ["hioniq_bridge/server.py: edited by hand (sha256 differs); re-run sync_bridge.sh instead"])

  def test_an_added_or_removed_file_fails(self):
    copy = self.copy()
    (copy / "hioniq_bridge" / "extra.py").write_text("")
    (copy / "hioniq_bridge" / "zones.py").unlink()
    self.assertEqual(differences(copy), ["hioniq_bridge/extra.py: not in BRIDGE_SOURCE", "hioniq_bridge/zones.py: missing"])

  @unittest.skipUnless((HIONIQ / ".git").exists(), "set HIONIQ_REPO to an hioniq checkout")
  def test_the_sync_script_reproduces_the_stamp_from_the_stamped_commit(self):
    """sync_bridge.sh into a scratch copy of this folder, from the commit BRIDGE_SOURCE names: byte-identical. It reads a
    private clone holding only that commit: other sessions work in the hioniq checkout."""
    tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
    sha = (HERE / "BRIDGE_SOURCE").read_text().split()[1]
    clone = tmp / "hioniq"
    subprocess.run(["git", "init", "-q", str(clone)], check=True, capture_output=True)
    fetched = subprocess.run(["git", "-C", str(clone), "fetch", "-q", "--depth", "1", HIONIQ.resolve().as_uri(), sha],
                             capture_output=True, text=True)
    self.assertEqual(fetched.returncode, 0, f"cannot fetch {sha} from HIONIQ_REPO: {fetched.stderr.strip()}")
    copy = tmp / "copy"
    copy.mkdir()
    shutil.copy(HERE / "sync_bridge.sh", copy / "sync_bridge.sh")
    synced = subprocess.run(["bash", str(copy / "sync_bridge.sh"), str(clone), sha], capture_output=True, text=True)
    self.assertEqual(synced.returncode, 0, synced.stderr)
    self.assertEqual((copy / "BRIDGE_SOURCE").read_text(), (HERE / "BRIDGE_SOURCE").read_text())
    self.assertEqual(differences(copy), [])


if __name__ == "__main__":
  unittest.main()
