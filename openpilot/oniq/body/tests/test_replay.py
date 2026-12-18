"""oniq/body/replay.py over two segment folders: a state change across the boundary, then expiry when 0x411 stops.
Payloads are test_decode's rlog frames (12.16 route 0000000d--82604e0041)."""
import tempfile
import unittest
from pathlib import Path

import zstandard

from openpilot.cereal import messaging
from openpilot.oniq.body.decode import DOORS, STOP_LAMP
from openpilot.oniq.body.replay import label, replay
from openpilot.oniq.body.tests.test_decode import LOCKED_411, STOP_LAMP_OFF, UNLOCKED_411

ROUTE = "0000000d--82604e0041"
T0 = 10_000_000_000
TICK = 100_000_000


def write_segment(root: Path, n: int, frames: list[tuple[int, int, str]]) -> Path:
  """frames: (logMonoTime, address, hex payload) on bus 0; written as <route>--<n>/rlog.zst."""
  events = []
  for t, address, payload in frames:
    msg = messaging.new_message("can", 1, logMonoTime=t)
    msg.can[0].address, msg.can[0].dat, msg.can[0].src = address, bytes.fromhex(payload), 0
    events.append(msg.to_bytes())
  folder = root / f"{ROUTE}--{n}"
  folder.mkdir()
  path = folder / "rlog.zst"
  path.write_bytes(zstandard.ZstdCompressor().compress(b"".join(events)))
  return path


class TestTwoSegments(unittest.TestCase):
  def setUp(self):
    root = Path(self.enterContext(tempfile.TemporaryDirectory()))
    # segment 0: locked for 2 s. segment 1: unlocked for 2 s, then 0x411 goes quiet while 0x412 keeps ticking for 2 s.
    seg0 = [(T0 + i * TICK, DOORS, LOCKED_411) for i in range(20)]
    seg1 = [(T0 + (20 + i) * TICK, DOORS, UNLOCKED_411) for i in range(20)]
    seg1 += [(T0 + (20 + i) * TICK + 1, STOP_LAMP, STOP_LAMP_OFF) for i in range(40)]
    self.last_doors = T0 + 39 * TICK
    self.out = replay([write_segment(root, 0, seg0), write_segment(root, 1, sorted(seg1))])

  def locked_changes(self):
    return [(c["t"], c["segment"], c["locked"]) for c in self.out["changes"] if "locked" in c]

  def test_the_state_changes_in_the_segment_it_happened_in(self):
    changes = self.locked_changes()
    self.assertEqual(changes[0][1:], (f"{ROUTE}--0/rlog.zst", True))
    self.assertEqual(changes[1][1:], (f"{ROUTE}--1/rlog.zst", False))
    self.assertAlmostEqual(changes[1][0], 2.0, delta=0.15)

  def test_it_expires_a_second_after_the_last_frame(self):
    t, segment, locked = self.locked_changes()[2]
    self.assertIsNone(locked)
    self.assertEqual(segment, f"{ROUTE}--1/rlog.zst")
    self.assertAlmostEqual(t, (self.last_doors - T0) / 1e9 + 1.0, delta=0.15)
    self.assertEqual(len(self.locked_changes()), 3)
    self.assertEqual(self.out["values"]["locked"], [False, True, None])

  def test_every_tick_is_counted_across_the_boundary(self):
    self.assertEqual(self.out["ticks"], 59)  # 10 Hz from T0 up to the last frame (5.9 s)


class TestForkLog(unittest.TestCase):
  def test_a_fork_only_event_does_not_end_the_read(self):
    # 12.16 logs carry customReservedRawData1, whose which() raises under the stock schema (59 times in 12-12
    # 0000000c--41cf34b87c--38, from its 1235th event on); the `can` events after it must still be read
    from openpilot.oniq.compat.logs import FORK, schema
    from openpilot.oniq.body.replay import can_events
    root = Path(self.enterContext(tempfile.TemporaryDirectory()))
    path = write_segment(root, 0, [(T0 + i * TICK, DOORS, LOCKED_411) for i in range(10)])
    events = zstandard.ZstdDecompressor().decompress(path.read_bytes(), max_output_size=1 << 20)
    fork = schema(FORK).Event.new_message(logMonoTime=T0 - 1)
    fork.customReservedRawData1 = b"\x01\x02"
    path.write_bytes(zstandard.ZstdCompressor().compress(fork.to_bytes() + events))
    self.assertEqual(len(can_events(path)), 10)
    self.assertTrue(replay([path])["values"]["locked"][-1])


class TestLabel(unittest.TestCase):
  def test_every_input_is_told_apart(self):
    root = Path(self.enterContext(tempfile.TemporaryDirectory()))
    seg = root / f"{ROUTE}--3"
    seg.mkdir()
    loose_a, loose_b = root / "a.rlog", root / "b.rlog"
    labels = [label(seg), label(seg / "rlog.zst"), label(seg / "qlog.zst"), label(loose_a), label(loose_b), label(Path("rlog"))]
    self.assertEqual(labels[:3], [f"{ROUTE}--3", f"{ROUTE}--3/rlog.zst", f"{ROUTE}--3/qlog.zst"])
    self.assertEqual(labels[3:], [str(loose_a), str(loose_b), "rlog"])
    self.assertEqual(len(set(labels)), len(labels))


if __name__ == "__main__":
  unittest.main()
