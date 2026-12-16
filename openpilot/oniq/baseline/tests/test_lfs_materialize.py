import hashlib
import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from openpilot.oniq.baseline import lfs_materialize as lm


def git(root: Path, *args: str) -> str:
  return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


class FakeLfs:
  """Stock lfs.py's pointer parser, with downloads served from a dict (and failing for oids in `fail`)."""

  def __init__(self, objects: dict[str, bytes]):
    self.parse_pointer = lm.stock_lfs(lm.ROOT).parse_pointer
    self.objects = objects
    self.fail: set[str] = set()
    self.downloads: list[str] = []
    self.during: dict[str, Callable[[], None]] = {}  # oid -> what happens in the checkout while it downloads

  def download_http(self, oid: str, size: int, path: Path) -> None:
    self.downloads.append(oid)
    if oid in self.during:
      self.during[oid]()
    if oid in self.fail:
      raise OSError(f"download of {oid} failed")
    path.write_bytes(self.objects[oid])


def pointer(data: bytes) -> bytes:
  return f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(data).hexdigest()}\nsize {len(data)}\n".encode()


class TestMaterialize(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name) / "repo"
    self.store = Path(self.tmp.name) / "store"
    self.root.mkdir()
    self.data = {"a.bin": b"first object " * 10, "b.bin": b"second object " * 10}
    self.oid = {name: hashlib.sha256(d).hexdigest() for name, d in self.data.items()}
    git(self.root, "init", "-q")
    git(self.root, "config", "user.email", "t@t")
    git(self.root, "config", "user.name", "t")
    for name, d in self.data.items():  # pointers committed before the attribute, so no lfs filter ever runs
      (self.root / name).write_bytes(pointer(d))
    git(self.root, "add", ".")
    (self.root / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n")
    git(self.root, "add", ".gitattributes")
    git(self.root, "commit", "-q", "-m", "pointers")
    self.lfs = FakeLfs({self.oid[n]: d for n, d in self.data.items()})

  def skipped(self) -> set[str]:
    return {line[2:] for line in git(self.root, "ls-files", "-v").splitlines() if line.startswith("S ")}

  def test_fills_files_and_marks_them(self):
    done = lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual(sorted(done), ["a.bin", "b.bin"])
    for name, d in self.data.items():
      self.assertEqual((self.root / name).read_bytes(), d)
      self.assertEqual((self.store / self.oid[name]).read_bytes(), d)
    self.assertEqual(self.skipped(), {"a.bin", "b.bin"})
    self.assertEqual(git(self.root, "status", "--porcelain"), "")

  def test_skip_list(self):
    self.assertEqual(lm.materialize(self.root, self.store, {"b.bin"}, self.lfs), ["a.bin"])
    self.assertEqual((self.root / "b.bin").read_bytes(), pointer(self.data["b.bin"]))
    self.assertEqual(self.skipped(), {"a.bin"})

  def test_wrong_cached_bytes_of_the_right_size_are_refetched(self):
    self.store.mkdir()
    bad = b"x" * len(self.data["a.bin"])
    (self.store / self.oid["a.bin"]).write_bytes(bad)
    lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertIn(self.oid["a.bin"], self.lfs.downloads)
    self.assertEqual((self.root / "a.bin").read_bytes(), self.data["a.bin"])

  def test_bad_download_fails_before_any_file_changes(self):
    self.lfs.objects[self.oid["b.bin"]] = b"y" * len(self.data["b.bin"])
    with self.assertRaises(SystemExit):
      lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual((self.root / "a.bin").read_bytes(), pointer(self.data["a.bin"]))
    self.assertEqual(self.skipped(), set())

  def test_failed_download_then_retry_leaves_a_clean_checkout(self):
    self.lfs.fail = {self.oid["b.bin"]}
    with self.assertRaises(OSError):
      lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual(git(self.root, "status", "--porcelain"), "")  # nothing written yet
    self.lfs.fail = set()
    self.assertEqual(sorted(lm.materialize(self.root, self.store, set(), self.lfs)), ["a.bin", "b.bin"])
    self.assertEqual(self.skipped(), {"a.bin", "b.bin"})
    self.assertEqual(git(self.root, "status", "--porcelain"), "")

  def test_local_edit_is_never_overwritten_or_hidden(self):
    lm.materialize(self.root, self.store, {"a.bin"}, self.lfs)  # b.bin's object is now cached
    git(self.root, "update-index", "--no-skip-worktree", "--", "b.bin")
    edited = b"a local binary, not the object"
    (self.root / "b.bin").write_bytes(edited)
    kept: list[str] = []
    self.assertEqual(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept), ["a.bin"])
    self.assertEqual(kept, ["b.bin"])
    self.assertEqual((self.root / "b.bin").read_bytes(), edited)
    self.assertEqual(self.skipped(), {"a.bin"})
    self.assertIn("b.bin", git(self.root, "status", "--porcelain"))  # still visible to the person who edited it

  def test_missing_file_is_left_alone(self):
    (self.root / "b.bin").unlink()
    kept: list[str] = []
    self.assertEqual(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept), ["a.bin"])
    self.assertEqual(kept, ["b.bin"])
    self.assertFalse((self.root / "b.bin").exists())

  def test_edit_during_download_is_kept(self):
    edited = b"edited while the object was downloading"
    self.lfs.during[self.oid["a.bin"]] = lambda: (self.root / "a.bin").write_bytes(edited)
    kept: list[str] = []
    self.assertEqual(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept), ["b.bin"])
    self.assertEqual(kept, ["a.bin"])
    self.assertEqual((self.root / "a.bin").read_bytes(), edited)
    self.assertEqual(self.skipped(), {"b.bin"})

  def test_restored_pointer_during_download_is_filled(self):
    # a.bin was filled by an earlier run (unmarked), then put back to its pointer while b.bin downloads
    (self.root / "a.bin").write_bytes(self.data["a.bin"])
    self.lfs.during[self.oid["b.bin"]] = lambda: (self.root / "a.bin").write_bytes(pointer(self.data["a.bin"]))
    self.assertEqual(sorted(lm.materialize(self.root, self.store, set(), self.lfs)), ["a.bin", "b.bin"])
    self.assertEqual((self.root / "a.bin").read_bytes(), self.data["a.bin"])  # filled, never a hidden pointer
    self.assertEqual(self.skipped(), {"a.bin", "b.bin"})
    self.assertEqual(git(self.root, "status", "--porcelain"), "")

  def test_mode_is_kept(self):
    (self.root / "a.bin").chmod(0o755)
    lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual((self.root / "a.bin").stat().st_mode & 0o777, 0o755)

  def test_non_utf8_path(self):
    # an LFS path whose name is not UTF-8 (git keeps it; APFS cannot hold it, so the file is missing here)
    name = b"model-\xff.bin"
    data = b"third object"
    ptr = subprocess.run(["git", "-C", str(self.root), "hash-object", "-w", "--stdin"], input=pointer(data),
                         capture_output=True, check=True).stdout.decode().strip()
    subprocess.run([b"git", b"-C", bytes(self.root), b"update-index", b"--add", b"--cacheinfo", f"100644,{ptr},".encode() + name],
                   check=True, capture_output=True)
    self.lfs.objects[hashlib.sha256(data).hexdigest()] = data
    kept: list[str] = []
    self.assertEqual(sorted(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept)), ["a.bin", "b.bin"])
    self.assertEqual([os.fsencode(k) for k in kept], [name])

  def staging_files(self) -> list[str]:
    return sorted(p.name for p in self.root.iterdir() if p.name.startswith(".oniq-lfs-"))

  def test_unavailable_object_for_an_edited_file_does_not_stop_the_run(self):
    edited = b"a local binary"
    (self.root / "a.bin").write_bytes(edited)
    self.lfs.fail = {self.oid["a.bin"]}
    kept: list[str] = []
    self.assertEqual(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept), ["b.bin"])
    self.assertEqual(kept, ["a.bin"])
    self.assertNotIn(self.oid["a.bin"], self.lfs.downloads)  # a file that needs no object fetches none
    self.assertEqual((self.root / "a.bin").read_bytes(), edited)

  def test_existing_files_next_to_the_path_are_untouched(self):
    mine = self.root / ".a.bin.oniq-lfs"  # the old fixed staging name
    mine.write_bytes(b"someone's file")
    target = self.root / "target.txt"
    target.write_bytes(b"symlink target")
    (self.root / ".oniq-lfs-a.bin").symlink_to(target)
    lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual(mine.read_bytes(), b"someone's file")
    self.assertEqual(target.read_bytes(), b"symlink target")
    self.assertEqual((self.root / "a.bin").read_bytes(), self.data["a.bin"])
    self.assertEqual(self.staging_files(), [".oniq-lfs-a.bin"])  # only the symlink that was already there

  def test_longest_basename(self):
    name = "m" * 251 + ".bin"  # 255 bytes: the APFS / ext4 limit, so no suffix fits beside it
    data = b"long name object"
    (self.root / name).write_bytes(pointer(data))
    git(self.root, "add", "--", name)
    git(self.root, "commit", "-q", "-m", "long")
    self.lfs.objects[hashlib.sha256(data).hexdigest()] = data
    self.assertIn(name, lm.materialize(self.root, self.store, set(), self.lfs))
    self.assertEqual((self.root / name).read_bytes(), data)

  def during_staging(self, action: Callable[[], None]):
    real = lm._stage_copy

    def copy_then(obj, out):
      real(obj, out)
      if obj.name == self.oid["a.bin"]:
        action()
    return mock.patch.object(lm, "_stage_copy", copy_then)

  def test_delete_during_staging(self):
    kept: list[str] = []
    with self.during_staging(lambda: (self.root / "a.bin").unlink()):
      self.assertEqual(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept), ["b.bin"])
    self.assertEqual(kept, ["a.bin"])
    self.assertFalse((self.root / "a.bin").exists())
    self.assertEqual(self.staging_files(), [])
    self.assertEqual(self.skipped(), {"b.bin"})

  def test_edit_during_staging(self):
    edited = b"edited while the object was staged"
    kept: list[str] = []
    with self.during_staging(lambda: (self.root / "a.bin").write_bytes(edited)):
      self.assertEqual(lm.materialize(self.root, self.store, set(), self.lfs, kept=kept), ["b.bin"])
    self.assertEqual(kept, ["a.bin"])
    self.assertEqual((self.root / "a.bin").read_bytes(), edited)
    self.assertEqual(self.staging_files(), [])
    self.assertEqual(self.skipped(), {"b.bin"})

  def test_restored_pointer_whose_object_fails_fails_the_run(self):
    (self.root / "a.bin").write_bytes(b"a local binary")  # needs no object at the start
    self.lfs.during[self.oid["b.bin"]] = lambda: (self.root / "a.bin").write_bytes(pointer(self.data["a.bin"]))
    self.lfs.fail = {self.oid["a.bin"]}
    with self.assertRaises(OSError):  # never a clean exit with a.bin quietly left a pointer
      lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual((self.root / "a.bin").read_bytes(), pointer(self.data["a.bin"]))
    # a.bin comes first, so nothing was installed yet; had a later path failed, the earlier ones would be filled and
    # marked. Either way no filled file is left unmarked
    self.assertEqual((self.root / "b.bin").read_bytes(), pointer(self.data["b.bin"]))
    self.assertEqual(self.skipped(), set())
    self.assertEqual(git(self.root, "status", "--porcelain"), "")

  def test_copy_error_cleans_up(self):
    def broken(obj, out):
      out.write(b"partial")
      raise OSError("disk full")
    with mock.patch.object(lm, "_stage_copy", broken), self.assertRaisesRegex(OSError, "disk full"):
      lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual((self.root / "a.bin").read_bytes(), pointer(self.data["a.bin"]))
    self.assertEqual(self.staging_files(), [])
    self.assertEqual(self.skipped(), set())

  def test_no_staging_file_is_left(self):
    lm.materialize(self.root, self.store, set(), self.lfs)
    self.assertEqual(self.staging_files(), [])

  def test_rerun_after_unmarked_fill_marks_it(self):
    # a file already filled (an older run that died before update-index) is found by its index pointer and marked
    (self.root / "a.bin").write_bytes(self.data["a.bin"])
    self.assertEqual(sorted(lm.materialize(self.root, self.store, set(), self.lfs)), ["a.bin", "b.bin"])
    self.assertEqual(self.skipped(), {"a.bin", "b.bin"})
    self.assertEqual(git(self.root, "status", "--porcelain"), "")


if __name__ == "__main__":
  unittest.main()
