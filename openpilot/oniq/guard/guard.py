#!/usr/bin/env python3
"""Guards for the stock-first tree (option S): the stock core stays stock, the fork's old names stay out.

  ordinals  The stock schema keeps every openpilot v1.0 ordinal (stock_v1_0.tsv) with its name and type. Stock
            structs get no new fields. Our own data goes in new structs (custom.capnp, renamed CustomReservedN) and in
            the Event customReserved* slots, which upstream keeps for forks.
  names     A name that only the fork schema has (fork_b5f3039c.tsv: softHoldActive, liveTracks, carrotMan, ...) must
            not appear in a file more often than it does in v1.0. Fork-log decoding lives in the exempt paths below.
  paths     Every file that differs from v1.0 is under a prefix in allowed_paths.txt (each with its reason).
  pins      The six submodules sit at the commits in pins.tsv, fetched from the URLs there (.gitmodules).
  forks     A submodule pinned off its v1.0 commit (our fork) is that commit plus ours: v1.0's commit is an ancestor of
            the pin, and the names check runs inside it against v1.0's commit (git grep does not enter submodules).

The reverse of stage 1a's rename_guard.py (feature/inherit-1-0), which kept the fork names and failed on 1.0 ones.
Exit 0 clean, 1 violations, 2 cannot check.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from openpilot.oniq.schema.table import FORK_TSV, STOCK_DIRS, STOCK_TSV, Table, load_table, read_tsv

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BASE = "8773a6b3f7a92479638e2e97829a10d067f61e27"  # upstream tag v1.0
PINS_TSV = ROOT / "openpilot" / "oniq" / "baseline" / "pins.tsv"
ALLOWED_PATHS = HERE / "allowed_paths.txt"

# Where fork names belong: the fork schema and its tables, the decoder for old fork logs, this guard, and the contract
# tests that assert the fork fields are absent from stock. Plus fork code brought over unchanged and pinned by hash
# (CONTRACTS rule 2): oniq/navi/navi_turn.py (Carrot 34c677ef6, oniq/navi/tests/test_provenance.py).
# selfdrive/hioniq/: the 12.16 hioniq bridge, brought over (CONTRACTS rule 2): its pinned package and the 12.16 code around
# it read fork names by design, and read stock only through compat/view (selfdrive/hioniq/stock.py).
NAME_EXEMPT = ("openpilot/oniq/schema/", "openpilot/oniq/compat/", "openpilot/oniq/guard/", "openpilot/oniq/tests/test_contracts.py",
               "openpilot/oniq/navi/navi_turn.py", "openpilot/selfdrive/hioniq/")
SCANNED_SUFFIXES = (".py", ".pyx", ".pxd", ".c", ".cc", ".cpp", ".h", ".hpp", ".capnp", ".sh", ".toml", ".json", ".yaml", ".yml")
MIN_TOKEN = 4  # shorter names are not searchable as words
GENERIC_FILES = 3  # a fork-only name already in this many v1.0 files is ordinary English (route, mode): not searched
# Fork-only enumerants (OvertakeState) that are plain English in other code: the forked panda's fdcan.h and its harness
# use them for a cancel request and a timer channel. The struct and field names around them are still searched.
ENGLISH_WORDS = frozenset({"armed", "cancelled"})


def git(*args: str, root: Path = ROOT, check: bool = True) -> str:
  """git's stdout as text. Decoded like a file name (os.fsdecode: surrogateescape under UTF-8), because with -z git
  prints path bytes raw and a name need not be valid UTF-8."""
  return os.fsdecode(subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=check).stdout)


# ---------------------------------------------------------------- ordinals

def ordinal_problems(base: Table, cand: Table) -> list[str]:
  """Stock ordinals changed, removed or added to. CustomReserved* structs and Event customReserved* slots are free."""
  problems = []
  for (space, ordinal), (name, typ) in sorted(base.items()):
    if space.startswith("CustomReserved") or (space == "Event" and name.startswith("customReserved")):
      continue
    got = cand.get((space, ordinal))
    if got is None:
      problems.append(f"{space} @{ordinal} {name}: removed")
    elif got != (name, typ):
      problems.append(f"{space} @{ordinal} {name} {typ} -> {got[0]} {got[1]}")
  stock_spaces = {space for space, _ in base if not space.startswith("CustomReserved")}
  for space, ordinal in sorted(set(cand) - set(base)):
    if space in stock_spaces:
      problems.append(f"{space} @{ordinal} {cand[(space, ordinal)][0]}: new field in a stock struct (use a new struct in custom.capnp)")
  return problems


def check_ordinals(cand: Table | None = None) -> list[str]:
  return ordinal_problems(read_tsv(STOCK_TSV), load_table(*STOCK_DIRS)[0] if cand is None else cand)


# ---------------------------------------------------------------- names

def fork_only_names(fork: Table, stock: Table) -> list[str]:
  """Member, enumerant and struct names the fork schema has and the stock schema has nowhere."""
  def leaves(table: Table) -> set[str]:
    out = {name.split(".")[-1] for name, _ in table.values()}
    return out | {space.split(".")[-1] for space, _ in table}
  return sorted(t for t in leaves(fork) - leaves(stock) - ENGLISH_WORDS if len(t) >= MIN_TOKEN and t.isidentifier())


def _word_counts(tokens: list[str], rev: str | None, root: Path) -> dict[str, Counter]:
  """{path: Counter(token)} of whole-word matches in tracked (and, for the worktree, untracked) files."""
  with tempfile.NamedTemporaryFile("w", suffix=".txt") as patterns:
    patterns.write("\n".join(tokens) + "\n")
    patterns.flush()
    args = ["grep", "-o", "-w", "-F", "-f", patterns.name]
    args += ["--untracked"] if rev is None else [rev]
    done = subprocess.run(["git", "-C", str(root), *args, "--", *[f"*{s}" for s in SCANNED_SUFFIXES]],
                          capture_output=True, text=True)
  if done.returncode not in (0, 1):  # git grep: 0 matches, 1 none, anything else failed (never "clean")
    raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, done.stderr)
  out = done.stdout
  counts: dict[str, Counter] = {}
  for line in out.splitlines():
    if rev is not None:
      line = line.split(":", 1)[1]
    path, _, token = line.rpartition(":")
    counts.setdefault(path, Counter())[token] += 1
  return counts


def name_hits(root: Path = ROOT, base_rev: str = BASE, tokens: list[str] | None = None,
              rev: str | None = None) -> tuple[list[str], list[str]]:
  """(hits, generic tokens not searched). A hit: a fork-only name in a file more often than in that file in v1.0.
  rev None scans the worktree (tracked and untracked files), a commit scans that commit."""
  if tokens is None:
    tokens = fork_only_names(read_tsv(FORK_TSV), read_tsv(STOCK_TSV))
  base = _word_counts(tokens, base_rev, root)
  files_with = Counter(token for counter in base.values() for token in counter)
  generic = sorted(t for t, n in files_with.items() if n >= GENERIC_FILES)
  searched = set(tokens) - set(generic)
  hits = []
  for path, counter in sorted(_word_counts(sorted(searched), rev, root).items()):
    if path.startswith(NAME_EXEMPT):
      continue
    for token, n in sorted(counter.items()):
      before = base.get(path, Counter())[token]
      if n > before:
        hits.append(f"{path}: {token} ({before} in v1.0, {n} now)")
  return hits, generic


# ---------------------------------------------------------------- paths and pins

def read_allowed(path: Path = ALLOWED_PATHS) -> list[str]:
  out = []
  for line in path.read_text().splitlines():
    line = line.split("#", 1)[0].strip()
    if line:
      out.append(line)
  return out


def changed_paths(root: Path = ROOT, base_rev: str = BASE) -> list[str]:
  """Paths that differ from base_rev, tracked or untracked. NUL-separated, so names with spaces stay whole."""
  tracked = git("-c", "core.quotePath=false", "diff", "--name-only", "-z", base_rev, root=root).split("\0")
  untracked = git("ls-files", "-o", "--exclude-standard", "-z", root=root).split("\0")
  return sorted((set(tracked) | set(untracked)) - {""})


def path_problems(paths: list[str], allowed: list[str]) -> list[str]:
  """An entry ending in / allows everything under it; any other entry allows that one path only."""
  return [p for p in paths if not any(p.startswith(a) if a.endswith("/") else p == a for a in allowed)]


def _pin_rows(path: Path) -> list[list[str]]:
  rows = []
  for n, line in enumerate(path.read_text().splitlines(), 1):
    if not line.strip() or line.startswith("#"):
      continue
    row = line.split("\t")
    if len(row) != 3 or not all(row):
      raise ValueError(f"{path.name} line {n}: expected <path> TAB <commit> TAB <url>, got {line!r}")
    rows.append(row)
  return rows


def read_pins(path: Path = PINS_TSV) -> dict[str, str]:
  """{submodule path: pinned commit}"""
  return {row[0]: row[1] for row in _pin_rows(path)}


def read_urls(path: Path = PINS_TSV) -> dict[str, str]:
  """{submodule path: the URL .gitmodules must give it}"""
  return {row[0]: row[2] for row in _pin_rows(path)}


def gitmodules_urls(root: Path = ROOT) -> dict[str, str]:
  """{submodule path: url} as .gitmodules declares them (keys are submodule names, not paths: opendbc -> opendbc_repo)."""
  out = git("config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.(path|url)$", root=root, check=False)
  paths, urls = {}, {}
  for line in out.splitlines():
    key, _, value = line.partition(" ")
    name, _, field = key[len("submodule."):].rpartition(".")
    (paths if field == "path" else urls)[name] = value
  return {paths[name]: urls.get(name, "") for name in paths}


def pin_problems(root: Path = ROOT, pins: dict[str, str] | None = None) -> list[str]:
  pins = read_pins() if pins is None else pins
  problems = []
  for sub, sha in sorted(pins.items()):
    entry = git("ls-files", "-s", "--", sub, root=root).split()
    if not entry or entry[0] != "160000":
      problems.append(f"{sub}: not a submodule in the index")
      continue
    if entry[1] != sha:
      problems.append(f"{sub}: index pins {entry[1]}, baseline {sha}")
    sub_dir = root / sub
    # an absent or uninitialised submodule directory is not a pass: rev-parse there finds nothing, or the superproject
    top = git("-C", sub, "rev-parse", "--show-toplevel", root=root, check=False).strip() if sub_dir.is_dir() else ""
    if not top or Path(top).resolve() != sub_dir.resolve():
      problems.append(f"{sub}: not checked out (run git submodule update --init {sub})")
      continue
    checked_out = git("-C", sub, "rev-parse", "HEAD", root=root).strip()
    if checked_out != sha:
      problems.append(f"{sub}: checked out at {checked_out}, baseline {sha}")
  return problems


def url_problems(root: Path = ROOT, urls: dict[str, str] | None = None) -> list[str]:
  """A pinned commit only helps a fresh clone if .gitmodules points at a remote that has it."""
  urls = read_urls() if urls is None else urls
  declared = gitmodules_urls(root)
  return [f"{sub}: .gitmodules url {declared.get(sub, '<none>')}, pins.tsv {url}"
          for sub, url in sorted(urls.items()) if declared.get(sub) != url]


def fork_problems(root: Path = ROOT, base_rev: str = BASE, pins: dict[str, str] | None = None,
                  tokens: list[str] | None = None) -> list[str]:
  """For each submodule pinned off its v1.0 commit: v1.0's commit must be an ancestor of the pin, and no fork-only
  name may grow inside it. A base commit missing from the clone (shallow) raises ValueError: "cannot check", not clean."""
  pins = read_pins() if pins is None else pins
  problems = []
  for sub, sha in sorted(pins.items()):
    entry = git("ls-tree", base_rev, "--", sub, root=root).split()
    stock = entry[2] if len(entry) >= 3 and entry[0] == "160000" else None
    if stock is None or stock == sha:
      continue
    sub_root = root / sub
    done = subprocess.run(["git", "-C", str(sub_root), "merge-base", "--is-ancestor", stock, sha], capture_output=True)
    if done.returncode == 1:
      problems.append(f"{sub}: pin {sha} is not built on the v1.0 commit {stock}")
    elif done.returncode != 0:
      # a --depth 1 submodule clone has the pin but not its history back to v1.0's commit
      hint = f"shallow clone? git -C {sub} fetch --deepen <commits on top of v1.0, see pins.tsv>"
      raise ValueError(f"{sub}: cannot tell whether {sha} is built on v1.0's {stock} ({hint}): {os.fsdecode(done.stderr).strip()}")
    hits, _ = name_hits(sub_root, stock, tokens, rev=sha)  # the pinned commit, not whatever is checked out
    problems += [f"{sub}/{h}" for h in hits]
  return problems


# ---------------------------------------------------------------- cli

def main(argv: list[str] | None = None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("check", nargs="?", default="all", choices=("all", "ordinals", "names", "paths", "pins", "forks", "gaps"))
  args = ap.parse_args(argv)
  bad = 0
  try:
    if args.check in ("all", "ordinals"):
      problems = check_ordinals()
      for p in problems:
        print(f"ordinals: {p}")
      bad += len(problems)
    if args.check in ("all", "names", "gaps"):
      hits, generic = name_hits()
      if args.check == "gaps":
        print("fork-only names not searched (already common in v1.0): " + ", ".join(generic))
        print(f"also not searched: fork-only names shorter than {MIN_TOKEN} characters, and fork names that stock also uses "
              + "elsewhere (LeadData.status, CarState.brakeLights as deprecated.brakeLights): the ordinal check and the "
              + "compat field map cover those; and submodules still at their v1.0 commit, which git grep does not enter "
              + "(a forked one, pinned off v1.0, is scanned by the forks check)")
        return 0
      for h in hits:
        print(f"names: {h}")
      bad += len(hits)
    if args.check in ("all", "paths"):
      problems = path_problems(changed_paths(), read_allowed())
      for p in problems:
        print(f"paths: {p} differs from v1.0 and is not in allowed_paths.txt")
      bad += len(problems)
    if args.check in ("all", "pins"):
      problems = pin_problems() + url_problems()
      for p in problems:
        print(f"pins: {p}")
      bad += len(problems)
    if args.check in ("all", "forks"):
      problems = fork_problems()
      for p in problems:
        print(f"forks: {p}")
      bad += len(problems)
  except (OSError, subprocess.CalledProcessError, ValueError) as e:
    print(f"cannot check: {e}", file=sys.stderr)
    return 2
  print(f"oniq guard {args.check}: {'clean' if bad == 0 else f'{bad} problem(s)'}")
  return 1 if bad else 0


if __name__ == "__main__":
  sys.exit(main())
