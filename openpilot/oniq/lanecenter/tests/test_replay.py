"""The replay tool on synthetic logs (stock 1.x and fork 0.x): it finds the bias it was given, both the descriptive
known bias and the estimator's, reads the camera lines from bus 0 only, and keeps a route's segments in order."""
import gzip
import json
import pickle
import tempfile
import threading
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.compat import logs
from openpilot.oniq.compat.view import SERVICE_RENAMES
from openpilot.oniq.lanecenter.estimator import DT
from openpilot.oniq.lanecenter.oem import ADDR, BUS
from openpilot.oniq.lanecenter import replay
from openpilot.oniq.lanecenter.replay import extract, extract_cached, replay_records, segment_logs, summary
from openpilot.oniq.lanecenter.tests.helpers import LINE_X, fr_cmr_03, isclose


def _event(schema, mono: int, which: str, size: int | None = None, invalid: tuple = ()):
  e = schema.Event.new_message()
  e.logMonoTime = mono
  e.valid = which not in invalid
  return e, (e.init(which) if size is None else e.init(which, size))


def _segment(schema, version: str, seconds: float, offset: float, t0: float = 0.0, cam_offset: float | None = None,
             wrong_bus_offset: float | None = None, invalid: tuple = ()) -> bytes:
  """A calibrated openpilot-steered straight at 72 km/h, the car `offset` m right of centre (model and camera)."""
  cal_name = "extrinsicsCalibration"
  if not version.startswith("1."):
    cal_name = {stock: fork for fork, stock in SERVICE_RENAMES.items()}[cal_name]
  cam = offset if cam_offset is None else cam_offset
  out = []
  e, init = _event(schema, 1, "initData")
  init.version = version
  out.append(e)
  for i in range(int(seconds / DT)):
    t = 10.0 + t0 + i * DT  # log time must stay positive with the inputs logged just before the model
    mono = int(t * 1e9) + 2
    e, cs = _event(schema, mono - 5_000_000, "carState", invalid=invalid)
    cs.vEgo = 20.0
    out.append(e)
    e, cc = _event(schema, mono - 5_000_000, "carControl", invalid=invalid)
    cc.latActive = True
    out.append(e)
    if i % 5 == 0:
      e, cal = _event(schema, mono - 10_000_000, cal_name, invalid=invalid)
      cal.calStatus = "calibrated"
      cal.rpyCalib = [0.0, 0.0, 0.0]
      out.append(e)
    e, can = _event(schema, mono - 20_000_000, "can", 2, invalid=invalid)
    frames = ((BUS, cam), (130, cam if wrong_bus_offset is None else wrong_bus_offset))
    for k, (src, o) in enumerate(frames):
      can[k].address = ADDR
      can[k].src = src
      can[k].dat = fr_cmr_03(-1.8 - o, 1.8 - o, i % 256)
    out.append(e)
    e, m = _event(schema, mono, "modelV2", invalid=invalid)
    m.init("laneLines", 4)
    for k, y in enumerate((-5.4, -1.8 - offset, 1.8 - offset, 5.4)):
      m.laneLines[k].x = LINE_X.tolist()
      m.laneLines[k].y = [y] * len(LINE_X)
    m.laneLineProbs = [0.5, 0.95, 0.95, 0.5]
    m.laneLineStds = [0.3, 0.1, 0.1, 0.3]
    out.append(e)
  return b"".join(e.to_bytes() for e in out)


