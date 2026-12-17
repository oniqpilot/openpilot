"""lanecenterd: off unless asked, never dies, publishes only its own log, keeps its state across a restart."""
import subprocess
from collections import defaultdict
from pathlib import Path
from unittest import mock

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.lanecenter import lanecenterd
from openpilot.oniq.lanecenter.estimator import CAL_CALIBRATED, CAL_RECALIBRATING, DT
from openpilot.oniq.lanecenter.oem import ADDR, BUS
from openpilot.oniq.lanecenter.tests.helpers import LINE_X, fr_cmr_03, isclose

ROOT = Path(__file__).resolve().parents[4]


class FakeSM:
  """SubMaster stand-in: holds the newest message per service and its log time."""

  def __init__(self, script=()):
    self.data: dict = {}
    self.logMonoTime: dict = defaultdict(int)
    self.recv_frame: dict = defaultdict(int)
    self.updated: dict = defaultdict(bool)
    self.script = list(script)

  def __getitem__(self, k):
    return self.data[k]

  def put(self, which: str, struct, t: float) -> None:
    self.data[which] = struct
    self.logMonoTime[which] = int(t * 1e9)
    self.recv_frame[which] += 1
    self.updated[which] = True

  def update(self):
    for k in self.updated:
      self.updated[k] = False
    step = self.script.pop(0)
    step(self)


class FakePM:
  def __init__(self):
    self.sent: list = []

  def send(self, service, msg):
    self.sent.append(messaging.log_from_bytes(msg.to_bytes()))


def drive_frame(sm: FakeSM, t: float, offset: float = -0.08, cal: int = CAL_CALIBRATED) -> None:
  m = messaging.new_message("modelV2").modelV2
  m.init("laneLines", 4)
  for k, y in enumerate((-5.4, -1.8 - offset, 1.8 - offset, 5.4)):
    m.laneLines[k].x = LINE_X.tolist()
    m.laneLines[k].y = [y] * len(LINE_X)
  m.laneLineProbs = [0.5, 0.95, 0.95, 0.5]
  m.laneLineStds = [0.3, 0.1, 0.1, 0.3]
  cs = messaging.new_message("carState").carState
  cs.vEgo = 20.0
  cc = messaging.new_message("carControl").carControl
  cc.latActive = True
  c = messaging.new_message("extrinsicsCalibration").extrinsicsCalibration
  c.calStatus = cal
  c.rpyCalib = [0.0, 0.0, 0.0]
  for which, s in (("carState", cs), ("carControl", cc), ("extrinsicsCalibration", c)):
    sm.put(which, s, t - 0.01)
  sm.put("modelV2", m, t)


def can_events(t: float, offset: float, counter: int):
  ev = messaging.new_message("can", 2)
  ev.logMonoTime = int((t - 0.02) * 1e9)
  for i, src in enumerate((BUS, 130)):
    ev.can[i].address = ADDR
    ev.can[i].src = src
    ev.can[i].dat = fr_cmr_03(-1.8 - offset, 1.8 - offset, counter % 256)
  return [messaging.log_from_bytes(ev.to_bytes())]


class TestGate(OpenpilotTestCase):
  def test_off_by_default_and_on_with_one_put(self):
    from openpilot.system.manager.process_config import lane_center_shadow, managed_processes
    p = managed_processes["lanecenterd"]
    params = Params()
    assert params.get_bool(lanecenterd.PARAM_ON) is False
    assert not p.should_run(True, params, None) and not p.should_run(False, params, None)
    assert p.should_run is lane_center_shadow
    params.put_bool(lanecenterd.PARAM_ON, True, block=True)  # what the installer does to turn it on
    assert p.should_run(True, params, None) and not p.should_run(False, params, None)

  def test_gate_off_starts_nothing(self):
    from openpilot.system.manager import process_config
    from openpilot.system.manager.process import ensure_running
    procs = {"lanecenterd": process_config.managed_processes["lanecenterd"]}
    with mock.patch.object(type(procs["lanecenterd"]), "start") as start, \
         mock.patch.object(type(procs["lanecenterd"]), "stop") as stop:
      running = ensure_running(procs.values(), True, Params(), None)
    assert running == [] and not start.called and stop.called


