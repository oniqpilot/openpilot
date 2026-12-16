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
    # the stock schema on disk (cereal + the pinned opendbc car.capnp) is exactly the frozen v1.0 table
    self.assertEqual(load_table(*STOCK_DIRS)[0], read_tsv(STOCK_TSV))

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
    self.assertEqual(guard.path_problems(["openpilot/oniq/compat/x.py", "openpilot/cereal/log.capnp"], allowed),
                     ["openpilot/cereal/log.capnp"])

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


if __name__ == "__main__":
  unittest.main()
