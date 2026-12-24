"""lanecenterd: off unless asked, never dies, publishes only its own log, keeps its state across a restart."""
import os
import signal
import threading
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path
from unittest import mock

from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.lanecenter import lanecenterd
from openpilot.oniq.lanecenter.estimator import CAL_CALIBRATED, CAL_RECALIBRATING, DT
from openpilot.oniq.lanecenter.oem import ADDR, BUS
from openpilot.oniq.lanecenter.tests.helpers import LINE_X, fr_cmr_03, isclose
from openpilot.oniq.place import recorder

ROOT = Path(__file__).resolve().parents[4]


class FakeSM:
  """SubMaster stand-in: holds the newest message per service and its log time."""

  def __init__(self, script=()):
    self.data: dict = {}
    self.logMonoTime: dict = defaultdict(int)
    self.recv_frame: dict = defaultdict(int)
    self.updated: dict = defaultdict(bool)
    self.valid: dict = defaultdict(lambda: True)
    self.script = list(script)

  def __getitem__(self, k):
    return self.data[k]

  def put(self, which: str, struct, t: float, valid: bool = True) -> None:
    self.data[which] = struct
    self.valid[which] = valid
    self.logMonoTime[which] = int(t * 1e9)
    self.recv_frame[which] += 1
    self.updated[which] = True

  def update(self):
    for k in self.updated:
      self.updated[k] = False
    if not self.script:
      raise KeyboardInterrupt  # never loop forever in a test: run() catches everything else
    step = self.script.pop(0)
    step(self)


class FakePM:
  def __init__(self):
    self.sent: list = []

  def send(self, service, msg):
    self.sent.append(messaging.log_from_bytes(msg.to_bytes()))


def drive_frame(sm: FakeSM, t: float, offset: float = -0.08, cal: int = CAL_CALIBRATED, invalid: tuple = (),
                blinker: bool = False) -> None:
  m = messaging.new_message("modelV2").modelV2
  m.init("laneLines", 4)
  for k, y in enumerate((-5.4, -1.8 - offset, 1.8 - offset, 5.4)):
    m.laneLines[k].x = LINE_X.tolist()
    m.laneLines[k].y = [y] * len(LINE_X)
  m.laneLineProbs = [0.5, 0.95, 0.95, 0.5]
  m.laneLineStds = [0.3, 0.1, 0.1, 0.3]
  cs = messaging.new_message("carState").carState
  cs.vEgo = 20.0
  cs.leftBlinker = blinker
  cc = messaging.new_message("carControl").carControl
  cc.latActive = True
  c = messaging.new_message("extrinsicsCalibration").extrinsicsCalibration
  c.calStatus = cal
  c.rpyCalib = [0.0, 0.0, 0.0]
  for which, s in (("carState", cs), ("carControl", cc), ("extrinsicsCalibration", c)):
    sm.put(which, s, t - 0.01, which not in invalid)
  sm.put("modelV2", m, t, "modelV2" not in invalid)


