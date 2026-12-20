"""The replay tool on synthetic logs (stock 1.x and fork 0.x): a lever flick on a free lane is a start, it lines up with
the log to the same side, and the helper's timers follow log time when the model is sampled sparsely (qlog)."""
import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.lanechange.cancel_replay import audit
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.oniq.compat import logs
from openpilot.oniq.lanechange.lever import BSD_HOLD_SEC
from openpilot.oniq.lanechange.replay import replay, report, segment_files

N_T = len(ModelConstants.T_IDXS)


def _event(schema, mono: int, which: str):
  e = schema.Event.new_message()
  e.logMonoTime = mono
  e.valid = True
  return e, e.init(which)


def _route(schema=None, version="1.0", frames=60, lamp_from=30, period=1, logged_start=None, logged_side="left",
           bsd_frames=()) -> bytes:
  """A straight drive at 72 km/h with a free left lane; the left lamp from `lamp_from`. One sample every `period` model
  frames (1: rlog 20 Hz, 4: qlog 5 Hz). `logged_start`: the frame the logged run started its change to `logged_side`."""
  schema = schema or logs.stock_schema()
  out = []
  e, init = _event(schema, 1, "initData")
  init.version = version
  out.append(e)
  for i in range(0, frames, period):
    mono = int(i * DT_MDL * 1e9) + 2
    e, cs = _event(schema, mono, "carState")
    cs.vEgo = 20.0
    cs.leftBlinker = i >= lamp_from
    cs.leftBlindspot = i in bsd_frames
    out.append(e)
    e, cc = _event(schema, mono, "carControl")
    cc.latActive = True
    out.append(e)
    e, m = _event(schema, mono, "modelV2")
    m.init("laneLines", 4)
    for k, y in enumerate((-5.5, -1.8, 1.8, 5.5)):
      m.laneLines[k].y = [y] * N_T
    m.laneLineProbs = [0.9] * 4
    m.init("roadEdges", 2)
    for k, y in enumerate((-8.5, 8.5)):
      m.roadEdges[k].y = [y] * N_T
    m.meta.desireState = [0.0] * 8
    if logged_start is not None and i >= lamp_from:
      m.meta.laneChangeState = "laneChangeStarting" if i >= logged_start else "preLaneChange"
      m.meta.laneChangeDirection = logged_side
    out.append(e)
  return b"".join(e.to_bytes() for e in out)


def _timeline(points, *, kph=72) -> bytes:
  """A stock log from (t_s, lamp, bsd, model[, latActive]) points: carState + carControl at t (left lamp, left blind
  spot, latActive default True), and a modelV2 of a free left lane when `model`."""
  schema = logs.stock_schema()
  e, init = _event(schema, 1, "initData")
  init.version = "1.0"
  out = [e]
  for t, lamp, bsd, with_model, *lat in sorted(points, key=lambda p: p[0]):
    mono = int(round(t * 1e9)) + 2
    e, cs = _event(schema, mono, "carState")
    cs.vEgo = kph / 3.6
    cs.leftBlinker = lamp
    cs.leftBlindspot = bsd
    out.append(e)
    e, cc = _event(schema, mono, "carControl")
    cc.latActive = lat[0] if lat else True
    out.append(e)
    if with_model:
      e, m = _event(schema, mono, "modelV2")
      m.init("laneLines", 4)
      for k, y in enumerate((-5.5, -1.8, 1.8, 5.5)):
        m.laneLines[k].y = [y] * N_T
      m.laneLineProbs = [0.9] * 4
      m.init("roadEdges", 2)
      for k, y in enumerate((-8.5, 8.5)):
        m.roadEdges[k].y = [y] * N_T
      m.meta.desireState = [0.0] * 8
      out.append(e)
  return b"".join(e.to_bytes() for e in out)


def grid(start, stop, dt):
  return [round(start + k * dt, 3) for k in range(int(round((stop - start) / dt)) + 1)]