class TestReplay(OpenpilotTestCase):
  def write(self, root: Path, route: str, segs: list[bytes]) -> str:
    for n, data in enumerate(segs):
      d = root / f"{route}--{n}"
      d.mkdir(parents=True)
      (d / "rlog").write_bytes(data)
    return str(root / route)

  def test_stock_and_fork_logs_find_the_bias(self):
    for schema, version in ((logs.stock_schema(), "1.0"), (logs.fork_schema(), "0.11.1")):
      with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
        prefix = self.write(Path(tmp), "00000001--abcdef0123", [_segment(schema, version, 30, -0.08, cam_offset=-0.07)])
        r = replay_records("r", [extract(p) for p in segment_logs(prefix)])
        s = summary(r)
        assert isclose(s["known_bias_cm"], -8.0, 0.01) and isclose(s["known_oem_cm"], -7.0, 0.5)
        assert s["anchor_frames"] > 0 and s["eligible_frames"] > 0
        assert isclose(s["estimate_cm"], -8.0, 0.01) and isclose(s["estimate_oem_cm"], -7.0, 0.5)
        assert s["bad_crc"] == 0 and s["windows"].get("accepted", 0) > 0

  def test_forwarded_copy_is_ignored(self):
    with tempfile.TemporaryDirectory() as tmp:
      # the bus-130 copy says the car is far right; only bus 0 counts, so the camera still agrees with the model
      prefix = self.write(Path(tmp), "00000001--abcdef0123",
                          [_segment(logs.stock_schema(), "1.0", 30, -0.08, wrong_bus_offset=0.5)])
      s = summary(replay_records("r", [extract(p) for p in segment_logs(prefix)]))
      assert isclose(s["estimate_oem_cm"], -8.0, 0.5) and s["windows"].get("accepted", 0) > 0

  def test_segments_in_order_and_cache(self):
    with tempfile.TemporaryDirectory() as tmp:
      schema = logs.stock_schema()
      segs = [_segment(schema, "1.0", 20, -0.08, t0=60.0 * n) for n in range(11)]
      prefix = self.write(Path(tmp), "00000001--abcdef0123", segs)
      files = segment_logs(prefix)
      assert [f.parent.name.rsplit("--", 1)[1] for f in files] == [str(n) for n in range(11)]  # 10 after 9
      cache = Path(tmp) / "cache"
      first = [extract_cached(f, cache) for f in files[:2]]
      again = [extract_cached(f, cache) for f in files[:2]]
      assert len(list(cache.glob("*.json.gz"))) == 2 and first == again == [extract(f) for f in files[:2]]
      r = replay_records("r", [extract(f) for f in files])
      assert r.learner is not None and r.learner.runs == 11  # each segment is its own stretch (60 s apart)