def can_events(t: float, offset: float, counter: int, lag: float = 0.02, valid: bool = True):
  ev = messaging.new_message("can", 2, valid=valid)
  ev.logMonoTime = int((t - lag) * 1e9)
  for i, src in enumerate((BUS, 130)):
    ev.can[i].address = ADDR
    ev.can[i].src = src
    ev.can[i].dat = fr_cmr_03(-1.8 - offset, 1.8 - offset, counter % 256)
  return [ev.to_bytes()]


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

  def tick(self, d, sm, t, counter, lag=0.02, **kw):
    drive_frame(sm, t, **kw)
    with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=can_events(t, kw.get("offset", -0.08), counter, lag)):
      d.tick()

  def test_place_log_gets_its_can_frames_and_its_fault_stays_there(self):
    d, sm, pm = self.make()
    position = messaging.new_message("can", 1, valid=True)
    position.can[0].address, position.can[0].src, position.can[0].dat = 0x374, 0, bytes(8)
    seen = []
    d.place._tick = lambda sm, batches: seen.append([c.address for b in batches for c in b.can])
    drive_frame(sm, 10.0)
    with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=can_events(10.0, -0.08, 0) + [position.to_bytes()]):
      d.tick()
    assert 0x374 in seen[0] and ADDR in seen[0]
    d.place._tick = mock.Mock(side_effect=RuntimeError("bug"))
    for i in range(1, 300):
      self.tick(d, sm, 10 + i * DT, i)
    assert d.place.off and d.place._tick.call_count == 1 and d.errors == 0
    assert len(pm.sent) == 300 and pm.sent[-1].laneCenterShadow.windows > 0

  def test_camera_frame_newer_than_the_model_frame_counts(self):
    # live, `can` is drained after modelV2 arrives: the newest 0x1B5 can be stamped after the model frame
    d, sm, pm = self.make()
    for i in range(300):
      self.tick(d, sm, 10 + i * DT, i, lag=-0.02)
    last = pm.sent[-1].laneCenterShadow
    assert isclose(last.oemOffset, -0.08, 0.005) and last.windows > 0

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
    with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", side_effect=OSError("socket")):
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
    with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", side_effect=lambda s: can_events(t[0], -0.08, next(counter))), \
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
    d.stop()
    assert Params().get(lanecenterd.PARAM_STATE)["n"] > 0
    g = d.core.generation
    self.tick(d, sm, 10 + 300 * DT, 300, cal=CAL_RECALIBRATING)
    assert d.core.learner.n == 0 and d.core.generation > g > 0
    d.stop()
    assert Params().get(lanecenterd.PARAM_STATE)["n"] == 0 and Params().get(lanecenterd.PARAM_STATE)["resets"] == 1

  def test_unreadable_state_starts_from_zero(self):
    with mock.patch.object(Params, "get", side_effect=ValueError("bad json")):
      d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    assert d.core.learner.n == 0


  def test_setup_failure_idles_instead_of_exiting(self):
    with mock.patch.object(lanecenterd.messaging, "SubMaster", side_effect=RuntimeError("no socket")), \
         mock.patch.object(lanecenterd, "idle") as idle:
      lanecenterd.main()
    assert idle.called

  def test_cached_calibration_starts_calibrated_so_an_ignition_never_wipes(self):
    from openpilot.oniq.lanecenter.estimator import LaneCenterShadow, Learner
    from openpilot.oniq.lanecenter.messages import build_frame
    from openpilot.selfdrive.locationd.calibrationd import INPUTS_NEEDED, Calibrator
    cached = messaging.new_message("extrinsicsCalibration")
    c = cached.extrinsicsCalibration
    c.validBlocks = INPUTS_NEEDED
    c.rpyCalib = [0.0, 0.001, -0.003]
    c.wideFromDeviceEuler = [0.0, 0.0, 0.0]
    c.height = [1.22]
    Params().put("CalibrationParams", cached.to_bytes(), block=True)
    first = Calibrator(param_put=True).get_msg(True).extrinsicsCalibration
    assert first.calStatus == CAL_CALIBRATED
    core = LaneCenterShadow(Learner(mean=-0.08, n=200, runs=5, rpy=(0.0, 0.001, -0.003)))
    sm = FakeSM()
    drive_frame(sm, 10.0)
    core.step(build_frame(sm["modelV2"], 10.0, cal=first, t_cal=9.99))
    assert core.learner.resets == 0 and core.learner.n == 200