def run(data: bytes, name="rlog"):
  with tempfile.TemporaryDirectory() as d:
    seg = Path(d) / "00000001--abcdef0123--0"
    seg.mkdir()
    (seg / name).write_bytes(data)
    return replay(segment_files([str(seg)]), need_torque=0)


def quiet_report(ours, logged, pre):
  return report(ours, logged, pre, out=io.StringIO())


class TestReplay(OpenpilotTestCase):
  def test_start_matches_logged(self):
    ours, logged, pre = run(_route(logged_start=31))
    assert len(ours) == 1 and len(logged) == 1
    assert ours[0][-1] == "left"
    assert abs(ours[0][0] - logged[0][0]) <= 0.5
    assert pre == {"ours": 1, "logged": 1}
    assert quiet_report(ours, logged, pre) == (1, 0, 0)

  def test_logged_never_started(self):
    ours, logged, pre = run(_route())
    assert len(ours) == 1 and logged == []
    assert quiet_report(ours, logged, pre) == (0, 1, 0)

  def test_other_side_at_the_same_time_is_no_match(self):
    """Review r1: a logged start to the right does not confirm ours to the left."""
    ours, logged, pre = run(_route(logged_start=31, logged_side="right"))
    assert len(ours) == 1 and len(logged) == 1 and abs(ours[0][0] - logged[0][0]) <= 0.5
    assert ours[0][-1] == "left" and logged[0][-1] == "right"
    assert quiet_report(ours, logged, pre) == (0, 1, 1)

  def test_fork_log_decodes_and_replays(self):
    """Review r1: a 0.x fork log goes through compat (fork schema) and gives the same start."""
    data = _route(schema=logs.fork_schema(), version="0.11.1", logged_start=31)
    assert logs.detect(data) == logs.FORK
    ours, logged, _ = run(data)
    assert len(ours) == 1 and len(logged) == 1 and ours[0][-1] == logged[0][-1] == "left"
    assert abs(ours[0][0] - logged[0][0]) <= 0.5

  def test_qlog_wait_debounce_follows_log_time(self):
    """The first clear sample is at 1.2 s. At 5 Hz the replay fills the intervening model ticks."""
    period = 4
    bsd = 20  # one blind-spot sample together with the lamp
    ours, _, _ = run(_route(frames=400, lamp_from=bsd, period=period, bsd_frames=(bsd,)), name="qlog")
    assert ours, "no start"
    assert abs(ours[0][0] - 2.2) <= DT_MDL, ours[0][0]

  def test_qlog_and_rlog_start_alike(self):
    t_r = run(_route(frames=120, lamp_from=20))[0][0][0]
    t_q = run(_route(frames=120, lamp_from=20, period=4), name="qlog")[0][0][0]
    assert abs(t_r - t_q) <= 4 * DT_MDL


