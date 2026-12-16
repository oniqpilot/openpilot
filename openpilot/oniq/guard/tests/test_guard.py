import subprocess
import tempfile
import unittest
from pathlib import Path

from openpilot.oniq.guard import guard
from openpilot.oniq.schema.table import FORK_DIRS, FORK_TSV, STOCK_DIRS, STOCK_TSV, dump, load_table, read_tsv


def run(root: Path, *args: str) -> None:
  subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class TestSchemaTables(unittest.TestCase):
  def test_stock_tree_is_v1_0(self):
    # the stock schema on disk (cereal + the pinned opendbc car.capnp) is exactly the frozen v1.0 table
    self.assertEqual(load_table(*STOCK_DIRS)[0], read_tsv(STOCK_TSV))

  def test_vendored_fork_schema_is_release(self):
    # compat/ decodes old logs with this copy: it must be the release b5f3039c schema, ordinal for ordinal
    self.assertEqual(load_table(*FORK_DIRS)[0], read_tsv(FORK_TSV))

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


class TestPathsAndPins(unittest.TestCase):
  def test_real_tree_paths_clean(self):
    self.assertEqual(guard.path_problems(guard.changed_paths(), guard.read_allowed()), [])

  def test_stock_file_change_fails(self):
    allowed = guard.read_allowed()
    self.assertEqual(guard.path_problems(["openpilot/oniq/compat/x.py", "openpilot/cereal/log.capnp"], allowed),
                     ["openpilot/cereal/log.capnp"])

  def test_pins(self):
    self.assertEqual(guard.pin_problems(), [])
    pins = guard.read_pins()
    self.assertEqual(set(pins), {"msgq_repo", "opendbc_repo", "panda", "rednose_repo", "teleoprtc_repo", "tinygrad_repo"})
    pins["opendbc_repo"] = "0" * 40
    self.assertEqual(len(guard.pin_problems(pins=pins)), 2)  # index and checkout both differ


if __name__ == "__main__":
  unittest.main()