class TestLive(OpenpilotTestCase):
  def test_real_sockets(self):
    """The daemon as the manager runs it, on real msgq sockets: it publishes laneCenterShadow and stops on SIGINT."""
    pm = messaging.PubMaster(["modelV2", "carState", "carControl", "extrinsicsCalibration", "can"])
    sub = messaging.SubMaster([lanecenterd.SERVICE])
    proc = subprocess.Popen([sys.executable, "-m", "openpilot.oniq.lanecenter.lanecenterd"], cwd=ROOT, env=os.environ.copy())
    got = []
    try:
      deadline = time.monotonic() + 30
      i = 0
      while time.monotonic() < deadline and len(got) < 5:
        i += 1
        sm = FakeSM()
        drive_frame(sm, 0.0)
        can = messaging.new_message("can", 1, valid=True)
        can.can[0].address, can.can[0].src = ADDR, BUS
        can.can[0].dat = fr_cmr_03(-1.72, 1.88, i % 256)
        pm.send("can", can)
        for which in ("carState", "carControl", "extrinsicsCalibration", "modelV2"):
          msg = messaging.new_message(which, valid=True)
          setattr(msg, which, sm[which])
          pm.send(which, msg)
        time.sleep(DT)
        sub.update(0)
        if sub.updated[lanecenterd.SERVICE]:
          got.append(sub[lanecenterd.SERVICE].modelOffset)
      assert proc.poll() is None, "lanecenterd exited"
    finally:
      proc.send_signal(signal.SIGINT)
      proc.wait(10)
    assert len(got) >= 5 and all(isclose(x, -0.08, 1e-4) for x in got), got

  def test_place_log_on_real_sockets(self):
    """main()'s wiring for the place log. It takes the radarState subscription and the publisher of recorder.SERVICE: without
    either, the log switches itself off at the first full set of inputs and laneCenterShadow still looks fine."""
    Params().put_bool(recorder.PARAM_ON, True, block=True)   # the manager writes the default at boot
    Params().put("CarParams", car.CarParams.new_message(carFingerprint=recorder.CAR).to_bytes(), block=True)
    pm = messaging.PubMaster(["modelV2", "carState", "carControl", "extrinsicsCalibration", "radarState", "can"])
    sub = messaging.sub_sock(recorder.SERVICE, timeout=0)
    proc = subprocess.Popen([sys.executable, "-m", "openpilot.oniq.lanecenter.lanecenterd"], cwd=ROOT, env=os.environ.copy())
    got = 0
    try:
      deadline = time.monotonic() + 30
      while time.monotonic() < deadline and got < 20:   # far more than fit in before the first full set
        sm = FakeSM()
        drive_frame(sm, 0.0)
        for which in ("carState", "carControl", "extrinsicsCalibration", "radarState"):
          msg = messaging.new_message(which, valid=True)
          if which != "radarState":
            setattr(msg, which, sm[which])
          pm.send(which, msg)
        can = messaging.new_message("can", 1, valid=True)
        can.can[0].address, can.can[0].src = recorder.ADDRESS, recorder.BUS
        can.can[0].dat = (40_000_000).to_bytes(4, "little") + (100_000_000).to_bytes(4, "little")  # made up
        pm.send("can", can)
        msg = messaging.new_message("modelV2", valid=True)
        msg.modelV2 = sm["modelV2"]
        pm.send("modelV2", msg)
        time.sleep(DT)
        got += len(messaging.drain_sock(sub))
      assert proc.poll() is None, "lanecenterd exited"
    finally:
      proc.send_signal(signal.SIGINT)
      try:
        proc.wait(10)
      except subprocess.TimeoutExpired:   # a shell's background job ignores SIGINT: leave nothing running
        proc.kill()
        proc.wait(10)
        raise
    assert got >= 20, got


class TestNothingSteersFromIt(OpenpilotTestCase):
  def test_only_our_own_code_names_the_service(self):
    out = subprocess.run(["git", "-C", str(ROOT), "grep", "--untracked", "-l", "laneCenterShadow", "--", "openpilot", "tools"],
                         capture_output=True, text=True, check=True).stdout.split()
    allowed = {"openpilot/cereal/log.capnp", "openpilot/cereal/services.py"}
    assert out and all(p in allowed or p.startswith("openpilot/oniq/") for p in out), out


class TestReviewR1Inputs(OpenpilotTestCase):
  """lanecenterd.py:67 -- an input its producer marked invalid is no input."""

  def run_drive(self, n=400, can_valid=True, **kw):
    d, sm = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params()), None
    sm, pm = d.sm, d.pm
    for i in range(n):
      t = 10 + i * DT
      drive_frame(sm, t, **kw)
      with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=can_events(t, -0.08, i, valid=can_valid)):
        d.tick()
    return d, [e.laneCenterShadow for e in pm.sent]

  def test_valid_inputs_learn(self):
    d, msgs = self.run_drive()
    assert d.core.learner.n > 0 and msgs[-1].eligible

  def test_invalid_input_is_never_eligible(self):
    for which, reason in (("carState", "stale"), ("carControl", "stale"), ("modelV2", "stale"),
                          ("extrinsicsCalibration", "calibration")):
      with self.subTest(which=which):
        d, msgs = self.run_drive(invalid=(which,))
        assert d.core.learner.n == 0 and not any(m.eligible for m in msgs)
        assert {str(m.reason) for m in msgs[1:]} == {reason}

  def test_invalid_can_is_ignored(self):
    d, msgs = self.run_drive(can_valid=False)
    assert d.core.learner.n == 0 and all(str(m.reason) in ("signal", "steering", "gap", "oemMissing") for m in msgs)

  def test_invalid_recalibration_does_not_wipe(self):
    d, _ = self.run_drive()
    n = d.core.learner.n
    sm = d.sm
    for i in range(400, 420):
      drive_frame(sm, 10 + i * DT, cal=CAL_RECALIBRATING, invalid=("extrinsicsCalibration",))
      with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=[]):
        d.tick()
    assert d.core.learner.resets == 0 and d.core.learner.n == n