class TestReplayInputs(OpenpilotTestCase):
  """Review r2: every step sees the newest logged inputs, and nothing starts on inputs the log does not have."""

  def starts(self, points):
    return [r[0] for r in run(_timeline(points))[0]]

  def test_blind_spot_between_model_samples_is_seen(self):
    # 5 Hz model; lamp at the 1.00 s sample, a left blind-spot hit logged at 1.02 s, next sample at 1.20 s
    pts = [(t, t >= 1.0, False, True) for t in grid(0.0, 5.0, 0.2)] + [(1.02, True, True, False)]
    starts = self.starts(pts)
    assert starts and starts[0] >= 2.2, starts

  def test_gap_keeps_the_blind_spot_hold(self):
    # a blind-spot hit at 0.00 s, nothing logged until 1.10 s, then a clear lane, lamp from 1.30 s, model at 5 Hz
    pts = [(0.0, False, True, True)] + [(t, t >= 1.3, False, True) for t in grid(1.1, 5.1, 0.2)]
    starts = self.starts(pts)
    assert starts and starts[0] >= BSD_HOLD_SEC, starts

  def test_model_gap_with_carstate_counts_the_hold_down(self):
    # the same, but carState keeps coming (clear) through the model gap: the hold ends 2 s after the hit, not later
    pts = [(0.0, False, True, True)] + [(t, False, False, False) for t in grid(0.1, 1.0, 0.1)]
    pts += [(t, t >= 1.3, False, True) for t in grid(1.1, 5.1, 0.2)]
    starts = self.starts(pts)
    assert starts and BSD_HOLD_SEC <= starts[0] <= BSD_HOLD_SEC + 0.3, starts

  def test_no_start_inside_a_gap_after_the_lamp_edge(self):
    # 20 Hz, clear lane, the lamp comes on at 1.00 s and the log stops until 2.50 s
    pts = [(t, t >= 1.0, False, True) for t in grid(0.0, 1.0, DT_MDL)]
    pts += [(t, True, False, True) for t in grid(2.5, 4.0, DT_MDL)]
    assert not [t for t in self.starts(pts) if 1.0 < t < 2.5]

  def test_no_start_inside_a_model_gap(self):
    # carState keeps coming with the lamp on, modelV2 stops from 1.00 s to 2.50 s
    pts = [(t, t >= 1.0, False, True) for t in grid(0.0, 1.0, DT_MDL)]
    pts += [(t, True, False, False) for t in grid(1.05, 2.45, DT_MDL)]
    pts += [(t, True, False, True) for t in grid(2.5, 4.0, DT_MDL)]
    assert not [t for t in self.starts(pts) if 1.0 < t < 2.5]

  def test_gap_starts_the_request_over(self):
    # the lamp edge at 1.00 s, the log stops until 2.50 s, the lamp is still on after it: the request from before the
    # gap is not carried over (a fresh helper needs a new lamp edge while engaged), so nothing starts after the gap.
    # Up to 6 s: past the 2 s hold that the gap's unknown blind spot leaves.
    pts = [(t, t >= 1.0, False, True) for t in grid(0.0, 1.0, DT_MDL)]
    pts += [(t, True, False, True) for t in grid(2.5, 6.0, DT_MDL)]
    assert self.starts(pts) == []

  def test_lateral_disable_between_samples_is_seen(self):
    # 5 Hz model, the lamp at the 1.00 s sample, latActive false logged at 1.02 s: no start at 1.05 s
    pts = [(t, t >= 1.0, False, True, t < 1.0) for t in grid(0.0, 2.0, 0.2)] + [(1.02, True, False, False, False)]
    assert self.starts(pts) == []
    pts = [(t, t >= 1.0, False, True) for t in grid(0.0, 2.0, 0.2)]  # the same with latActive kept: it starts
    assert self.starts(pts)[0] < 1.2


class TestBlindspotWaitAudit(OpenpilotTestCase):
  def audit(self, points, *, kph=72):
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as trace:
      path = Path(tmp) / "rlog"
      path.write_bytes(_timeline(points, kph=kph))
      audit(path, hold=True, ignore_lever=True)
      return trace.getvalue().splitlines()[1:]

  def test_clear_then_mid_change_bsm(self):
    points = [(t, t >= 1.0, 1.0 <= t < 2.0 or t >= 3.2, True) for t in grid(0.0, 4.0, DT_MDL)]
    trace = self.audit(points, kph=25)
    assert len(trace) == 2, trace
    assert trace[0] == "3.000 start left 25.0 km/h", trace
    assert trace[1].startswith("3.200 veto left") and "bsd=1/0" in trace[1], trace

  def test_clear_after_timeout_is_inert(self):
    points = [(t, t >= 1.0, 1.0 <= t < 11.5, True) for t in grid(0.0, 14.0, DT_MDL)]
    assert self.audit(points) == []

  def test_clear_after_lamp_release_is_inert(self):
    points = [(t, 1.0 <= t < 2.0, 1.0 <= t < 2.5, True) for t in grid(0.0, 4.0, DT_MDL)]
    assert self.audit(points) == []
