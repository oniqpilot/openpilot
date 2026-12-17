"""The replay tool on a synthetic stock log: a lever flick on a free lane is a start, and it lines up with the log."""
import tempfile
from pathlib import Path

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.oniq.lanechange.replay import replay, segment_files


def _route(logged_start_frame: int | None) -> bytes:
  out = []
  init = messaging.new_message('initData')
  init.initData.version = "1.0"
  out.append(init)
  n = len(ModelConstants.T_IDXS)
  for i in range(60):
    left = i >= 30
    cs = messaging.new_message('carState')
    cs.carState.vEgo = 20.0
    cs.carState.leftBlinker = left
    cc = messaging.new_message('carControl')
    cc.carControl.latActive = True
    mv = messaging.new_message('modelV2')
    m = mv.modelV2
    m.init('laneLines', 4)
    for k, y in enumerate((-5.5, -1.8, 1.8, 5.5)):
      m.laneLines[k].t = ModelConstants.T_IDXS
      m.laneLines[k].y = [y] * n
    m.init('roadEdges', 2)
    for k, y in enumerate((-8.5, 8.5)):
      m.roadEdges[k].t = ModelConstants.T_IDXS
      m.roadEdges[k].y = [y] * n
    m.meta.desireState = [0.0] * 8
    if logged_start_frame is not None and i >= 30:
      m.meta.laneChangeState = log.LaneChangeState.laneChangeStarting if i >= logged_start_frame else log.LaneChangeState.preLaneChange
      m.meta.laneChangeDirection = log.LaneChangeDirection.left
    for e in (cs, cc, mv):
      e.logMonoTime = int(i * DT_MDL * 1e9) + 1
      out.append(e)
  return b"".join(e.to_bytes() for e in out)


class TestReplay(OpenpilotTestCase):
  def run_route(self, logged_start_frame):
    with tempfile.TemporaryDirectory() as d:
      seg = Path(d) / "00000001--abcdef0123--0"
      seg.mkdir()
      (seg / "rlog").write_bytes(_route(logged_start_frame))
      return replay(segment_files([str(seg)]), need_torque=0)

  def test_start_matches_logged(self):
    ours, logged, pre = self.run_route(31)
    assert len(ours) == 1 and len(logged) == 1
    assert ours[0][-1] == "left"
    assert abs(ours[0][0] - logged[0][0]) <= 0.5
    assert pre == {"ours": 1, "logged": 1}

  def test_logged_never_started(self):
    ours, logged, _ = self.run_route(None)
    assert len(ours) == 1 and logged == []