class StallingParams:
  """Real Params whose first `stall` puts wait for `release` (a write stuck before it lands)."""

  def __init__(self, stall: int = 1):
    self.p, self.release, self.stall = Params(), threading.Event(), stall
    self.puts: list = []
    self.stalled = threading.Event()

  def put(self, key, value, block=False):
    assert block, "lanecenterd writes only through its own thread, blocking"
    self.puts.append(value)
    if len(self.puts) <= self.stall:
      self.stalled.set()
      assert self.release.wait(10)
    self.p.put(key, value, block=True)

  def get(self, key):
    return self.p.get(key)


class TestReviewR1Persistence(OpenpilotTestCase):
  def learned(self, params) -> "lanecenterd.Daemon":
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), params)
    for i in range(400):
      t = 10 + i * DT
      drive_frame(d.sm, t)
      with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=can_events(t, -0.08, i)):
        d.tick()
    assert d.core.learner.n > 0
    return d

  def test_a_stalled_periodic_write_never_lands_after_the_final_one(self):
    # lanecenterd.py:41 -- periodic write stuck, calibration reset, stop; the old snapshot must not win
    params = StallingParams()
    d = self.learned(params)
    d.saver.request(d.core.generation, d.record())
    assert params.stalled.wait(5)
    drive_frame(d.sm, 100.0, cal=CAL_RECALIBRATING)
    with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=[]):
      d.tick()
    assert d.core.learner.resets == 1 and d.core.learner.n == 0
    threading.Timer(0.3, params.release.set).start()
    d.stop()
    params.release.set()
    deadline = time.monotonic() + 5
    while not d.saver.idle() and time.monotonic() < deadline:  # let anything still in flight land before judging
      time.sleep(0.01)
    time.sleep(0.2)
    assert [r["resets"] for r in params.puts] == [0, 1]
    stored = Params().get(lanecenterd.PARAM_STATE)
    assert stored["resets"] == 1 and stored["n"] == 0
    assert lanecenterd.load(Params()).resets == 1  # the next launch starts from the reset, not the old estimate

  def test_newest_snapshot_wins_over_ones_never_written(self):
    params = StallingParams()
    saver = lanecenterd.Saver(params)
    recs = [{"version": 1, "n": float(i)} for i in range(4)]
    saver.request(1, recs[1])
    assert params.stalled.wait(5)
    saver.request(2, recs[2])
    saver.request(3, recs[3])
    params.release.set()
    deadline = time.monotonic() + 5
    while not saver.idle() and time.monotonic() < deadline:  # periodic requests alone, no flush
      time.sleep(0.01)
    assert saver.saved == 3
    assert params.puts == [recs[1], recs[3]] and Params().get(lanecenterd.PARAM_STATE) == recs[3]

  def test_stop_waits_a_bounded_time_for_a_stuck_disk(self):
    params = StallingParams()
    d = self.learned(params)
    d.saver.request(d.core.generation, d.record())
    assert params.stalled.wait(5)
    with mock.patch.object(lanecenterd, "FLUSH_TIMEOUT_S", 0.2):
      t = time.monotonic()
      d.stop()
      assert time.monotonic() - t < 2.0
    params.release.set()

  def test_a_failed_write_stays_unsaved_and_the_stop_retries_it(self):
    # lanecenterd.py:42 -- the volume refuses the periodic write; the record must not be marked saved
    path = Path(Params().get_param_path())
    mode = path.stat().st_mode
    t = [10.0]
    counter = iter(range(10**6))

    def frame(sm):
      t[0] += DT
      drive_frame(sm, t[0])

    def readonly(sm):
      path.chmod(0o500)
      frame(sm)

    def restore_and_stop(sm):
      deadline = time.monotonic() + 5
      while not holder["d"].saver.idle() and time.monotonic() < deadline:
        time.sleep(0.01)
      failed.append(holder["d"].saver.failures)
      path.chmod(mode)
      raise KeyboardInterrupt

    failed: list = []
    holder: dict = {}
    sm = FakeSM([frame] * 200 + [readonly] + [frame] * 200 + [restore_and_stop])
    d = holder["d"] = lanecenterd.Daemon(sm, None, FakePM(), Params())
    try:
      with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", side_effect=lambda s: can_events(t[0], -0.08, next(counter))), \
           mock.patch.object(lanecenterd, "SAVE_EVERY_S", 0.0):
        with self.assertRaises(KeyboardInterrupt):
          d.run()
    finally:
      path.chmod(mode)
    assert failed and failed[0] > 0  # a periodic save was attempted and failed while the volume refused it
    assert d.core.learner.n > 0 and d.saver.saved == d.core.generation
    stored = Params().get(lanecenterd.PARAM_STATE)
    assert stored is not None and stored["n"] == d.core.learner.n

  def test_writes_while_read_only_are_not_counted(self):
    path = Path(Params().get_param_path())
    mode = path.stat().st_mode
    d = self.learned(Params())
    path.chmod(0o500)
    try:
      assert not d.saver.flush(d.core.generation, d.record(), 0.5)
      deadline = time.monotonic() + 5
      while not d.saver.idle() and time.monotonic() < deadline:  # the last retry may still be in flight
        time.sleep(0.01)
      assert d.saver.saved < d.core.generation and d.saver.idle() and d.saver.failures > 1
    finally:
      path.chmod(mode)
    assert d.saver.flush(d.core.generation, d.record(), 5.0) and d.saver.saved == d.core.generation


