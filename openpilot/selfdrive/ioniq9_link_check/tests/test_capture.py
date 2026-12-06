"""Native ring and capture-budget regressions on Mac and Linux."""

import errno
import mmap
import os
from pathlib import Path
import struct
import subprocess
import time

import pytest

from openpilot.selfdrive.ioniq9_link_check import capture
from openpilot.selfdrive.ioniq9_link_check.broker import validate_result

HEADER = struct.Struct("=123Q")
CURSOR = struct.Struct("=Q")
LENGTH = struct.Struct("=q")


class Publisher:
  """Single-writer fixture for the msgq ring header and aligned message records."""

  def __init__(self, path, capacity=1024):
    self.capacity = capacity
    self.cycle = self.position = 0
    with path.open("w+b") as stream:
      stream.truncate(HEADER.size + capacity)
      self.map = mmap.mmap(stream.fileno(), 0)
    HEADER.pack_into(self.map, 0, 3, 0, 42, *([0] * 120))

  def send(self, data):
    length = (len(data) + 15) & -8
    if self.position + length + 8 >= self.capacity:
      LENGTH.pack_into(self.map, HEADER.size + self.position, -1)
      self.cycle += 1
      self.position = 0
      CURSOR.pack_into(self.map, 8, self.cycle << 32)
    start = HEADER.size + self.position
    LENGTH.pack_into(self.map, start, len(data))
    self.map[start+8:start+8+len(data)] = data
    self.position += length
    CURSOR.pack_into(self.map, 8, self.cycle << 32 | self.position)


@pytest.fixture(scope="module")
def library(tmp_path_factory):
  root = Path(__file__).resolve().parents[4]
  path = tmp_path_factory.mktemp("native") / "link_check_ring.so"
  subprocess.run(["c++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                  "-I", str(root / "msgq_repo"), str(Path(capture.__file__).with_name("ring_reader.cc")), "-o", str(path)],
                 check=True)
  return capture.ring_library(path)


def test_read_only_ring_wrap_and_reconnect(tmp_path, library):
  path = tmp_path / "can"
  writer = Publisher(path)
  for _ in range(3):
    writer.send(b"A" * 280)
  reader = library.link_check_open(os.fsencode(path), writer.capacity)
  assert reader
  buffer = capture.ctypes.create_string_buffer(512)
  writer.send(b"C" * 280)
  assert library.link_check_receive(reader, buffer, len(buffer)) == 280
  assert buffer[:280] == b"C" * 280
  assert library.link_check_receive(reader, buffer, len(buffer)) == 0
  assert CURSOR.unpack_from(writer.map, 0)[0] == 3
  assert writer.map[24:HEADER.size] == b"\x00" * (HEADER.size - 24)
  CURSOR.pack_into(writer.map, 16, 43)
  assert library.link_check_receive(reader, buffer, len(buffer)) == -errno.ESTALE
  library.link_check_close(reader)
  writer.map.close()


def test_reader_reports_overwritten_data_before_copy(tmp_path, library):
  path = tmp_path / "can"
  writer = Publisher(path)
  reader = library.link_check_open(os.fsencode(path), writer.capacity)
  for _ in range(8):
    writer.send(b"A" * 280)
  buffer = capture.ctypes.create_string_buffer(512)
  assert library.link_check_receive(reader, buffer, len(buffer)) == -errno.EOVERFLOW
  library.link_check_close(reader)
  writer.map.close()


def sample_context():
  return {"platform": "HYUNDAI_IONIQ_9", "selectedConnection": "adas", "recognition": "recognized",
          "pandaOffset": 0, "activeCameraScc": False, "settings": {}, "safety": []}


def test_flood_produces_bounded_partial_result(monkeypatch):
  now = time.monotonic()
  class Decoder:
    @staticmethod
    def read(_buffer, _size):
      return int(now * 1e9), True, [(1, 0x1A0, 32)] * 64

  class FloodRing:
    count = 0
    closed = False
    handle = True
    buffer = None

    def __init__(self, library, service):
      self.service = service

    def receive_size(self):
      self.count += 1
      return 1

    def receive(self):
      return None

    def close(self):
      self.closed = True

  monkeypatch.setattr(capture, "ReadOnlyRing", FloodRing)
  worker = capture.Capture(sample_context(), lambda _: None, None)
  worker.can_decoder = Decoder()
  worker.start = now - .001
  worker.budget.start()
  before = time.process_time()
  result = worker.run()
  cpu_ms = 1000 * (time.process_time() - before)
  print(f"flood CPU {cpu_ms:.2f} ms, resources {result['capture']['resources']}")
  assert validate_result(result)["status"] == "incomplete"
  assert {f["code"] for f in result["findings"]} >= {"capture_queue_limit"}
  assert worker.rings["can"].count == capture.MAX_BATCH + 1
  assert all(ring.closed for ring in worker.rings.values())
  assert len(worker.observations.signatures) == 1


def test_moving_budget_is_sticky_and_checked_before_next_batch(monkeypatch):
  cpu_clock = iter([1.0, 1.040, 1.051])
  monkeypatch.setattr(capture.time, "process_time", lambda: next(cpu_clock))
  budget = capture.Budget()
  budget.start()
  budget.check("unknown")
  with pytest.raises(capture.CaptureLimit, match="capture_cpu_limit"):
    budget.check("parked")


@pytest.mark.parametrize(("panda_present", "ignition", "reason"), [
  (False, None, "panda_unavailable"), (True, False, "ignition_off"), (True, True, "waiting_for_can"),
])
def test_ignition_wait_returns_distinct_results_at_deadline(monkeypatch, panda_present, ignition, reason):
  worker = capture.Capture(sample_context(), lambda _: None, None)
  now = [1.0]

  def tick(delay):
    now[0] += delay

  def batch(stamp):
    if panda_present:
      worker.panda_stamp = stamp
      worker.ignition = ignition

  monkeypatch.setattr(capture.time, "monotonic", lambda: now[0])
  monkeypatch.setattr(capture.time, "sleep", tick)
  monkeypatch.setattr(worker, "batch", batch)
  result = worker.run()
  assert 30 <= now[0] - 1 <= 30 + capture.POLL
  assert result["capture"]["durationMs"] == 0
  assert reason in {f["code"] for f in result["findings"]}
