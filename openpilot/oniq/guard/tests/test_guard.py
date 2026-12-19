import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpilot.oniq.guard import guard
from openpilot.oniq.schema.table import FORK_DIRS, FORK_TSV, STOCK_DIRS, STOCK_TSV, dump, load_modules, load_table, read_tsv


def run(root: Path, *args: str) -> None:
  subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class TestSchemaTables(unittest.TestCase):
  def test_stock_tree_is_v1_0(self):
    # the stock schema on disk (cereal + the pinned opendbc car.capnp) is the frozen v1.0 table, except where rule 1
    # (CONTRACTS.md) lets us in: an Event customReserved slot we fill and the struct (with its nested types) it carries
    disk, frozen = load_table(*STOCK_DIRS)[0], read_tsv(STOCK_TSV)
    slots = {k for k, (name, _) in frozen.items() if k[0] == "Event" and name.startswith("customReserved") and disk.get(k) != frozen[k]}
    ours = {disk[k][1] for k in slots if k in disk}
    diff = {k for k in disk.keys() | frozen.keys() if disk.get(k) != frozen.get(k)}
    self.assertEqual({k for k in diff if k not in slots and k[0].split(".")[0] not in ours}, set())

  def test_vendored_fork_schema_is_release(self):
    # compat/ decodes old logs with this copy: it must be the release b5f3039c schema, ordinal for ordinal
    self.assertEqual(load_table(*FORK_DIRS)[0], read_tsv(FORK_TSV))

  def test_loading_keeps_the_import_hook(self):
    # loading a schema must not change process-wide pycapnp state another module relies on
    import capnp
    capnp.add_import_hook()
    self.addCleanup(capnp.remove_import_hook)
    load_modules(*STOCK_DIRS)
    with tempfile.TemporaryDirectory() as tmp:
      Path(tmp, "oniq_hook_probe.capnp").write_text("@0xd5b1a9c7e0f3a2b1;\nstruct Probe { x @0 :UInt8; }\n")
      sys.path.insert(0, tmp)
      self.addCleanup(sys.path.remove, tmp)
      self.addCleanup(sys.modules.pop, "oniq_hook_probe_capnp", None)
      probe = importlib.import_module("oniq_hook_probe_capnp")
      self.assertEqual(probe.Probe.new_message(x=7).x, 7)

  def test_dump_round_trip(self):
    table = read_tsv(STOCK_TSV)
    with tempfile.NamedTemporaryFile("w", suffix=".tsv") as f:
      f.write(dump(table))
      f.flush()
      self.assertEqual(read_tsv(f.name), table)


class TestOrdinalGuard(unittest.TestCase):
  def setUp(self):
    self.stock = read_tsv(STOCK_TSV)

  def test_stock_tree_clean(self):
    self.assertEqual(guard.check_ordinals(), [])

  def test_fork_field_at_its_fork_ordinal_fails(self):
    # the fork put softHoldActive at CarState @60, where v1.0 has blockPcmEnable
    cand = dict(self.stock)
    cand[("CarState", 60)] = ("softHoldActive", "int16")
    problems = guard.ordinal_problems(self.stock, cand)
    self.assertEqual(len(problems), 1)
    self.assertIn("CarState @60 blockPcmEnable", problems[0])

  def test_new_field_in_stock_struct_fails(self):
    cand = dict(self.stock)
    cand[("CarState", 146)] = ("softHoldActive", "int16")
    self.assertIn("new field in a stock struct", guard.ordinal_problems(self.stock, cand)[0])

  def test_removed_field_fails(self):
    cand = dict(self.stock)
    del cand[("Event", 131)]  # radarTracks
    self.assertEqual(guard.ordinal_problems(self.stock, cand), ["Event @131 radarTracks: removed"])

  def test_custom_slots_and_new_structs_pass(self):
    cand = {k: v for k, v in self.stock.items() if k[0] != "CustomReserved0"}
    cand[("Event", 107)] = ("oniqNav", "OniqNav")  # a renamed customReserved slot
    cand[("OniqNav", 0)] = ("turnType", "int32")  # the renamed CustomReserved0 struct
    self.assertEqual(guard.ordinal_problems(self.stock, cand), [])