class TestReviewR1Process(OpenpilotTestCase):
  """process_config.py:113 -- lanecenterd dying, however it dies, must not disable openpilot."""

  @staticmethod
  def not_running(procs) -> set:
    # the manager's managerState (manager.py) and selfdrived's check (selfdrived.py), as written there
    msg = messaging.new_message("managerState", valid=True)
    msg.managerState.processes = [p.get_process_state_msg() for p in procs]
    ms = messaging.log_from_bytes(msg.to_bytes()).managerState
    return {p.name for p in ms.processes if not p.running and p.shouldBeRunning}

  def test_selfdrived_check_is_the_one_tested_here(self):
    src = (ROOT / "openpilot/selfdrive/selfdrived/selfdrived.py").read_text()
    assert "not_running = {p.name for p in self.sm['managerState'].processes if not p.running and p.shouldBeRunning}" in src
    assert "self.events.add(EventName.processNotRunning)" in src

  def kill_and_check(self, p) -> set:
    from openpilot.system.manager.process import ensure_running
    params = Params()
    params.put_bool(lanecenterd.PARAM_ON, True, block=True)
    try:
      ensure_running([p], True, params, None)
      deadline = time.monotonic() + 10
      while not (p.proc is not None and p.proc.is_alive()) and time.monotonic() < deadline:
        time.sleep(0.01)
      assert p.proc is not None and p.proc.is_alive()
      os.kill(p.proc.pid, signal.SIGKILL)
      p.proc.join(10)
      assert p.proc.exitcode == -signal.SIGKILL
      ensure_running([p], True, params, None)  # the manager's next loop
      return self.not_running([p])
    finally:
      pass

  def test_killed_lanecenterd_never_raises_process_not_running_and_comes_back(self):
    from openpilot.oniq.lanecenter.process import OptionalProcess
    from openpilot.system.manager.process_config import managed_processes
    p = managed_processes["lanecenterd"]
    assert isinstance(p, OptionalProcess)
    try:
      with mock.patch.object(OptionalProcess, "RESTART_AFTER_S", 0.5):
        assert self.kill_and_check(p) == set()
        first = p.proc.pid
        time.sleep(0.6)
        from openpilot.system.manager.process import ensure_running
        ensure_running([p], True, Params(), None)
        assert p.proc is not None and p.proc.pid != first and p.restarts == 1
        deadline = time.monotonic() + 10
        while not p.proc.is_alive() and time.monotonic() < deadline:
          time.sleep(0.01)
        assert p.proc.is_alive() and self.not_running([p]) == set()
    finally:
      p.stop()

  def test_control_a_plain_managed_process_would_soft_disable(self):
    # the same death under a stock PythonProcess: what this fix removes
    from openpilot.system.manager.process import PythonProcess
    from openpilot.system.manager.process_config import lane_center_shadow
    p = PythonProcess("lanecenterd", "openpilot.oniq.lanecenter.lanecenterd", lane_center_shadow)
    try:
      assert self.kill_and_check(p) == {"lanecenterd"}
    finally:
      p.stop()

  def test_gate_off_stops_it_and_reports_nothing(self):
    from openpilot.system.manager.process import ensure_running
    from openpilot.system.manager.process_config import managed_processes
    p = managed_processes["lanecenterd"]
    params = Params()
    params.put_bool(lanecenterd.PARAM_ON, True, block=True)
    try:
      ensure_running([p], True, params, None)
      params.put_bool(lanecenterd.PARAM_ON, False, block=True)
      ensure_running([p], True, params, None)
      p.stop()
      assert p.proc is None and self.not_running([p]) == set()
    finally:
      p.stop()


