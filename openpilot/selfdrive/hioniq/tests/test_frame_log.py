import builtins
import errno
import json
import shutil
import threading
import time
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import zstandard

from openpilot.selfdrive.hioniq import frame_log
from openpilot.selfdrive.hioniq.frame_log import FILENAME, FrameRecorder, InputRecorder, SegmentLocator

ROUTE = "0000002a--0123456789"
OTHER = "0000002b--abcdefabcd"


class Clock:
  def __init__(self) -> None:
    self.now = 1000.0

  def __call__(self) -> float:
    return self.now


def read_lines(path: Path) -> list[dict]:
  """Every complete line of every complete zstd frame; a torn last frame or line is skipped, as the player does."""
  data = path.read_bytes()
  reader = zstandard.ZstdDecompressor().stream_reader(data, read_across_frames=True)
  out = b""
  try:
    while chunk := reader.read(1 << 16):
      out += chunk
  except zstandard.ZstdError:
    pass
  lines = out.split(b"\n")
  return [json.loads(line) for line in lines[:-1] if line]


def frame(tick_ns, inputs=None):
  return SimpleNamespace(tick_ns=tick_ns, inputs=inputs)


class Env:
  def __init__(self, tmp_path: Path, **kwargs) -> None:
    self.root = tmp_path / "realdata"
    self.params = tmp_path / "params"
    self.root.mkdir(exist_ok=True)
    self.params.mkdir(exist_ok=True)
    self.clock = Clock()
    self.free = 100 * 1024 ** 3
    self.mono = 0
    locator = SegmentLocator(self.root, self.params, check_s=0.0, clock=self.clock)
    stamper = SegmentLocator(self.root, self.params, check_s=0.0, clock=self.clock)
    defaults = {"root": self.root, "meta": lambda: {"bridgeSource": "hioniq test"}, "locator": locator, "stamp_locator": stamper,
                "clock": self.clock,
                "wall_ns": lambda: int(self.clock.now * 1e9) + 1_700_000_000_000_000_000, "mono_ns": lambda: int(self.clock.now * 1e9),
                "thread_cpu": lambda: 0.0, "free_bytes": lambda _: self.free, "encode": lambda f, t: json.dumps({"t": t})}
    defaults.update(kwargs)
    self.rec = FrameRecorder(self.params, **defaults)

  def route(self, route: str = ROUTE) -> None:
    (self.params / "CurrentRoute").write_text(route)

  def segment(self, n: int, route: str = ROUTE) -> Path:
    path = self.root / f"{route}--{n}"
    path.mkdir()
    return path

  def feed(self, seconds: float, hz: int = 20) -> None:
    """The bridge's 20 Hz frames for `seconds`, with a writer pass each second."""
    for i in range(round(seconds * hz)):
      self.clock.now += 1 / hz
      self.mono = round(self.clock.now * hz) * (1_000_000_000 // hz)  # on the tick grid, as the bridge's reader is
      self.rec.offer(frame(self.mono))
      if (i + 1) % hz == 0:
        self.rec.step()


def test_records_at_10hz_into_the_current_segment(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(3.0)
  env.rec.close()
  lines = read_lines(seg / FILENAME)
  assert lines[0]["k"] == "header" and lines[0]["route"] == ROUTE and lines[0]["segment"] == 0
  assert lines[0]["schema"] == 1 and lines[0]["bridgeSource"] == "hioniq test" and not lines[0]["resumed"]
  frames = [line for line in lines if line["k"] == "frame"]
  assert len(frames) == 30  # 60 bridge frames at 20 Hz, every second one
  assert all(b["mono"] - a["mono"] == 100_000_000 for a, b in zip(frames, frames[1:], strict=False))
  assert [f["seq"] for f in frames] == list(range(30))
  assert all(f["drop"] == 0 and f["frame"]["t"] == f["mono"] for f in frames)
  assert lines[-1] == {**lines[-1], "k": "footer", "frames": 30, "dropped": 0, "reason": "stop"}


def test_rotation_follows_loggerd_and_short_segments(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg0 = env.segment(0)
  env.feed(2.0)
  seg1 = env.segment(1)  # a short segment: loggerd rotated after 2 s (ignition, reboot or a route split)
  env.feed(1.0)
  env.route(OTHER)  # a new route after a gap
  env.clock.now += 30
  seg_new = env.segment(0, OTHER)
  env.feed(1.0)
  env.rec.close()
  first, second, third = (read_lines(p / FILENAME) for p in (seg0, seg1, seg_new))
  assert first[-1]["reason"] == "segment" and second[-1]["reason"] == "segment" and third[-1]["reason"] == "stop"
  assert (second[0]["route"], second[0]["segment"]) == (ROUTE, 1)
  assert (third[0]["route"], third[0]["segment"]) == (OTHER, 0)
  monos = [line["mono"] for lines in (first, second, third) for line in lines if line["k"] == "frame"]
  assert monos == sorted(monos) and len(monos) == 40
  assert not (tmp_path / "realdata" / f"{ROUTE}--2").exists()  # never makes a folder


def test_frames_wait_for_the_segment_folder_and_are_never_lost(tmp_path):
  env = Env(tmp_path, pending_max=15)
  env.route()
  env.feed(1.0)  # CurrentRoute set, folder not made yet
  assert env.rec.state == "waiting" and not list(env.root.iterdir())
  env.feed(1.0)
  seg = env.segment(0)
  env.feed(1.0)
  env.rec.close()
  frames = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"]
  # 20 held, 15 kept: the first five are dropped and counted on the oldest one kept
  assert len(frames) == 25 and frames[0]["drop"] == 5 and sum(f["drop"] for f in frames) == 5


def test_drop_on_backpressure_never_blocks(tmp_path):
  env = Env(tmp_path, queue_max=3)
  env.route()
  seg = env.segment(0)
  started = time.monotonic()
  for i in range(8):
    env.rec.offer(frame(i * 100_000_000))  # 8 frames at 10 Hz, no writer pass: the queue holds 3
  assert time.monotonic() - started < 1.0  # no wait on the writer (loose: CI runs tests in parallel)
  assert env.rec.dropped_total == 5
  env.rec.step()
  env.rec.offer(frame(900_000_000))
  env.rec.close()
  lines = read_lines(seg / FILENAME)
  frames = [line for line in lines if line["k"] == "frame"]
  assert [f["mono"] for f in frames] == [0, 100_000_000, 200_000_000, 900_000_000]
  assert frames[-1]["drop"] == 5  # the gap says why it is there
  assert lines[-1]["dropped"] == 5


def test_offer_never_raises(tmp_path):
  env = Env(tmp_path)
  env.rec.offer(object())  # no tick_ns
  env.rec.wall_ns = None  # broken clock
  env.rec.offer(frame(1))
  assert env.rec._done


def test_disk_floor_stops_recording(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(1.0)
  env.free = 1024 ** 3  # below the 2 GB floor
  env.clock.now += frame_log.DISK_CHECK_S
  env.feed(1.0)
  assert env.rec.state == "disk"
  lines = read_lines(seg / FILENAME)
  assert lines[-1]["k"] == "footer" and lines[-1]["reason"] == "disk"
  size = (seg / FILENAME).stat().st_size
  env.feed(2.0)
  env.rec.close()
  assert (seg / FILENAME).stat().st_size == size


def test_low_disk_before_the_first_file(tmp_path):
  env = Env(tmp_path)
  env.free = 0
  env.route()
  seg = env.segment(0)
  env.feed(1.0)
  assert env.rec.state == "disk" and not (seg / FILENAME).exists()


def test_file_cap_skips_the_rest_of_the_segment(tmp_path):
  env = Env(tmp_path, file_cap=600)
  env.route()
  seg0 = env.segment(0)
  env.feed(3.0)
  assert env.rec.state == "full"
  assert read_lines(seg0 / FILENAME)[-1]["reason"] == "cap"
  seg1 = env.segment(1)
  env.feed(1.0)
  assert env.rec.state == "recording" and (seg1 / FILENAME).exists()


def test_idle_closes_and_a_restart_appends(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(1.0)
  for _ in range(6):  # no frames (parked, model stopped)
    env.clock.now += 1.0
    env.rec.step()
  assert env.rec.state == "idle"
  env.feed(1.0)
  env.rec.close()
  lines = read_lines(seg / FILENAME)
  kinds = [line["k"] for line in lines if line["k"] != "frame"]
  assert kinds == ["header", "footer", "header", "footer"]
  assert lines[11]["reason"] == "idle" and lines[12]["resumed"]


def test_truncated_file_keeps_every_complete_flush(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(3.0)  # header + 3 flushes, no footer: power cut
  path = seg / FILENAME
  whole = read_lines(path)
  data = path.read_bytes()
  path.write_bytes(data[:-7])  # the last flush torn mid-frame
  torn = read_lines(path)
  assert len(whole) == 31 and len(torn) == 21 and torn == whole[:21]


def decompress_all(path: Path) -> bytes:
  """The whole file as one stream, strictly: any torn or garbage frame raises."""
  return zstandard.ZstdDecompressor().stream_reader(path.read_bytes(), read_across_frames=True).read()


def test_restart_after_a_torn_batch_repairs_the_stream(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(3.0)  # header + 3 flushes, no footer: killed mid-write
  path = seg / FILENAME
  path.write_bytes(path.read_bytes()[:-7])  # the last batch torn mid-frame
  again = Env(tmp_path)  # the bridge restarts in the same segment
  again.clock.now = env.clock.now + 5
  again.feed(1.0)
  again.rec.close()
  lines = [json.loads(line) for line in decompress_all(path).split(b"\n") if line]  # the whole file decodes
  kinds = [line["k"] for line in lines]
  assert kinds.count("header") == 2 and kinds[-1] == "footer"
  second = [i for i, line in enumerate(lines) if line["k"] == "header"][1]
  assert lines[second]["resumed"] is True
  assert [line["seq"] for line in lines[1:second] if line["k"] == "frame"] == list(range(20))  # two whole batches survived
  assert sum(line["k"] == "frame" for line in lines[second:]) == 10  # and the new frames are reachable after them


def test_restart_after_garbage_or_a_half_header_cuts_to_the_last_whole_frame(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(2.0)
  path = seg / FILENAME
  whole = path.read_bytes()
  for tail in (b"\x28\xb5\x2f", b"\x00" * 5, b"not zstd at all"):
    path.write_bytes(whole + tail)
    again = Env(tmp_path)
    again.feed(1.0)
    again.rec.close()
    assert decompress_all(path).count(b'"k":"frame"') == 30  # 20 kept + 10 new, torn tail gone
    path.write_bytes(whole)


def test_frames_stay_in_the_segment_they_were_offered_in(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg_a = env.segment(0)
  env.feed(1.0)  # flushed: A's file is open
  for _ in range(10):  # 10 frames (100 ms apart) offered under A, not flushed yet
    env.clock.now += 0.1
    env.mono += 100_000_000
    env.rec.offer(frame(env.mono))
  env.route(OTHER)  # loggerd moves on to a new route and creates its first segment before the writer flushes
  seg_b = env.segment(0, OTHER)
  for _ in range(10):
    env.clock.now += 0.1
    env.mono += 100_000_000
    env.rec.offer(frame(env.mono))
  env.rec.step()
  env.rec.close()
  a, b = read_lines(seg_a / FILENAME), read_lines(seg_b / FILENAME)
  count_a = sum(line["k"] == "frame" for line in a)
  count_b = sum(line["k"] == "frame" for line in b)
  assert count_a == 10 + 10 and count_b == 10  # 10 flushed, 10 queued under A, 10 under B
  assert a[-1]["reason"] == "segment" and b[0]["route"] == OTHER
  assert max(line["mono"] for line in a if line["k"] == "frame") < min(line["mono"] for line in b if line["k"] == "frame")


def test_writer_thread_and_close(tmp_path):
  env = Env(tmp_path, flush_s=0.05)
  env.route()
  seg = env.segment(0)
  env.rec.start()
  for i in range(10):
    env.rec.offer(frame(i * 100_000_000))
  deadline = time.monotonic() + 2
  while not (seg / FILENAME).exists() and time.monotonic() < deadline:
    time.sleep(0.01)
  env.rec.close(timeout_s=2.0)
  assert not env.rec._thread.is_alive()
  lines = read_lines(seg / FILENAME)
  assert lines[-1]["reason"] == "stop" and sum(line["k"] == "frame" for line in lines) == 10


def test_own_cpu_limit(tmp_path):
  cpu = [0.0]
  env = Env(tmp_path, thread_cpu=lambda: cpu[0], cpu_window_s=10.0)
  env.route()
  env.segment(0)

  def burn():
    cpu[0] += 0.5  # half a core per one-second pass
  real_step = env.rec._step

  def step():
    burn()
    real_step()
  env.rec._step = step
  env.feed(12.0)
  assert env.rec.state == "cpu" and env.rec.cpu_s > 5


def test_locator(tmp_path):
  root, params = tmp_path / "realdata", tmp_path / "params"
  root.mkdir()
  params.mkdir()
  clock = Clock()
  loc = SegmentLocator(root, params, check_s=1.0, clock=clock)
  assert loc.current() is None
  (params / "CurrentRoute").write_text("../etc")
  clock.now += 1
  assert loc.current() is None
  (params / "CurrentRoute").write_text(ROUTE)
  for n in (0, 1, 2):
    (root / f"{ROUTE}--{n}").mkdir()
  (root / f"{ROUTE}--x").mkdir()
  (root / f"{OTHER}--9").mkdir()
  clock.now += 1
  assert loc.current() == (ROUTE, 2, root / f"{ROUTE}--2")
  (root / f"{ROUTE}--3").mkdir()
  assert loc.current()[1] == 2  # within check_s
  clock.now += 1
  assert loc.current()[1] == 3


def test_enabled(tmp_path):
  assert frame_log.enabled(tmp_path)
  (tmp_path / "HioniqFrameLog").write_text("0")
  assert not frame_log.enabled(tmp_path)
  assert frame_log.make_recorder(tmp_path) is None
  (tmp_path / "HioniqFrameLog").write_text("1")
  assert frame_log.enabled(tmp_path)


def ev(service, stamp, **values):
  return SimpleNamespace(logMonoTime=stamp, **{service: SimpleNamespace(**values)})


def xyz(n=3, z=0.5):
  return SimpleNamespace(x=[float(i) for i in range(n)], y=[0.1 * i for i in range(n)], z=[z] * n)


def model(stamp):
  meta = SimpleNamespace(laneChangeState="off", laneChangeDirection="none", desireState=[1.0] + [0.0] * 7, laneChangeProb=0.0)
  return ev("modelV2", stamp, frameId=stamp // 50, laneLines=[xyz() for _ in range(4)], laneLineProbs=[0.9, 0.8, float("nan"), 0.1],
            laneLineStds=[0.1] * 4, roadEdges=[xyz(), xyz()], roadEdgeStds=[0.2, 0.3], meta=meta)


def test_inputs_record_sources_raw_values_and_changes():
  rec = InputRecorder()
  tick = 10_000_000_000
  track = SimpleNamespace(trackId=33, dRel=40.0, yRel=1.0, vRel=-0.5, aRel=float("nan"), radarSource="front")
  events = {
    "modelV2": model(tick - 10), "carState": ev("carState", tick - 5, vEgo=10.0, leftBlinker=True, leftLaneLine=11),
    "liveTracks": ev("liveTracks", tick - 600_000_000, points=[track]),
    "liveCalibration": ev("liveCalibration", tick - 7, calStatus="calibrated", calPerc=100, rpyCalib=[0.0, 0.01, -0.02]),
    "carrotNavi": SimpleNamespace(logMonoTime=tick - 8, carrotNavi=SimpleNamespace(to_dict=lambda: {"nRoadLimitSpeed": 60, "x": float("inf")})),
  }
  first = rec.record({"tick_ns": tick, "events": events, "display": b'{"timestamp": 1}', "params": {"signalMode": 1}})
  assert first["src"]["carState"] == 0 and first["stale"] == ["liveTracks"]  # microseconds: 5 ns rounds to 0
  assert first["src"]["liveTracks"] == 600_000
  assert first["model"]["lanes"][0] == [[0.0, 0.1, 0.2], [0.5, 0.5, 0.5]]
  assert first["model"]["laneX"][0] == [0.0, 1.0, 2.0] and len(first["model"]["edgeX"]) == 2
  assert first["model"]["laneProbs"][2] is None and first["model"]["meta"]["desireState"][0] == 1.0
  assert first["tracks"] == [[33, 40.0, 1.0, -0.5, None, "front"]]
  assert first["calib"]["rpyCalib"] == [0.0, 0.01, -0.02] and first["car"]["leftLaneLine"] == 11
  assert first["carrotNavi"] == {"nRoadLimitSpeed": 60, "x": None}
  assert first["display"] == {"timestamp": 1} and first["params"] == {"signalMode": 1}
  json.dumps(first, allow_nan=False)
  # the next tick: same messages except the model; unchanged blocks are left out
  events["modelV2"] = model(tick + 50_000_000)
  second = rec.record({"tick_ns": tick + 100_000_000, "events": events, "display": b'{"timestamp": 1}', "params": {"signalMode": 1}})
  assert "model" in second and "car" in second
  assert "laneX" not in second["model"]  # the same grid: written once per file
  assert second["src"] == {"modelV2": 50_000}  # only the new message, 50 ms old
  assert not {"tracks", "calib", "carrotNavi", "display", "params"} & second.keys()
  rec.reset()  # a new file repeats them
  third = rec.record({"tick_ns": tick + 200_000_000, "events": events, "display": b'{"timestamp": 1}', "params": {"signalMode": 1}})
  assert {"tracks", "calib", "carrotNavi", "display", "params"} <= third.keys()


def test_inputs_block_error_keeps_the_rest():
  rec = InputRecorder()
  broken = SimpleNamespace(logMonoTime=1, modelV2=SimpleNamespace())  # a cereal without the fields
  out = rec.record({"tick_ns": 2, "events": {"modelV2": broken, "carState": ev("carState", 1, vEgo=1.0)}})
  assert out["model"] == {"error": "AttributeError"} and out["car"] == {"vEgo": 1.0}


def test_limits_match_the_bridge():
  from openpilot.selfdrive.hioniq.hioniq_bridge.live import LIMITS_NS
  assert frame_log.LIMITS_NS == {k: v for k, v in LIMITS_NS.items() if k not in ("carState", "modelV2")}


def test_recorded_v2_body_carries_v1():
  """Stripping the three diagnostics and setting version 1 gives exactly what a v1 client gets."""
  from openpilot.selfdrive.hioniq.diagnostics import CameraCalibration, DiagnosticFrame, Intent
  from openpilot.selfdrive.hioniq.hioniq_bridge.frame import CarStatus, Lead
  now = time.monotonic_ns()
  diag = DiagnosticFrame(t=1.5, vEgo=10.0, laneLines=(((0.0, 1.0), (10.0, 1.1)),), laneLineProbs=(0.9,), roadEdges=(),
                         path=((0.0, 0.0),), leads=(Lead(30.0, 0.0, -1.0, True),), car=CarStatus(gear="drive"),
                         camera_calibration=CameraCalibration(now - 1_000_000, "calibrated", 100),
                         intent=Intent(now - 1_000_000, "none", "none", None, 5.5), tick_ns=now, inputs={"events": {}})
  text = frame_log.wire_json(diag, now)
  assert text == replace(diag, protocol=2).to_json(now_ns=now)  # byte for byte what a v2 client gets at that moment
  v2 = json.loads(text)
  assert v2["version"] == 2 and v2["cameraCalibration"]["ageMs"] == 1 and v2["intent"]["ageMs"] == 1
  v1 = {k: v for k, v in v2.items() if k not in ("plannerSignal", "cameraCalibration", "intent")} | {"version": 1}
  assert v1 == json.loads(diag.to_json())
  assert "tick_ns" not in v2 and "inputs" not in v2
  assert {f.name for f in fields(diag)} >= {"tick_ns", "inputs"}


def test_broadcaster_offers_every_frame_to_the_recorder():
  from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster
  got = []
  out = DiagnosticBroadcaster("token", SimpleNamespace(offer=got.append))
  marker = frame(5)
  out.offer(marker, 0.0)  # no client connected
  assert got == [marker]


@pytest.mark.parametrize("hz", [10, 20])
def test_writer_cost(tmp_path, hz):
  """Rough local cost of one writer pass over a second of realistic frames (the device is several times slower)."""
  env = Env(tmp_path, hz=hz, encode=lambda f, t: json.dumps({"t": t, "laneLines": [[[i, 0.1 * i] for i in range(33)]] * 4}))
  env.route()
  seg = env.segment(0)
  events = {"modelV2": model(1), "carState": ev("carState", 1, vEgo=10.0)}
  started = time.process_time()
  for i in range(hz * 10):
    env.rec.offer(frame(i * 1_000_000_000 // hz, {"tick_ns": i, "events": {**events, "modelV2": model(i + 1)}}))
    if (i + 1) % hz == 0:
      env.rec.step()
  env.rec.close()
  per_second = (time.process_time() - started) / 10
  size = (seg / FILENAME).stat().st_size
  print(f"\n{hz} Hz: {per_second * 1000:.1f} ms CPU per second, {size * 6 / 1024:.0f} KiB per minute")
  assert per_second < 0.5  # a sanity bound only; the measured numbers are in the report


def test_signal_handler_closes_the_recorder(monkeypatch):
  from openpilot.selfdrive.hioniq import bridged
  handlers, closed, exits = {}, [], []
  monkeypatch.setattr(bridged.signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
  monkeypatch.setattr(bridged.os, "_exit", exits.append)
  params = SimpleNamespace(remove=lambda key: None)
  bridged._exit_on_signal(params, lambda: False, lambda: SimpleNamespace(close=closed.append))
  handlers[bridged.signal.SIGINT](2, None)
  assert closed == [bridged.RECORDER_CLOSE_S] and exits == [0]


def test_threads_offer_while_writing(tmp_path):
  """offer from one thread while the writer runs on another: nothing lost but the counted drops."""
  env = Env(tmp_path, flush_s=0.01, queue_max=1000)
  env.route()
  seg = env.segment(0)
  env.rec.start()

  def produce():
    for i in range(500):
      env.rec.offer(frame(i * 100_000_000))
  t = threading.Thread(target=produce)
  t.start()
  t.join()
  env.rec.close(timeout_s=5.0)
  frames = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"]
  assert len(frames) + env.rec.dropped_total == 500


def test_a_read_error_on_a_valid_log_never_truncates_it(tmp_path, monkeypatch):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(3.0)
  env.rec.close()
  path = seg / FILENAME
  before = path.read_bytes()
  real_open = builtins.open

  def flaky(file, mode="r", *args, **kwargs):
    if Path(file) == path and "r" in mode:
      raise OSError(errno.EIO, "Input/output error")  # the write-only open worked; reading it back does not
    return real_open(file, mode, *args, **kwargs)
  monkeypatch.setattr(builtins, "open", flaky)
  again = Env(tmp_path)
  again.clock.now = env.clock.now + 5
  again.feed(1.0)
  assert again.rec.state == "unreadable" and not again.rec._done  # this segment is skipped, the recorder lives on
  seg1 = again.segment(1)
  again.feed(1.0)
  again.rec.close()
  monkeypatch.setattr(builtins, "open", real_open)
  assert path.read_bytes() == before  # every completed batch is still there, nothing appended
  assert [line["k"] for line in read_lines(seg1 / FILENAME)][0] == "header"  # and the next segment records


def test_a_frame_offered_after_a_route_switch_is_not_stamped_with_the_old_route(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg_a = env.segment(0)
  env.feed(1.0)
  env.rec.stamp_locator = SegmentLocator(env.root, env.params, check_s=1.0, clock=env.clock)  # the real default: cached for 1 s
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))  # the stamper looks under A and caches it
  env.route(OTHER)  # loggerd starts route B and its first segment right away
  seg_b = env.segment(0, OTHER)
  env.clock.now += 0.1  # well inside the stamper's second
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))
  env.rec.step()
  env.rec.close()
  a, b = read_lines(seg_a / FILENAME), read_lines(seg_b / FILENAME)
  assert sum(line["k"] == "frame" for line in a) == 10 + 1
  assert [line["mono"] for line in b if line["k"] == "frame"] == [env.mono]  # not in A


def test_a_frame_offered_after_a_switch_waits_for_the_new_folder(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg_a = env.segment(0)
  env.feed(1.0)
  env.rec.stamp_locator = SegmentLocator(env.root, env.params, check_s=1.0, clock=env.clock)
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))
  env.route(OTHER)  # B's folder does not exist yet
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))
  late = env.mono
  env.rec.step()
  seg_b = env.segment(0, OTHER)
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))
  env.rec.step()
  env.rec.close()
  a, b = read_lines(seg_a / FILENAME), read_lines(seg_b / FILENAME)
  assert sum(line["k"] == "frame" for line in a) == 10 + 1
  assert [line["mono"] for line in b if line["k"] == "frame"][0] == late


def test_a_stale_writer_cache_never_moves_a_frame_to_the_old_route(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg_a = env.segment(0)
  env.feed(1.0)  # flushed under A
  env.rec.locator = SegmentLocator(env.root, env.params, check_s=1.0, clock=env.clock)  # the real default
  assert env.rec.locator.current()[0] == ROUTE  # the writer's cache now says A
  env.route(OTHER)  # route B starts; its first folder is not there yet
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))
  late = env.mono
  env.rec.step()  # inside the cache window: it still says A
  assert sum(line["k"] == "frame" for line in read_lines(seg_a / FILENAME)) == 10  # the B frame is not in A
  seg_b = env.segment(0, OTHER)
  env.rec.step()
  env.rec.close()
  assert sum(line["k"] == "frame" for line in read_lines(seg_a / FILENAME)) == 10
  assert [line["mono"] for line in read_lines(seg_b / FILENAME) if line["k"] == "frame"] == [late]


def test_a_frame_whose_stamped_folder_vanished_is_held_then_dropped_never_relabelled(tmp_path):
  env = Env(tmp_path, pending_max=3)
  env.route()
  seg_a = env.segment(0)
  for _ in range(5):
    env.clock.now += 0.1
    env.mono += 100_000_000
    env.rec.offer(frame(env.mono))  # stamped with route A, segment 0
  shutil.rmtree(seg_a)  # cleaned up before the flush
  env.route(OTHER)
  seg_b = env.segment(0, OTHER)
  env.rec.step()
  env.rec.close()
  assert env.rec.state != "error"
  assert not (seg_b / FILENAME).exists()  # not written under route B's header
  assert env.rec.dropped_total == 2 and len(env.rec._pending) == 3  # held up to the limit, the older two dropped and counted


def test_the_header_carries_the_privacy_statement(tmp_path):
  env = Env(tmp_path)
  env.route()
  seg = env.segment(0)
  env.feed(1.0)
  env.rec.close()
  header = read_lines(seg / FILENAME)[0]
  assert header["privacy"] == frame_log.PRIVACY
  assert "unredacted" in header["privacy"] and "uploader" in header["privacy"]


def test_frames_offered_before_the_route_is_set_join_the_first_segment(tmp_path):
  env = Env(tmp_path)  # CurrentRoute not set yet: startup
  env.mono += 100_000_000
  env.clock.now += 0.1
  env.rec.offer(frame(env.mono))
  first = env.mono
  env.route()
  seg = env.segment(0)
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))
  second = env.mono
  env.rec.close()
  frames = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"]
  assert [f["mono"] for f in frames] == [first, second]  # the startup frame is not stranded


def test_the_log_keeps_the_payload_a_v2_client_was_sent(tmp_path):
  """A planner signal 999 ms old at the reader tick is dropped by the live payload serialized 1.5 ms later: the log
  carries what the client got, not a tick-time body that still has it."""
  import asyncio
  from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster, DiagnosticFrame, PlannerSignal
  tick = time.monotonic_ns()
  diag = DiagnosticFrame(t=1.0, vEgo=10.0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=(),
                         planner_signal=PlannerSignal(tick - 999_000_000, "red", False, None), tick_ns=tick, inputs={})
  assert "plannerSignal" in frame_log.wire_json(diag, tick)  # tick-time serialization keeps it
  env = Env(tmp_path, encode=frame_log.wire_json)
  env.route()
  seg = env.segment(0)
  env.mono = tick
  out = DiagnosticBroadcaster("t", env.rec)
  sent = []

  class WS:
    async def send_str(self, text):
      sent.append(text)

  async def scenario():
    out.v2.add(WS())
    out.offer(diag, time.monotonic())
    await asyncio.sleep(0)  # the sender task serializes now, after the tick
    await asyncio.sleep(0)
    await out.v2.close(0.5)
  real = time.monotonic_ns
  try:
    time.monotonic_ns = lambda: tick + 1_500_000  # send time: 1.5 ms after the tick
    asyncio.run(scenario())
  finally:
    time.monotonic_ns = real
  assert sent and "plannerSignal" not in sent[0]  # the live payload omitted it at the cutoff
  env.clock.now += 0.1
  env.rec.step()
  env.rec.close()
  body = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"][0]["frame"]
  assert "plannerSignal" not in body and body == json.loads(sent[0])


def test_the_tap_ignores_frames_the_log_does_not_hold(tmp_path):
  env = Env(tmp_path)
  env.rec.sent(frame(123), "{}")
  env.rec.sent(object(), "{}")
  assert len(env.rec._wire) == 0


def test_a_failed_send_tells_the_log_nothing(tmp_path):
  """The tap runs after send_str returns: a peer whose send raises must not decide what the replay shows."""
  import asyncio
  from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster, DiagnosticFrame
  tick = time.monotonic_ns()
  diag = DiagnosticFrame(t=1.0, vEgo=10.0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=(),
                         planner_signal=None, tick_ns=tick, inputs={})
  env = Env(tmp_path)
  env.rec.offer(diag)
  out = DiagnosticBroadcaster("t", env.rec)

  class Gone:
    async def send_str(self, text):
      raise ConnectionResetError

  async def scenario():
    out.v2.add(Gone())
    out.offer(diag, time.monotonic())
    await out.v2.close(0.5)
  asyncio.run(scenario())
  assert env.rec._wire._by_tick == {tick: None}  # still wanted, nothing kept from the dead peer


def test_frames_the_writer_skips_leave_nothing_behind(tmp_path):
  env = Env(tmp_path, file_cap=600)
  env.route()
  env.segment(0)
  for _ in range(4):  # the segment goes over the cap, then frames keep coming and being sent
    env.feed(1.0)
    for tick in list(env.rec._wire._by_tick):
      env.rec.sent(frame(tick), '{"wire":1}')
  env.feed(1.0)
  assert env.rec.state == "full"
  assert len(env.rec._wire) == 0 and not env.rec._queue  # skipped frames are released with their payloads


def test_a_payload_arriving_while_the_writer_encodes_is_not_kept(tmp_path):
  holder = {}

  def encode(f, t):
    holder["rec"].sent(f, '{"wire":1}')  # the send lands after the writer has taken the tick's slot
    return json.dumps({"t": t})
  env = Env(tmp_path, encode=encode)
  holder["rec"] = env.rec
  env.route()
  seg = env.segment(0)
  env.feed(1.0)
  env.rec.close()
  frames = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"]
  assert frames and all("t" in f["frame"] for f in frames)  # the tick-time body, whole
  assert len(env.rec._wire) == 0


def _v2_frame(tick):
  from openpilot.selfdrive.hioniq.diagnostics import DiagnosticFrame, PlannerSignal
  return DiagnosticFrame(t=1.0, vEgo=10.0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=(),
                         planner_signal=PlannerSignal(tick - 999_000_000, "red", False, None), tick_ns=tick, inputs={})


def _send_to(peers, env, diag, tick, between=None):
  """Offers `diag` to a DiagnosticBroadcaster with these v2 peers, send time 1.5 ms after the tick (the signal has expired)."""
  import asyncio
  from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster
  out = DiagnosticBroadcaster("t", env.rec)

  async def scenario():
    for peer in peers:
      out.v2.add(peer)
    out.offer(diag, time.monotonic())
    await asyncio.sleep(0.05)
    if between:
      between()
    await out.v2.close(1.0)
  real = time.monotonic_ns
  try:
    time.monotonic_ns = lambda: tick + 1_500_000
    asyncio.run(scenario())
  finally:
    time.monotonic_ns = real


def test_a_send_that_fails_after_a_writer_pass_never_reaches_the_log(tmp_path):
  import asyncio
  tick = time.monotonic_ns()
  diag = _v2_frame(tick)
  env = Env(tmp_path, encode=frame_log.wire_json)
  env.route()
  seg = env.segment(0)
  env.mono = tick

  class Dies:
    async def send_str(self, text):
      await asyncio.sleep(0.1)  # the writer flushes while this send is still pending ...
      raise ConnectionResetError  # ... and then it fails: no client got the bytes

  def writer_pass():
    env.clock.now += 0.1
    env.rec.step()
  _send_to([Dies()], env, diag, tick, between=writer_pass)
  env.rec.close()
  body = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"][0]["frame"]
  assert "plannerSignal" in body  # the tick-time body: nobody received the send-time one


def test_a_failed_peer_never_erases_another_peers_payload(tmp_path):
  import asyncio
  tick = time.monotonic_ns()
  diag = _v2_frame(tick)
  env = Env(tmp_path, encode=frame_log.wire_json)
  env.route()
  seg = env.segment(0)
  env.mono = tick
  got = []

  class Ok:
    async def send_str(self, text):
      got.append(text)

  class Dies:
    async def send_str(self, text):
      await asyncio.sleep(0.02)  # fails after the good peer finished: the same body, so equality would have matched
      raise ConnectionResetError
  _send_to([Ok(), Dies()], env, diag, tick)
  env.clock.now += 0.1
  env.rec.step()
  env.rec.close()
  body = [line for line in read_lines(seg / FILENAME) if line["k"] == "frame"][0]["frame"]
  assert got and "plannerSignal" not in got[0] and body == json.loads(got[0])


def test_the_disk_guard_stopping_the_writer_is_not_undone_by_a_later_group(tmp_path):
  calls = []

  def free(_):
    calls.append(1)
    return 0 if len(calls) == 1 else 100 * 1024 ** 3  # full at the first group's check, space freed by the second's

  env = Env(tmp_path, free_bytes=free)
  env.route()
  seg0 = env.segment(0)
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))  # stamped for segment 0
  seg1 = env.segment(1)
  env.clock.now += 0.1
  env.mono += 100_000_000
  env.rec.offer(frame(env.mono))  # stamped for segment 1: a second group in the same pass
  env.rec.step()
  assert env.rec.state == "disk" and env.rec._done
  assert not (seg0 / FILENAME).exists() and not (seg1 / FILENAME).exists()
  assert env.rec._file is None and len(env.rec._wire) == 0