class TestNameGuard(unittest.TestCase):
  def test_fork_only_names(self):
    names = set(guard.fork_only_names(read_tsv(FORK_TSV), self_stock := read_tsv(STOCK_TSV)))
    for fork_name in ("softHoldActive", "vCluRatio", "carrotMan", "carrotNavi", "liveTracks", "livePose", "xState",
                      "laneLineInfoMonoTime", "overtakeState", "CarrotNaviState"):
      self.assertIn(fork_name, names)
    # names stock also has (LeadData.status vs present elsewhere, CarState.deprecated.brakeLights) cannot be told
    # apart as words: the ordinal guard and compat's field map cover them
    for shared in ("status", "brakeLights", "present", "radarTracks"):
      self.assertNotIn(shared, names)
    # plain English the forked panda uses (fdcan.h cancel request, harness timer channel): not fork names there
    for word in ("armed", "cancelled"):
      self.assertNotIn(word, names)
    self.assertTrue(self_stock)

  def test_real_tree_clean(self):
    hits, generic = guard.name_hits()
    self.assertEqual(hits, [])
    self.assertIn("route", generic)

  def test_hits_in_a_scratch_repo(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      run(root, "init", "-q")
      run(root, "config", "user.email", "t@t")
      run(root, "config", "user.name", "t")
      (root / "a.py").write_text("x = cs.vEgo\n")
      for i in range(3):  # 'route' in three files: ordinary English, not searched
        (root / f"r{i}.py").write_text("route = 1\n")
      run(root, "add", ".")
      run(root, "commit", "-q", "-m", "base")
      base = subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

      (root / "a.py").write_text("x = cs.vEgo\ny = cs.softHoldActive\nroute = 2\n")
      (root / "b.cc").write_text('sm["liveTracks"];\n')  # untracked: still checked
      (root / "openpilot/oniq/compat").mkdir(parents=True)
      (root / "openpilot/oniq/compat/old.py").write_text("cs.softHoldActive\n")  # exempt: fork-log decoding
      hits, generic = guard.name_hits(root, base, ["softHoldActive", "liveTracks", "route"])
      self.assertEqual(hits, ["a.py: softHoldActive (0 in v1.0, 1 now)", "b.cc: liveTracks (0 in v1.0, 1 now)"])
      self.assertEqual(generic, ["route"])

  def test_git_errors_are_not_clean(self):
    real = subprocess.run

    def failing_grep(args, *a, **k):
      if "grep" in args:
        return subprocess.CompletedProcess(args, 128, "", "fatal: synthetic")
      return real(args, *a, **k)

    with mock.patch.object(guard.subprocess, "run", failing_grep):
      with self.assertRaises(subprocess.CalledProcessError):
        guard.name_hits()
      self.assertEqual(guard.main(["names"]), 2)  # "cannot check", never "clean"


class TestPathsAndPins(unittest.TestCase):
  def test_real_tree_paths_clean(self):
    self.assertEqual(guard.path_problems(guard.changed_paths(), guard.read_allowed()), [])

  def test_stock_file_change_fails(self):
    allowed = guard.read_allowed()
    self.assertEqual(guard.path_problems(["openpilot/oniq/compat/x.py", "openpilot/selfdrive/controls/lib/latcontrol_angle.py"], allowed),
                     ["openpilot/selfdrive/controls/lib/latcontrol_angle.py"])

  def test_single_file_entries_are_exact(self):
    allowed = guard.read_allowed()
    self.assertIn(".gitmodules", allowed)
    self.assertIn("opendbc_repo", allowed)
    self.assertEqual(guard.path_problems([".gitmodules", "opendbc_repo"], allowed), [])
    extra = [".gitmodules.backup", "opendbc_repo_tools/example.py", "opendbc_repo/x.py"]
    self.assertEqual(guard.path_problems(extra, allowed), extra)

  def test_paths_with_spaces(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      run(root, "init", "-q")
      run(root, "config", "user.email", "t@t")
      run(root, "config", "user.name", "t")
      (root / "openpilot/oniq").mkdir(parents=True)
      (root / "openpilot/oniq/old name.py").write_text("x = 1\n")
      (root / "stock file.py").write_text("x = 1\n")
      run(root, "add", ".")
      run(root, "commit", "-q", "-m", "base")
      base = subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
      (root / "openpilot/oniq/old name.py").write_text("x = 2\n")
      (root / "openpilot/oniq/notes file.py").write_text("x = 1\n")  # untracked
      (root / "stock file.py").write_text("x = 2\n")
      paths = guard.changed_paths(root, base)
      self.assertEqual(paths, ["openpilot/oniq/notes file.py", "openpilot/oniq/old name.py", "stock file.py"])
      self.assertEqual(guard.path_problems(paths, ["openpilot/oniq/"]), ["stock file.py"])

  def test_path_bytes_that_are_not_utf8(self):
    # git -z prints name bytes raw; a committed name with a 0xff byte (not creatable on APFS, so it lives in git only)
    # must come back as a usable str, and an allowed prefix must still match it
    name = b"openpilot/oniq/legacy-\xff.py"
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      run(root, "init", "-q")
      run(root, "config", "user.email", "t@t")
      run(root, "config", "user.name", "t")
      blob = subprocess.run(["git", "-C", tmp, "hash-object", "-w", "--stdin"], input=b"x = 1\n", capture_output=True,
                            check=True).stdout.decode().strip()
      subprocess.run([b"git", b"-C", tmp.encode(), b"update-index", b"--add", b"--cacheinfo", f"100644,{blob},".encode() + name],
                     check=True, capture_output=True)
      run(root, "commit", "-q", "-m", "base")
      base = subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
      run(root, "rm", "-q", "--cached", "--", os.fsdecode(name))  # differs from base now
      paths = guard.changed_paths(root, base)
      self.assertEqual([os.fsencode(p) for p in paths], [name])
      self.assertEqual(guard.path_problems(paths, ["openpilot/oniq/"]), [])
      self.assertEqual(guard.path_problems(paths, ["openpilot/selfdrive/"]), paths)

  def test_pin_without_checkout_fails(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      run(root, "init", "-q")
      sha = "1" * 40
      run(root, "update-index", "--add", "--cacheinfo", f"160000,{sha},sub")  # the gitlink, no checkout
      self.assertEqual(guard.pin_problems(root, {"sub": sha}), ["sub: not checked out (run git submodule update --init sub)"])
      (root / "sub").mkdir()  # an uninitialised submodule directory: rev-parse there finds the superproject
      self.assertEqual(guard.pin_problems(root, {"sub": sha}), ["sub: not checked out (run git submodule update --init sub)"])

  def test_pins(self):
    self.assertEqual(guard.pin_problems(), [])
    pins = guard.read_pins()
    self.assertEqual(set(pins), {"msgq_repo", "opendbc_repo", "panda", "rednose_repo", "teleoprtc_repo", "tinygrad_repo"})
    pins["opendbc_repo"] = "0" * 40
    self.assertEqual(len(guard.pin_problems(pins=pins)), 2)  # index and checkout both differ

  def test_urls(self):
    self.assertEqual(guard.url_problems(), [])
    urls = guard.read_urls()
    self.assertEqual(set(urls), set(guard.read_pins()))
    # opendbc and panda come from our forks by absolute URL (a clone of any remote must reach them); the rest stay as
    # v1.0 has them
    self.assertEqual(urls["opendbc_repo"], "https://github.com/oniqpilot/opendbc.git")
    self.assertEqual(urls["panda"], "https://github.com/oniqpilot/panda.git")
    self.assertEqual(urls["msgq_repo"], "../../commaai/msgq.git")
    urls["panda"] = "../../commaai/panda.git"
    self.assertEqual(guard.url_problems(urls=urls), ["panda: .gitmodules url https://github.com/oniqpilot/panda.git, pins.tsv ../../commaai/panda.git"])

  def test_pins_row_without_url(self):
    with tempfile.TemporaryDirectory() as tmp:
      pins = Path(tmp, "pins.tsv")
      pins.write_text("# comment\nmsgq_repo\t" + "1" * 40 + "\t../../commaai/msgq.git\npanda\t" + "2" * 40 + "\n")
      with self.assertRaisesRegex(ValueError, "line 3"):
        guard.read_urls(pins)
      with self.assertRaisesRegex(ValueError, "line 3"):
        guard.read_pins(pins)
      with mock.patch.object(guard, "PINS_TSV", pins), mock.patch.object(guard.read_pins, "__defaults__", (pins,)), \
           mock.patch.object(guard.read_urls, "__defaults__", (pins,)), mock.patch("builtins.print"):
        self.assertEqual(guard.main(["pins"]), 2)  # "cannot check", not a traceback

  def test_cli_clean(self):
    with mock.patch("builtins.print") as out:
      self.assertEqual(guard.main(["pins"]), 0)
      self.assertEqual(guard.main(["forks"]), 0)
      self.assertEqual(guard.main(["paths"]), 0)
    self.assertIn("oniq guard forks: clean", [c.args[0] for c in out.call_args_list])

  def test_cli_reports_urls_and_forks(self):
    with mock.patch.object(guard, "read_urls", return_value={"panda": "https://example.invalid/panda.git"}), \
         mock.patch("builtins.print"):
      self.assertEqual(guard.main(["pins"]), 1)
    with mock.patch.object(guard, "fork_problems", return_value=["opendbc_repo: pin x is not built on the v1.0 commit y"]), \
         mock.patch("builtins.print"):
      self.assertEqual(guard.main(["forks"]), 1)
    with mock.patch.object(guard, "fork_problems", side_effect=ValueError("opendbc_repo: cannot tell")), \
         mock.patch("builtins.print"):
      self.assertEqual(guard.main(["forks"]), 2)  # a missing base commit is "cannot check", never clean

  def test_only_opendbc_and_panda_are_forked(self):
    # the pins that moved off v1.0 are exactly the forks decided on (opendbc: the slices; panda: the SPAS2 piggyback,
    # user 2026-12-18); the rest are v1.0's commits
    base = {sub: guard.git("ls-tree", guard.BASE, "--", sub).split()[2] for sub in guard.read_pins()}
    moved = {sub for sub, sha in guard.read_pins().items() if base[sub] != sha}
    self.assertEqual(moved, {"opendbc_repo", "panda"})
    self.assertEqual(base["opendbc_repo"], "66b4002800e30b0ca28f91f73e7dd872da147c76")
    self.assertEqual(base["panda"], "2ac5253ddb7f7533b7f082796cb7016ef71fdd1e")
    self.assertEqual(guard.fork_problems(), [])


class TestForks(unittest.TestCase):
  """A scratch superproject whose submodule moves from a "stock" commit to one of ours."""

  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.sub = self.root / "sub"
    self.sub.mkdir()
    for repo in (self.root, self.sub):
      run(repo, "init", "-q")
      run(repo, "config", "user.email", "t@t")
      run(repo, "config", "user.name", "t")
    (self.sub / "car.py").write_text("x = 1\n")
    self.stock = self.commit(self.sub, "stock")
    (self.root / ".gitmodules").write_text('[submodule "s"]\n  path = sub\n  url = ../../up/sub.git\n')
    run(self.root, "add", ".gitmodules")
    run(self.root, "update-index", "--add", "--cacheinfo", f"160000,{self.stock},sub")
    self.base = self.commit(self.root, "v1.0")

  def commit(self, repo: Path, msg: str) -> str:
    run(repo, "add", "-A")
    run(repo, "commit", "-q", "--allow-empty", "-m", msg)
    return guard.git("rev-parse", "HEAD", root=repo).strip()

  def forks(self, pin: str) -> list[str]:
    return guard.fork_problems(self.root, self.base, {"sub": pin}, tokens=["softHoldActive"])

  def test_stock_pin_is_not_scanned(self):
    (self.sub / "car.py").write_text("softHoldActive = 1\n")  # not committed, but the pin is v1.0's: no fork to check
    self.assertEqual(self.forks(self.stock), [])

  def test_fork_on_stock(self):
    (self.sub / "ioniq9.py").write_text("x = 2\n")
    self.assertEqual(self.forks(self.commit(self.sub, "ours")), [])

  def test_fork_name_inside_the_fork(self):
    (self.sub / "ioniq9.py").write_text("softHoldActive = 1\n")
    self.assertEqual(self.forks(self.commit(self.sub, "ours")), ["sub/ioniq9.py: softHoldActive (0 in v1.0, 1 now)"])

  def test_scans_the_pinned_commit_not_the_checkout(self):
    # the name is in the pinned commit; an unstaged edit removes it from the checkout: still a hit
    (self.sub / "ioniq9.py").write_text("softHoldActive = 1\n")
    pin = self.commit(self.sub, "ours")
    (self.sub / "ioniq9.py").write_text("x = 1\n")
    self.assertEqual(self.forks(pin), ["sub/ioniq9.py: softHoldActive (0 in v1.0, 1 now)"])
    # and the other way: a name only in the checkout is not in the pin
    (self.sub / "ioniq9.py").write_text("x = 1\n")
    clean = self.commit(self.sub, "clean")
    (self.sub / "ioniq9.py").write_text("softHoldActive = 1\n")
    self.assertEqual(self.forks(clean), [])

  def test_fork_not_built_on_stock(self):
    run(self.sub, "checkout", "-q", "--orphan", "other")
    (self.sub / "car.py").write_text("x = 3\n")
    pin = self.commit(self.sub, "unrelated")
    self.assertEqual(self.forks(pin), [f"sub: pin {pin} is not built on the v1.0 commit {self.stock}"])

  def test_missing_stock_commit_cannot_be_checked(self):
    # e.g. a shallow clone that never fetched v1.0's commit: an error (exit 2), never "clean"
    run(self.root, "update-index", "--cacheinfo", f"160000,{'1' * 40},sub")
    run(self.root, "commit", "-q", "-m", "v1.0 with an unknown sub commit")  # no add -A: it would restage sub's HEAD
    base = guard.git("rev-parse", "HEAD", root=self.root).strip()
    self.assertEqual(guard.git("ls-tree", base, "--", "sub", root=self.root).split()[2], "1" * 40)
    (self.sub / "ioniq9.py").write_text("x = 2\n")
    pin = self.commit(self.sub, "ours")
    with self.assertRaisesRegex(ValueError, "shallow clone"):
      guard.fork_problems(self.root, base, {"sub": pin}, tokens=["softHoldActive"])

  def test_url(self):
    self.assertEqual(guard.gitmodules_urls(self.root), {"sub": "../../up/sub.git"})
    self.assertEqual(guard.url_problems(self.root, {"sub": "https://example.invalid/sub.git"}),
                     ["sub: .gitmodules url ../../up/sub.git, pins.tsv https://example.invalid/sub.git"])
    self.assertEqual(guard.url_problems(self.root, {"sub": "../../up/sub.git", "gone": "x"}),
                     ["gone: .gitmodules url <none>, pins.tsv x"])


if __name__ == "__main__":
  unittest.main()