class DelayedParams:
  """Real Params whose every put takes `delay` s before it reaches disk."""

  def __init__(self, delay: float):
    self.p, self.delay = Params(), delay

  def put(self, key, value, block=False):
    time.sleep(self.delay)
    self.p.put(key, value, block=True)

  def get(self, key):
    return self.p.get(key)


def feed(d, t: float, i: int, **kw) -> None:
  drive_frame(d.sm, t, **kw)
  with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", return_value=can_events(t, kw.get("offset", -0.08), i)):
    d.tick()


class TestReviewR2(OpenpilotTestCase):
  """Review r2 repros (.work/reviews/feature-lane-center-shadow-r2.md)."""

  def test_calibration_reset_survives_a_slow_disk_at_stop(self):
    # lanecenterd.py:172 -- learned estimate on disk, calibration reset, every write takes 4 s
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    for i in range(400):
      feed(d, 10 + i * DT, i)
    d.stop()
    assert Params().get(lanecenterd.PARAM_STATE)["n"] > 0
    d.saver.params = DelayedParams(4.0)
    feed(d, 10 + 400 * DT, 400, cal=CAL_RECALIBRATING)
    assert d.core.learner.resets == 1
    t = time.monotonic()
    d.stop()
    assert time.monotonic() - t < 5.0  # inside the manager's grace before SIGKILL
    stored = Params().get(lanecenterd.PARAM_STATE)
    assert stored["resets"] == 1 and stored["n"] == 0
    assert lanecenterd.load(Params()).resets == 1

  def test_a_reset_is_saved_at_once_not_at_the_next_period(self):
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    for i in range(400):
      feed(d, 10 + i * DT, i)
    d.stop()
    feed(d, 10 + 400 * DT, 400, cal=CAL_RECALIBRATING)  # well inside SAVE_EVERY_S of the last save
    deadline = time.monotonic() + 5
    while (Params().get(lanecenterd.PARAM_STATE) or {}).get("resets") != 1 and time.monotonic() < deadline:
      time.sleep(0.01)
    assert Params().get(lanecenterd.PARAM_STATE)["resets"] == 1

  def test_blinker_from_valid_carstate_counts_when_carcontrol_is_invalid(self):
    # messages.py:44 -- warmed-up straight, blinker on one frame whose carState is valid and carControl invalid
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    i = 0
    for i in range(300):
      feed(d, 10 + i * DT, i)
    assert d.core.windows.run_frames > 40
    i += 1
    feed(d, 10 + i * DT, i, blinker=True, invalid=("carControl",))
    n = d.core.learner.n
    reasons = []
    for _ in range(int(3.0 / DT) - 2):
      i += 1
      feed(d, 10 + i * DT, i)
      reasons.append(str(d.pm.sent[-1].laneCenterShadow.reason))
    assert set(reasons) == {"signal"} and d.core.learner.n == n and d.core.windows.model == []

  def test_blinker_while_carstate_is_unknown_is_assumed(self):
    # an invalid carState may have carried a blinker: the holds start over, as after a gap
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    i = 0
    for i in range(300):
      feed(d, 10 + i * DT, i)
    i += 1
    feed(d, 10 + i * DT, i, blinker=True, invalid=("carState",))
    reasons = []
    for _ in range(int(3.0 / DT) - 2):
      i += 1
      feed(d, 10 + i * DT, i)
      reasons.append(str(d.pm.sent[-1].laneCenterShadow.reason))
    # 1 s of steering hold, then the 3 s signal hold runs out (review r3: test_daemon.py:599)
    hold = int(1.0 / DT)
    assert set(reasons[:hold - 1]) == {"steering"} and set(reasons[hold + 1:]) == {"signal"}, reasons
    assert d.core.windows.model == []

  def test_periodic_save_reaches_storage_while_running(self):
    # lanecenterd.py:165 -- a periodic save must happen during the drive, not only at stop
    seen = []
    t = [10.0]
    counter = iter(range(10**6))
    holder = {}

    def frame(sm):
      t[0] += DT
      drive_frame(sm, t[0])

    def check(sm):
      deadline = time.monotonic() + 5
      while not holder["d"].saver.idle() and time.monotonic() < deadline:
        time.sleep(0.01)
      seen.append(Params().get(lanecenterd.PARAM_STATE))
      raise KeyboardInterrupt

    sm = FakeSM([frame] * 400 + [check])
    d = holder["d"] = lanecenterd.Daemon(sm, None, FakePM(), Params())
    with mock.patch.object(lanecenterd.messaging, "drain_sock_raw", side_effect=lambda s: can_events(t[0], -0.08, next(counter))), \
         mock.patch.object(lanecenterd, "SAVE_EVERY_S", 0.0), mock.patch.object(lanecenterd.Daemon, "stop") as stop:
      with self.assertRaises(KeyboardInterrupt):
        d.run()
    assert stop.called and d.core.learner.n > 0
    assert seen[0] is not None and seen[0]["n"] > 0  # on disk while running, before any stop


