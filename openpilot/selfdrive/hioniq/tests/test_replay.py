"""replay.py on a stock route laid out as on the device: <route>--<n>/rlog.zst, carParams only in segment 0."""
import json
import tempfile
import unittest
from pathlib import Path

import zstandard

from openpilot.cereal import messaging
from openpilot.selfdrive.hioniq import replay

ROUTE = "00000003--1e855c59bf"


def write_segment(root: Path, n: int, with_car_params: bool) -> Path:
  events = []
  init = messaging.new_message("initData", logMonoTime=1)
  init.initData.version = "1.0"
  events.append(init)
  if with_car_params:
    cp = messaging.new_message("carParams", logMonoTime=2)
    cp.carParams.brand = "hyundai"
    cp.carParams.carFingerprint = "HYUNDAI_IONIQ_5"
    events.append(cp)
  for i in range(20):
    t = 1_000_000_000 + n * 60_000_000_000 + i * 50_000_000
    for which in ("carState", "modelV2"):
      events.append(messaging.new_message(which, logMonoTime=t))
  folder = root / f"{ROUTE}--{n}"
  folder.mkdir()
  path = folder / "rlog.zst"
  path.write_bytes(zstandard.ZstdCompressor().compress(b"".join(e.to_bytes() for e in events)))
  return path


class TestReplay(unittest.TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
    self.seg0 = write_segment(self.root, 0, with_car_params=True)
    self.seg1 = write_segment(self.root, 1, with_car_params=False)

  def test_first_segment_of_a_file_or_a_folder(self):
    first = self.root / f"{ROUTE}--0"
    self.assertEqual(replay.first_segment(self.seg1), first)
    self.assertEqual(replay.first_segment(self.seg1.parent), first)
    self.assertIsNone(replay.first_segment(self.seg0), "segment 0 has no other first")
    other = self.root / "segment-1"
    other.mkdir()
    (other / "rlog.zst").write_bytes(self.seg1.read_bytes())
    self.assertIsNone(replay.first_segment(other / "rlog.zst"))

  def test_car_params_come_from_segment_0_for_an_rlog_argument(self):
    _, events = replay.read_events(self.seg1)
    self.assertFalse(any(e.which() == "carParams" for e in events))
    cp = replay.car_params(self.seg1, events)
    self.assertIsNotNone(cp)
    self.assertEqual(cp.carFingerprint, "HYUNDAI_IONIQ_5")

  def test_two_rlog_zst_files_keep_two_summaries(self):
    out = self.root / "out.json"
    replay.main([str(self.seg0), str(self.seg1), "--json", str(out)])
    summary = json.loads(out.read_text())
    self.assertEqual(sorted(summary), sorted([str(self.seg0), str(self.seg1)]))
    self.assertTrue(all(s["dialect"] == "stock" for s in summary.values()))


if __name__ == "__main__":
  unittest.main()