class TestReviewR1Replay(OpenpilotTestCase):
  write = TestReplay.write

  def test_cache_file_is_data_never_code(self):
    # replay.py:87 -- a cache file someone else put there must not run anything
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      prefix = self.write(root, "00000001--abcdef0123", [_segment(logs.stock_schema(), "1.0", 10, -0.08)])
      seg = segment_logs(prefix)[0]
      cache = root / "cache"
      extract_cached(seg, cache)
      (f,) = cache.glob("*.json.gz")
      marker = root / "pwned"

      class Evil:
        def __reduce__(self):
          return (Path.touch, (marker,))

      for payload in (pickle.dumps(Evil()), gzip.compress(pickle.dumps(Evil())), gzip.compress(b'{"not": "an extract"}'),
                      b"", gzip.compress(b"[[1.0, \"model\", true]]")):
        f.write_bytes(payload)
        assert extract_cached(seg, cache) == extract(seg) and not marker.exists()
        assert json.loads(gzip.decompress(f.read_bytes())) == extract(seg)  # rewritten

  def test_concurrent_misses_do_not_collide(self):
    # replay.py:90 -- two replays of one segment, both missing before either renames
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      prefix = self.write(root, "00000001--abcdef0123", [_segment(logs.stock_schema(), "1.0", 10, -0.08)])
      seg = segment_logs(prefix)[0]
      cache = root / "cache"
      real = replay.extract
      both = threading.Barrier(2)

      def slow(path):
        recs = real(path)
        both.wait(5)
        return recs

      results, errors = [], []

      def go():
        try:
          results.append(extract_cached(seg, cache))
        except Exception as e:
          errors.append(e)

      with mock.patch.object(replay, "extract", side_effect=slow):
        threads = [threading.Thread(target=go) for _ in range(2)]
        for t in threads:
          t.start()
        for t in threads:
          t.join(30)
      assert errors == [] and len(results) == 2 and results[0] == results[1] == real(seg)
      assert len(list(cache.glob("*.json.gz"))) == 1 and list(cache.glob("*.tmp")) == []

  def run_main(self, argv: list[str]) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
      out = Path(tmp) / "out.json"
      with redirect_stdout(StringIO()):
        replay.main(argv + ["--jobs", "2", "--json", str(out)])
      return json.loads(out.read_text())

  def test_two_selections_of_one_route_stay_two_inputs(self):
    # replay.py:256 -- drive:0-1 and drive:2-3 were both replayed as 2-3
    with tempfile.TemporaryDirectory() as tmp:
      schema = logs.stock_schema()
      segs = [_segment(schema, "1.0", 30, o, t0=60.0 * n) for n, o in enumerate((-0.08, -0.08, -0.02, -0.02))]
      prefix = self.write(Path(tmp), "00000001--abcdef0123", segs)
      out = self.run_main([prefix + ":0-1", prefix + ":2-3", "--chain"])
    a, b = out["routes"]
    assert a["route"].endswith(":0-1") and b["route"].endswith(":2-3")
    assert isclose(a["estimate_cm"], -8.0, 0.01) and isclose(b["estimate_cm"], -2.0, 0.01)
    assert out["chain"][1]["runs"] == a["runs"] + b["runs"] == 4

  def test_chain_carries_one_learner_across_routes(self):
    # replay.py:264 -- the CLI --chain path over two distinct routes
    with tempfile.TemporaryDirectory() as tmp:
      schema = logs.stock_schema()
      r1 = self.write(Path(tmp) / "a", "00000001--abcdef0123", [_segment(schema, "1.0", 30, -0.08)])
      r2 = self.write(Path(tmp) / "b", "00000002--abcdef0123", [_segment(schema, "1.0", 30, -0.04)])
      out = self.run_main([r1, r2, "--chain"])
    (s1, s2), (c1, c2) = out["routes"], out["chain"]
    assert c1["n_windows"] == s1["n_windows"] > 0 and c1["estimate_cm"] == s1["estimate_cm"]
    assert c2["n_windows"] == s1["n_windows"] + s2["n_windows"] and c2["runs"] == s1["runs"] + s2["runs"]
    assert -8.0 < c2["estimate_cm"] < -4.0 and isclose(s2["estimate_cm"], -4.0, 0.01)
    assert c2["trace"][0][3] == s1["n_windows"] + 1  # the second route's first window adds to the first route's

  def test_invalid_inputs_are_absent_as_in_the_daemon(self):
    for which in ("carState", "carControl", "modelV2", "extrinsicsCalibration", "can"):
      with self.subTest(which=which), tempfile.TemporaryDirectory() as tmp:
        prefix = self.write(Path(tmp), "00000001--abcdef0123",
                            [_segment(logs.stock_schema(), "1.0", 30, -0.08, invalid=(which,))])
        s = summary(replay_records("r", [extract(p) for p in segment_logs(prefix)]))
        assert s["eligible_frames"] == 0 and s["n_windows"] == 0, s["reasons"]