class TestDaemon(OpenpilotTestCase):
  def make(self):
    sm, pm = FakeSM(), FakePM()
    return lanecenterd.Daemon(sm, None, pm, Params()), sm, pm

  def tick(self, d, sm, t, counter, **kw):
    drive_frame(sm, t, **kw)
    with mock.patch.object(lanecenterd.messaging, "drain_sock", return_value=can_events(t, kw.get("offset", -0.08), counter)):
      d.tick()

  def test_publishes_measurements_and_learns(self):
    d, sm, pm = self.make()
    for i in range(400):
      self.tick(d, sm, 10 + i * DT, i)
    msgs = [e.laneCenterShadow for e in pm.sent]
    assert len(msgs) == 400 and all(e.valid for e in pm.sent)
    last = msgs[-1]
    assert isclose(last.modelOffset, -0.08, 1e-4) and isclose(last.oemOffset, -0.08, 0.005)
    assert str(last.reason) == "ok" and last.eligible and last.appliedTrim == 0.0
    assert last.windows > 0 and isclose(last.estimate, -0.08, 0.001)

  def test_an_exception_never_escapes_and_the_next_frame_recovers(self):
    d, sm, pm = self.make()
    for i in range(200):
      self.tick(d, sm, 10 + i * DT, i)
    n = d.core.learner.n
    with mock.patch.object(d.core, "step", side_effect=RuntimeError("boom")):
      for i in range(200, 205):
        self.tick(d, sm, 10 + i * DT, i)
    with mock.patch.object(lanecenterd.messaging, "drain_sock", side_effect=OSError("socket")):
      drive_frame(sm, 10 + 205 * DT)
      d.tick()
    bad = pm.sent[-6:]
    assert all(not e.valid and str(e.laneCenterShadow.reason) == "error" for e in bad)
    assert "boom" in bad[0].laneCenterShadow.error and "socket" in bad[-1].laneCenterShadow.error
    assert d.core.learner.n == n and isclose(bad[0].laneCenterShadow.estimate, d.core.learner.mean, 1e-6)
    self.tick(d, sm, 10 + 206 * DT, 206)
    assert pm.sent[-1].valid and str(pm.sent[-1].laneCenterShadow.reason) != "error"

  def test_run_survives_receive_errors_and_saves_on_stop(self):
    t = [10.0]

    def frame(sm):
      t[0] += DT
      drive_frame(sm, t[0])

    def broken(sm):
      raise RuntimeError("recv")

    def stop(sm):
      raise KeyboardInterrupt

    sm = FakeSM([frame] * 150 + [broken] * 3 + [frame] * 100 + [stop])
    pm = FakePM()
    d = lanecenterd.Daemon(sm, None, pm, Params())
    counter = iter(range(10**6))
    with mock.patch.object(lanecenterd.messaging, "drain_sock", side_effect=lambda s: can_events(t[0], -0.08, next(counter))), \
         mock.patch.object(lanecenterd.time, "sleep"):
      with self.assertRaises(KeyboardInterrupt):
        d.run()
    assert len(pm.sent) == 250
    stored = Params().get(lanecenterd.PARAM_STATE)
    assert stored is not None and stored["n"] == d.core.learner.n > 0
    again = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())  # the next drive starts from it
    assert isclose(again.core.learner.n, d.core.learner.n, 1e-3) and isclose(again.core.learner.mean, -0.08, 0.001)

  def test_calibration_reset_wipes_the_stored_state(self):
    d, sm, _ = self.make()
    for i in range(300):
      self.tick(d, sm, 10 + i * DT, i)
    lanecenterd.save(Params(), d.core)
    self.tick(d, sm, 10 + 300 * DT, 300, cal=CAL_RECALIBRATING)
    assert d.core.learner.n == 0 and d.core.dirty
    lanecenterd.save(Params(), d.core)
    assert Params().get(lanecenterd.PARAM_STATE)["n"] == 0 and Params().get(lanecenterd.PARAM_STATE)["resets"] == 1

  def test_unreadable_state_starts_from_zero(self):
    with mock.patch.object(Params, "get", side_effect=ValueError("bad json")):
      d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    assert d.core.learner.n == 0


class TestNothingSteersFromIt(OpenpilotTestCase):
  def test_only_our_own_code_names_the_service(self):
    out = subprocess.run(["git", "-C", str(ROOT), "grep", "--untracked", "-l", "laneCenterShadow", "--", "openpilot", "tools"],
                         capture_output=True, text=True, check=True).stdout.split()
    allowed = {"openpilot/cereal/log.capnp", "openpilot/cereal/services.py"}
    assert out and all(p in allowed or p.startswith("openpilot/oniq/") for p in out), out