class TestReviewR2Process(OpenpilotTestCase):
  """process.py:36 -- a failed respawn must not raise into the manager loop (it would end manager_thread, and
  manager_cleanup would stop every driving process)."""

  def test_failed_respawn_never_raises_and_is_retried(self):
    import errno
    from openpilot.oniq.lanecenter.process import OptionalProcess
    from openpilot.system.manager import process as mp
    from openpilot.system.manager.process import ensure_running
    from openpilot.system.manager.process_config import managed_processes
    p = managed_processes["lanecenterd"]
    params = Params()
    params.put_bool(lanecenterd.PARAM_ON, True, block=True)
    try:
      with mock.patch.object(OptionalProcess, "RESTART_AFTER_S", 0.3):
        ensure_running([p], True, params, None)
        deadline = time.monotonic() + 10
        while not p.proc.is_alive() and time.monotonic() < deadline:
          time.sleep(0.01)
        os.kill(p.proc.pid, signal.SIGKILL)
        p.proc.join(10)
        ensure_running([p], True, params, None)  # notices the death
        time.sleep(0.4)  # the restart delay expires
        with mock.patch.object(mp.Process, "start", side_effect=OSError(errno.EAGAIN, "Resource temporarily unavailable")) as start:
          ensure_running([p], True, params, None)  # the respawn fails: must not raise
          assert start.called and p.proc is None
          assert TestReviewR1Process.not_running([p]) == set()
          ensure_running([p], True, params, None)  # inside the retry delay: no new attempt
          assert start.call_count == 1
          p.stop()  # stopping a never-started child does not raise either
        time.sleep(0.4)
        ensure_running([p], True, params, None)  # fork works again: it comes back
        deadline = time.monotonic() + 10
        while not (p.proc is not None and p.proc.is_alive()) and time.monotonic() < deadline:
          time.sleep(0.01)
        assert p.proc is not None and p.proc.is_alive()
    finally:
      p.stop()

  def test_failed_first_start_never_raises(self):
    from openpilot.oniq.lanecenter.process import OptionalProcess
    from openpilot.system.manager import process as mp
    from openpilot.system.manager.process import ensure_running
    from openpilot.system.manager.process_config import lane_center_shadow
    p = OptionalProcess("lanecenterd", "openpilot.oniq.lanecenter.lanecenterd", lane_center_shadow)
    params = Params()
    params.put_bool(lanecenterd.PARAM_ON, True, block=True)
    with mock.patch.object(mp.Process, "start", side_effect=OSError("fork")):
      ensure_running([p], True, params, None)
    assert p.proc is None and TestReviewR1Process.not_running([p]) == set()
    ensure_running([p], False, params, None)  # going offroad stops it without raising
    with mock.patch.object(mp.ManagerProcess, "stop", side_effect=ProcessLookupError("gone")):
      assert p.stop() is None  # a failing stop is logged, not raised into the manager