class TestReviewR2Replay(OpenpilotTestCase):
  """replay.py:88 and :105 -- a damaged or hand-made cache entry is a miss: rebuilt from the log, never a crash."""
  write = TestReplay.write

  def cached(self, root: Path):
    prefix = self.write(root, "00000001--abcdef0123", [_segment(logs.stock_schema(), "1.0", 10, -0.08)])
    seg = segment_logs(prefix)[0]
    cache = root / "cache"
    fresh = extract_cached(seg, cache)
    (f,) = cache.glob("*.json.gz")
    return seg, cache, f, fresh

  def check_rebuilt(self, seg, cache, f, fresh):
    recs = extract_cached(seg, cache)
    assert recs == fresh
    summary(replay_records("r", [recs]))  # and it replays
    assert json.loads(gzip.decompress(f.read_bytes())) == fresh

  def test_malformed_payloads_are_rebuilt(self):
    with tempfile.TemporaryDirectory() as tmp:
      seg, cache, f, fresh = self.cached(Path(tmp))
      model = next(r for r in fresh if r[1] == "model")[3]
      bad = [
        [[1.0, "model", True, None]],  # the reviewer's entry
        [[1.0, "model", True, {**model, "laneLines": None}]],
        [[1.0, "model", True, {**model, "laneLines": [{"x": [0.0], "y": ["a"]}]}]],
        [[1.0, "model", True, {**model, "action": {}}]],
        [[1.0, "model", True, {k: v for k, v in model.items() if k != "meta"}]],
        [[1.0, "cs", True, {"vEgo": "fast", "steeringPressed": False, "leftBlinker": False, "rightBlinker": False}]],
        [[1.0, "cs", True, {"vEgo": 1.0}]],
        [[1.0, "cc", True, {"latActive": 1}]],
        [[1.0, "cal", True, {"calStatus": True, "rpyCalib": [0.0, 0.0, 0.0]}]],
        [[1.0, "cal", True, {"calStatus": 1, "rpyCalib": [0.0, None, 0.0]}]],
        [[1.0, "can", True, [0, "zz"]]],
        [[1.0, "can", True, [0]]],
        [[1.0, "can", True, ["0", "00"]]],
        [[1.0, "can", "yes", [0, "00"]]],
        [[True, "cc", True, {"latActive": True}]],
        {"not": "a list"},
      ]
      for recs in bad:
        with self.subTest(recs=str(recs)[:60]):
          f.write_bytes(gzip.compress(json.dumps(recs).encode()))
          self.check_rebuilt(seg, cache, f, fresh)

  def test_numbers_that_do_not_fit_a_float_are_rebuilt(self):
    # replay.py:100 (review r3) -- carState vEgo 10**309 with carControl invalid: float() would overflow in build_frame
    with tempfile.TemporaryDirectory() as tmp:
      seg, cache, f, fresh = self.cached(Path(tmp))
      recs = json.loads(gzip.decompress(f.read_bytes()))
      for r in recs:
        if r[1] == "cs":
          r[3]["vEgo"] = 10**309
        elif r[1] == "cc":
          r[2] = False
      f.write_bytes(gzip.compress(json.dumps(recs).encode()))
      self.check_rebuilt(seg, cache, f, fresh)
      for key, value in (("laneLineProbs", [10**309]), ("laneLineStds", [1])):
        recs = json.loads(gzip.decompress(f.read_bytes()))
        next(r for r in recs if r[1] == "model")[3][key] = value
        f.write_bytes(gzip.compress(json.dumps(recs).encode()))
        self.check_rebuilt(seg, cache, f, fresh)

  def test_corrupt_deflate_is_rebuilt(self):
    # the reviewer's case: a standard gzip header, byte 10 low three bits set to 111 (a reserved DEFLATE block type)
    with tempfile.TemporaryDirectory() as tmp:
      seg, cache, f, fresh = self.cached(Path(tmp))
      data = bytearray(f.read_bytes())
      assert data[:3] == b"\x1f\x8b\x08" and data[3] == 0  # no optional header fields: byte 10 starts the DEFLATE data
      data[10] |= 0b111
      f.write_bytes(bytes(data))
      self.check_rebuilt(seg, cache, f, fresh)
      for damage in (lambda d: d[:len(d) // 2], lambda d: d[:-4] + b"\0\0\0\0", lambda d: d[:12]):
        f.write_bytes(damage(f.read_bytes()))
        self.check_rebuilt(seg, cache, f, fresh)
