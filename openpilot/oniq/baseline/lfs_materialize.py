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


def materialize(root: Path, store: Path, skip: set[str]) -> list[str]:
  lfs = stock_lfs(root)
  listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", ":(attr:filter=lfs)"], capture_output=True, check=True).stdout
  done = []
  for name in filter(None, listed.decode().split("\0")):
    path = root / name
    if name in skip or not path.is_file() or path.stat().st_size > 1024:
      continue
    parsed = lfs.parse_pointer(path.read_bytes())
    if parsed is None:
      continue
    oid, size = parsed
    obj = store / oid
    if not (obj.is_file() and obj.stat().st_size == size):
      store.mkdir(parents=True, exist_ok=True)
      part = store / f"{oid}.part"
      lfs.download_http(oid, size, part)
      if sha256(part) != oid:
        part.unlink()
        raise SystemExit(f"sha256 mismatch for {name}")
      part.replace(obj)
    shutil.copyfile(obj, path)
    done.append(name)
  if done:
    subprocess.run(["git", "-C", str(root), "update-index", "--skip-worktree", "--", *done], check=True)
  return done


def main() -> None:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--store", type=Path, default=Path.home() / ".cache" / "oniq-lfs", help="object cache (default ~/.cache/oniq-lfs)")
  ap.add_argument("--skip", nargs="*", default=list(DEFAULT_SKIP))
  args = ap.parse_args()
  done = materialize(ROOT, args.store, set(args.skip))
  print(f"materialized {len(done)} LFS files")


if __name__ == "__main__":
  main()