class FailOnceParams:
  """Real Params; the first put waits for `release`, then fails without persisting (as a full volume would)."""

  def __init__(self):
    self.p, self.release, self.started = Params(), threading.Event(), threading.Event()
    self.puts = 0

  def put(self, key, value, block=False):
    self.puts += 1
    if self.puts == 1:
      self.started.set()
      assert self.release.wait(10)
      return  # dropped, like Params.put on a full volume
    self.p.put(key, value, block=True)

  def get(self, key):
    return self.p.get(key)


class TestReviewR3(OpenpilotTestCase):
  def test_stop_retries_an_in_flight_reset_write_that_fails(self):
    # lanecenterd.py:67 -- the immediate reset write is in flight at stop and fails once
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    for i in range(400):
      feed(d, 10 + i * DT, i)
    d.stop()
    assert Params().get(lanecenterd.PARAM_STATE)["n"] > 0
    params = d.saver.params = FailOnceParams()
    feed(d, 10 + 400 * DT, 400, cal=CAL_RECALIBRATING)
    assert params.started.wait(5)  # the reset write is blocked on disk
    threading.Timer(0.3, params.release.set).start()
    t = time.monotonic()
    d.stop()
    assert time.monotonic() - t < 5.0 and params.puts >= 2 and d.saver.saved == d.core.generation
    stored = Params().get(lanecenterd.PARAM_STATE)
    assert stored["resets"] == 1 and stored["n"] == 0
    assert lanecenterd.load(Params()).resets == 1

  def test_flush_gives_up_at_its_deadline_on_a_volume_that_never_recovers(self):
    d = lanecenterd.Daemon(FakeSM(), None, FakePM(), Params())
    for i in range(400):
      feed(d, 10 + i * DT, i)

    class Refusing:
      puts = 0

      def put(self, key, value, block=False):
        Refusing.puts += 1

      def get(self, key):
        return None

    d.saver.params = Refusing()
    t = time.monotonic()
    assert not d.saver.flush(d.core.generation, d.record(), 0.5)
    assert 0.4 < time.monotonic() - t < 2.0 and 1 < Refusing.puts < 100  # retried, but not in a hot loop


class TestReviewR4(OpenpilotTestCase):
  def test_flush_writes_only_the_newest_generation(self):
    # lanecenterd.py:89 -- generation 1 in flight, 2 queued, flush 3 with a 250 ms deadline; 1 is released after
    # 30 ms, 2 would take 450 ms, 3 writes at once. Generation 2 must be dropped, not started.
    recs = {g: {"version": 1, "n": float(g)} for g in (1, 2, 3)}
    gate = threading.Event()
    writes: list = []

    class Timed:
      p = Params()

      def put(self, key, value, block=False):
        g = int(value["n"])
        writes.append(g)
        if g == 1:
          assert gate.wait(5)
        elif g == 2:
          time.sleep(0.45)
        self.p.put(key, value, block=True)

      def get(self, key):
        return self.p.get(key)

    saver = lanecenterd.Saver(Timed())
    saver.request(1, recs[1])
    deadline = time.monotonic() + 5
    while writes != [1] and time.monotonic() < deadline:
      time.sleep(0.005)
    saver.request(2, recs[2])
    threading.Timer(0.03, gate.set).start()
    assert saver.flush(3, recs[3], 0.25)
    assert writes == [1, 3] and saver.saved == 3 and Params().get(lanecenterd.PARAM_STATE) == recs[3]
