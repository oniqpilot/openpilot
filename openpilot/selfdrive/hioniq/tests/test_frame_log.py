"""frame_log.py on stock: the log never reaches stock's uploader, and a torn tail is repaired on reopen.
Env and the torn-batch case are 12.16's (b5f3039c openpilot/selfdrive/hioniq/tests/test_frame_log.py:44, :235)."""
import errno
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import zstandard

from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.hioniq import frame_log
from openpilot.selfdrive.hioniq.frame_log import FILENAME, FrameRecorder, SegmentLocator

ROUTE = "0000002a--0123456789"


class Clock:
  def __init__(self) -> None:
    self.now = 1000.0

  def __call__(self) -> float:
    return self.now


def frame(tick_ns):
  return SimpleNamespace(tick_ns=tick_ns, inputs=None)


class Env:
  def __init__(self, tmp: Path) -> None:
    self.root = tmp / "realdata"
    self.params = tmp / "params"
    self.root.mkdir(exist_ok=True)
    self.params.mkdir(exist_ok=True)
    self.clock = Clock()
    locator = SegmentLocator(self.root, self.params, check_s=0.0, clock=self.clock)
    stamper = SegmentLocator(self.root, self.params, check_s=0.0, clock=self.clock)
    self.rec = FrameRecorder(self.params, root=self.root, meta=dict, locator=locator, stamp_locator=stamper, clock=self.clock,
                             wall_ns=lambda: int(self.clock.now * 1e9), mono_ns=lambda: int(self.clock.now * 1e9),
                             thread_cpu=lambda: 0.0, free_bytes=lambda _: 100 * 1024 ** 3, encode=lambda f, t: json.dumps({"t": t}))

  def route(self) -> None:
    (self.params / "CurrentRoute").write_text(ROUTE)

  def segment(self, n: int) -> Path:
    path = self.root / f"{ROUTE}--{n}"
    path.mkdir(exist_ok=True)
    return path

  def feed(self, seconds: float, hz: int = 20) -> None:
    for i in range(round(seconds * hz)):
      self.clock.now += 1 / hz
      self.rec.offer(frame(round(self.clock.now * hz) * (1_000_000_000 // hz)))
      if (i + 1) % hz == 0:
        self.rec.step()


def decode_strict(path: Path) -> bytes:
  """The whole file front to back; a torn frame anywhere raises (the player would stop there)."""
  with zstandard.ZstdDecompressor().stream_reader(path.read_bytes(), read_across_frames=True) as reader:
    return reader.read()


def uploader_names(root: Path) -> list[str]:
  """What stock's uploader would send from `root`, through its own listing (xattr cache included)."""
  from openpilot.system.loggerd import uploader
  return [name for name, _, _ in uploader.Uploader("0000000000000000", str(root)).list_upload_files(metered=False)]


class TestUploader(unittest.TestCase):
  def setUp(self):
    self.enterContext(OpenpilotPrefix())
    self.tmp = Path(self.enterContext(TemporaryDirectory()))
    self.env = Env(self.tmp)
    self.env.route()
    self.seg = self.env.segment(0)
    (self.seg / "rlog.zst").write_bytes(b"x")  # loggerd's file, closed (no *.lock): the uploader's control

  def test_a_closed_segment_offers_rlog_but_never_the_frame_log(self):
    self.env.feed(2.0)
    self.env.rec.close()
    self.assertTrue((self.seg / FILENAME).stat().st_size > 0)
    self.assertFalse(list(self.seg.glob("*.lock")))
    self.assertEqual(uploader_names(self.env.root), ["rlog.zst"])

  def test_the_file_is_never_listed_while_it_is_being_marked(self):
    seen = []
    real = frame_log._mark

    def mark(path):
      seen.append(uploader_names(self.env.root))  # the uploader's view between create and mark
      real(path)

    with mock.patch.object(frame_log, "_mark", mark):
      self.env.feed(1.0)
    self.env.rec.close()
    self.assertEqual(seen, [[]], "the folder is skipped while <name>.lock exists")
    self.assertEqual(uploader_names(self.env.root), ["rlog.zst"])

  def test_enotsup_stops_recording_and_leaves_nothing_to_upload(self):
    with mock.patch.object(frame_log, "_mark", side_effect=OSError(errno.ENOTSUP, "not supported")):
      self.env.feed(2.0)
      self.env.rec.close()
    self.assertEqual(self.env.rec.state, "unmarked")
    self.assertEqual(sorted(p.name for p in self.seg.iterdir()), ["rlog.zst"])
    self.assertEqual(uploader_names(self.env.root), ["rlog.zst"])

  def test_a_failed_rename_leaves_no_staging_lock_and_qlog_still_uploads(self):
    (self.seg / "qlog.zst").write_bytes(b"q")
    real_rename = frame_log.os.rename

    def rename(src, dst):
      if str(src).endswith(".lock"):
        raise OSError(errno.EIO, "I/O error")
      real_rename(src, dst)

    with mock.patch.object(frame_log.os, "rename", rename):
      self.env.feed(2.0)
      self.env.rec.close()
    self.assertEqual(self.env.rec.state, "unmarked")
    self.assertEqual(sorted(p.name for p in self.seg.iterdir()), ["qlog.zst", "rlog.zst"])
    self.assertEqual(uploader_names(self.env.root), ["qlog.zst", "rlog.zst"])

  def test_an_old_unmarked_file_gets_no_new_frames_when_marking_fails(self):
    path = self.seg / FILENAME
    path.write_bytes(zstandard.ZstdCompressor().compress(b'{"k":"header"}\n'))
    before = path.read_bytes()
    with mock.patch.object(frame_log, "_mark", side_effect=OSError(errno.ENOTSUP, "not supported")):
      self.env.feed(2.0)
      self.env.rec.close()
    self.assertEqual(self.env.rec.state, "unmarked")
    self.assertEqual(path.read_bytes(), before)

  def test_an_old_unmarked_file_is_marked_before_it_grows(self):
    path = self.seg / FILENAME
    path.write_bytes(zstandard.ZstdCompressor().compress(b'{"k":"header"}\n'))
    self.env.feed(2.0)
    self.env.rec.close()
    self.assertTrue(frame_log._is_marked(path))
    self.assertGreater(decode_strict(path).count(b'"k":"frame"'), 0)


class TestReopen(unittest.TestCase):
  def setUp(self):
    self.tmp = Path(self.enterContext(TemporaryDirectory()))

  def test_restart_after_a_torn_batch_repairs_the_stream(self):
    env = Env(self.tmp)
    env.route()
    seg = env.segment(0)
    env.feed(3.0)  # header + 3 flushes, no footer: killed mid-write
    path = seg / FILENAME
    path.write_bytes(path.read_bytes()[:-7])  # the last batch torn mid-frame
    again = Env(self.tmp)  # the bridge restarts in the same segment
    again.clock.now = env.clock.now + 5
    again.feed(1.0)
    again.rec.close()
    try:
      data = decode_strict(path)
    except zstandard.ZstdError as e:
      self.fail(f"the file does not decode front to back: {e}")
    lines = [json.loads(line) for line in data.split(b"\n") if line]
    kinds = [line["k"] for line in lines]
    self.assertEqual(kinds.count("header"), 2)
    self.assertEqual(kinds[-1], "footer")
    second = [i for i, line in enumerate(lines) if line["k"] == "header"][1]
    self.assertIs(lines[second]["resumed"], True)
    self.assertEqual([line["seq"] for line in lines[1:second] if line["k"] == "frame"], list(range(20)))
    self.assertEqual(sum(line["k"] == "frame" for line in lines[second:]), 10)

  def test_a_noop_repair_is_caught(self):
    """The case above is a real check: with _repair doing nothing, the torn bytes stay and the file stops decoding."""
    with mock.patch.object(frame_log._File, "_repair", lambda self: self.bytes):
      with self.assertRaises(AssertionError):
        self.test_restart_after_a_torn_batch_repairs_the_stream()


if __name__ == "__main__":
  unittest.main()
