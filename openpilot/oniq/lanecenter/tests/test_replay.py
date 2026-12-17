"""The replay tool on synthetic logs (stock 1.x and fork 0.x): it finds the bias it was given, both the descriptive
known bias and the estimator's, reads the camera lines from bus 0 only, and keeps a route's segments in order."""
import tempfile
from pathlib import Path

from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.compat import logs
from openpilot.oniq.compat.view import SERVICE_RENAMES
from openpilot.oniq.lanecenter.estimator import DT
from openpilot.oniq.lanecenter.oem import ADDR, BUS
from openpilot.oniq.lanecenter.replay import extract, extract_cached, replay_records, segment_logs, summary
from openpilot.oniq.lanecenter.tests.helpers import LINE_X, fr_cmr_03, isclose


def _event(schema, mono: int, which: str, size: int | None = None):
  e = schema.Event.new_message()
  e.logMonoTime = mono
  e.valid = True
  return e, (e.init(which) if size is None else e.init(which, size))


def _segment(schema, version: str, seconds: float, offset: float, t0: float = 0.0, cam_offset: float | None = None,
             wrong_bus_offset: float | None = None) -> bytes:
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
    e, cs = _event(schema, mono - 5_000_000, "carState")
    cs.vEgo = 20.0
    out.append(e)
    e, cc = _event(schema, mono - 5_000_000, "carControl")
    cc.latActive = True
    out.append(e)
    if i % 5 == 0:
      e, cal = _event(schema, mono - 10_000_000, cal_name)
      cal.calStatus = "calibrated"
      cal.rpyCalib = [0.0, 0.0, 0.0]
      out.append(e)
    e, can = _event(schema, mono - 20_000_000, "can", 2)
    frames = ((BUS, cam), (130, cam if wrong_bus_offset is None else wrong_bus_offset))
    for k, (src, o) in enumerate(frames):
      can[k].address = ADDR
      can[k].src = src
      can[k].dat = fr_cmr_03(-1.8 - o, 1.8 - o, i % 256)
    out.append(e)
    e, m = _event(schema, mono, "modelV2")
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
      assert len(list(cache.glob("*.pkl"))) == 2 and [len(x) for x in first] == [len(x) for x in again]
      r = replay_records("r", [extract(f) for f in files])
      assert r.learner is not None and r.learner.runs == 11  # each segment is its own stretch (60 s apart)
