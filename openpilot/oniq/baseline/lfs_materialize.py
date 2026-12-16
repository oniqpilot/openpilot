#!/usr/bin/env python3
"""Fill this worktree's LFS pointer files without installing anything in the shared .git.

Stock `./lfs.py pull` runs `lfs.py install`, which writes filter.lfs.* into the repository's common config and a
pre-push hook. Every other worktree of the car repo would then start smudging through it. This script instead:
downloads each object with stock lfs.py's own HTTP code into a private store, checks its sha256, replaces the pointer
file and marks the path skip-worktree, so `git status` stays clean and nothing outside this worktree changes.

  python -m openpilot.oniq.baseline.lfs_materialize [--store DIR] [--skip PATH ...]

The default skips the two objects a Mac build never needs: big_driving_tinygrad.pkl (765 MB, a prebuilt device model)
and the 41 MB comma updater binary. Undo: `git update-index --no-skip-worktree <paths>` then `git checkout -- <paths>`.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SKIP = ("openpilot/selfdrive/modeld/models/big_driving_tinygrad.pkl", "openpilot/common/hardware/comma/updater")


def stock_lfs(root: Path):
  spec = importlib.util.spec_from_file_location("stock_lfs", root / "lfs.py")
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)  # reads git paths only; install() is never called
  return module


def sha256(path: Path) -> str:
  h = hashlib.sha256()
  with path.open("rb") as f:
    while chunk := f.read(1 << 20):
      h.update(chunk)
  return h.hexdigest()


def fetch(lfs, store: Path, oid: str, size: int) -> Path:
  """The verified object for oid in the store, downloading it if the cached copy is missing or wrong.

  A cached file is hashed every time: a same-size file with other bytes (an interrupted or tampered store) is
  replaced, never copied into the checkout."""
  obj = store / oid
  if obj.is_file() and obj.stat().st_size == size and sha256(obj) == oid:
    return obj
  store.mkdir(parents=True, exist_ok=True)
  part = store / f"{oid}.part"
  lfs.download_http(oid, size, part)
  if sha256(part) != oid:
    part.unlink()
    raise SystemExit(f"sha256 mismatch for {oid}")
  part.replace(obj)
  return obj


def materialize(root: Path, store: Path, skip: set[str], lfs=None, kept: list[str] | None = None) -> list[str]:
  """Fill every LFS path's file with its object and mark it skip-worktree. Returns the paths now materialized.

  The pointer comes from the index, not the file, so a rerun after a partial earlier run still finds the paths it
  already filled. A file that is neither its committed pointer nor the object (a local edit, a missing file) is never
  overwritten or hidden: its path goes to `kept`. All objects are fetched and verified before any checkout file
  changes, and each file is marked skip-worktree right after it is written: a failure leaves no filled file unmarked."""
  lfs = stock_lfs(root) if lfs is None else lfs
  kept = [] if kept is None else kept  # paths left alone because the file is neither the pointer nor the object
  listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", ":(attr:filter=lfs)"], capture_output=True, check=True).stdout
  wanted = []
  for name in filter(None, os.fsdecode(listed).split("\0")):
    if name in skip:
      continue
    blob = subprocess.run(["git", "-C", str(root), "cat-file", "blob", f":{name}"], capture_output=True, check=True).stdout
    parsed = lfs.parse_pointer(blob)
    if parsed is not None:
      wanted.append((name, *parsed, blob))
  # only a file that is still the committed pointer, or already the object, is ours to fill and hide: anything else
  # is someone's edit, left in place and visible
  ours = []
  for name, oid, size, pointer in wanted:
    path = root / name
    if path.is_file() and path.stat().st_size == len(pointer) and path.read_bytes() == pointer:
      ours.append((name, oid, size, False))
    elif path.is_file() and path.stat().st_size == size and sha256(path) == oid:
      ours.append((name, oid, size, True))
    else:
      kept.append(name)
  objects = {oid: fetch(lfs, store, oid, size) for _, oid, size, filled in ours if not filled}
  done = []
  for name, oid, _, filled in ours:
    if not filled:
      shutil.copyfile(objects[oid], root / name)
    subprocess.run(["git", "-C", str(root), "update-index", "--skip-worktree", "--", name], check=True)
    done.append(name)
  return done


def main() -> None:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--store", type=Path, default=Path.home() / ".cache" / "oniq-lfs", help="object cache (default ~/.cache/oniq-lfs)")
  ap.add_argument("--skip", nargs="*", default=list(DEFAULT_SKIP))
  args = ap.parse_args()
  kept: list[str] = []
  done = materialize(ROOT, args.store, set(args.skip), kept=kept)
  print(f"materialized {len(done)} LFS files")
  for name in kept:
    print(f"left alone (neither the pointer nor the object: a local change?): {name}")


if __name__ == "__main__":
  main()
