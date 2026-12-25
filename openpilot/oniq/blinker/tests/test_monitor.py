"""the E1-A monitor: its stop conditions, session limits, and one live run against fake publishers"""
import fcntl
import io
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout, suppress
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker import monitor
from openpilot.oniq.blinker.monitor import TX_STALL_NS, WATCH_ADDRS, Bus, StopCheck, session_refusal, snapshot
from opendbc.car.structs import car
from openpilot.oniq.blinker.piggyback import PARAM_MODE, PARAM_TEST, SPAS_PIGGYBACK, parse_test
from openpilot.oniq.blinker.tests.test_piggyback import stored_mode

ANGLE_CAMERA_SCC = 1024 | 8


def setUpModule():
  unittest.enterModuleContext(patch.object(monitor, "read_mode", stored_mode))  # the car itself never runs mode 1 any more


def car_params(param=ANGLE_CAMERA_SCC | SPAS_PIGGYBACK, model="hyundaiCanfd") -> bytes:
  cp = car.CarParams.new_message()
  sc = car.CarParams.SafetyConfig.new_message()
  sc.safetyModel, sc.safetyParam = model, param
  cp.safetyConfigs = [sc]
  return cp.to_bytes()

MS = 1_000_000
CLEAN = {0: Bus(0, 0, False, False), 1: Bus(14454, 2, False, False), 2: Bus(0, 0, False, False)}


def ours(blink):
  return (0x16A, 128, bytes(16) + bytes([blink << 5]) + bytes(15))


class TestStopCheck(unittest.TestCase):
  def setUp(self):
    self.s = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    self.feed(0)

  def feed(self, t, addrs=WATCH_ADDRS, src=0, extra=()):
    self.s.can(t, [(a, src, b"") for a in addrs] + list(extra))

  def check(self, t, buses=None, can_valid=True, left=False, right=False):
    return self.s.check(t, buses or CLEAN, can_valid, left, right)

  def test_clean_run(self):
    for t in range(10, 6000, 10):
      self.feed(t * MS, extra=[ours(3)] if t <= 1000 else [])
      self.assertEqual([], self.check(t * MS, left=t <= 1300), t)
    self.assertTrue(self.s.done(6000 * MS))
    self.assertFalse(self.s.done(5999 * MS))
    self.assertEqual(10 * MS, self.s.lamp_on_ns)
    self.assertEqual(1310 * MS, self.s.lamp_off_ns)  # the first frame off after the request's end
    self.assertEqual(100, self.s.submitted)

  def test_counters(self):
    for bus in range(3):
      b = CLEAN[bus]
      for moved, reason in ((replace(b, total_error=b.total_error + 1), "totalErrorCnt"), (replace(b, tx_lost=b.tx_lost + 1), "totalTxLostCnt"),
                            (replace(b, bus_off=True), "busOff"), (replace(b, error_passive=True), "errorPassive")):
        out = self.check(10 * MS, {**CLEAN, bus: moved})
        self.assertEqual(1, len(out), (bus, reason))
        assert f"bus {bus} {reason}" in out[0]

  def test_passive_before_the_request_is_not_a_stop(self):
    start = {**CLEAN, 1: Bus(14454, 2, False, True)}
    s = StopCheck("left", start, 0, 1000 * MS)
    s.can(0, [(a, 0, b"") for a in WATCH_ADDRS])
    self.assertEqual([], s.check(10 * MS, start, True, False, False))
    self.assertEqual(["bus 1 busOff"], s.check(10 * MS, {**start, 1: Bus(14454, 2, True, True)}, True, False, False))

  def test_gaps_between_batches(self):
    others = [a for a in WATCH_ADDRS if a != 0xEA]
    for t in range(10, 60, 10):
      self.feed(t * MS, others)
    self.assertEqual([], self.check(50 * MS))  # 0xEA last at 0: 50 ms is not over the limit
    self.assertEqual([], self.check(140 * MS))  # the monitor's own lag is not a gap: only batch times count
    self.feed(51 * MS, others)
    self.assertEqual(["0xEA gap 51 ms"], self.check(51 * MS))
    s = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    s.can(0, [(a, 0, b"") for a in WATCH_ADDRS])
    self.assertEqual([], s.check(100 * MS, CLEAN, True, False, False))
    self.assertEqual(["no CAN for 101 ms"], s.check(101 * MS, CLEAN, True, False, False))

  def test_gap_kept_when_the_frame_returns_before_the_check(self):
    # review r1: SPAS2 at 0 ms, absent from the batches up to 55 ms, back at 60 ms, and the check runs only after the
    # 60 ms batch: the 60 ms gap still stops it (found as the batch arrives, not from the last frame afterwards)
    others = [a for a in WATCH_ADDRS if a != 0x16A]
    for t in (10, 20, 30, 40, 50, 55):
      self.feed(t * MS, others)
    self.feed(60 * MS)
    self.assertEqual(["0x16A gap 60 ms"], self.check(60 * MS))
    self.feed(70 * MS)
    self.assertEqual(["0x16A gap 60 ms"], self.check(70 * MS))  # and stays a stop
    s = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    s.can(0, [(a, 0, b"") for a in WATCH_ADDRS])
    s.can(50 * MS, [(a, 0, b"") for a in WATCH_ADDRS])  # exactly 50 ms: not a gap
    self.assertEqual([], s.check(50 * MS, CLEAN, True, False, False))

  def test_only_received_frames_count(self):
    s = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    s.can(0, [(0x16A, 128, b""), (0x16A, 130, b""), (0x16A, 3, b"")])  # echoes, or a bus we do not use
    assert "0x16A gap never seen" in s.stale()
    self.assertEqual(["0x16A gap never seen", "0xEA gap never seen", "0x1A0 gap never seen", "0x12A gap never seen",
                      "0xCB gap never seen"], StopCheck("left", dict(CLEAN), 0, 0).stale())

  def test_our_frames(self):
    self.feed(10 * MS, extra=[ours(3), ours(0), (0x16A, 130, ours(3)[2]), (0x16A, 0, ours(3)[2])])
    self.assertEqual((1, 0), (self.s.submitted, self.s.submitted_wrong))  # only bus-0 echoes with the side asked for
    self.feed(20 * MS, extra=[ours(4)])
    self.assertEqual(["a piggyback frame for the other side was submitted"], self.check(20 * MS))

  def test_can_valid(self):
    self.assertEqual(["carState.canValid false"], self.check(10 * MS, can_valid=False))

  def test_lamps(self):
    self.assertEqual(["lamp on the other side"], self.check(10 * MS, right=True))
    s = StopCheck("right", dict(CLEAN), 0, 1000 * MS)
    for t in range(10, 2510, 10):
      s.can(t * MS, [(a, 0, b"") for a in WATCH_ADDRS])
      reasons = s.check(t * MS, CLEAN, True, False, True)
      self.assertEqual([], reasons, t)
    s.can(2501 * MS, [(a, 0, b"") for a in WATCH_ADDRS])
    self.assertEqual(["lamp still on 1.5 s after the request"], s.check(2501 * MS, CLEAN, True, False, True))

  def test_snapshot(self):
    def can_state(i):
      return SimpleNamespace(totalErrorCnt=i, totalTxLostCnt=10 + i, busOff=i == 1, errorPassive=i == 2, totalTxCnt=20 + i,
                             totalRxCnt=30 + i)
    ps = SimpleNamespace(canState0=can_state(0), canState1=can_state(1), canState2=can_state(2))
    self.assertEqual({0: Bus(0, 10, False, False, 20, 30), 1: Bus(1, 11, True, False, 21, 31), 2: Bus(2, 12, False, True, 22, 32)},
                     snapshot(ps))

  def test_track(self):
    s = StopCheck("left", {}, 0, 0)
    s.track(CLEAN, 100 * MS)
    self.assertEqual(set(), s.tx_moved)  # one sample shows no movement
    s.track({**CLEAN, 0: replace(CLEAN[0], total_tx=5, total_rx=7), 1: replace(CLEAN[1], total_rx=99)}, 200 * MS)
    s.track({**CLEAN, 0: replace(CLEAN[0], total_tx=5, total_rx=9), 1: replace(CLEAN[1], total_rx=99)}, 300 * MS)
    self.assertEqual({0}, s.tx_moved)  # RX alone (core 1) is not TX
    self.assertEqual((5, 7, 200 * MS), s.tx_last[0])  # the sample where TX last moved, with its RX then


class TestTxStall(unittest.TestCase):
  """a stuck TX FIFO moves no error counter: TX holding still while RX rises on a watched core, or txBufferOverflow up"""

  def setUp(self):
    self.s = StopCheck("left", dict(CLEAN), 0, 1000 * MS, tx_buses=frozenset({0}), start_overflow=4)
    self.fed = 0
    self.s.can(0, [(a, 0, b"") for a in WATCH_ADDRS])

  def check(self, t, tx, rx, bus=0, overflow=4, ps_ns=None):
    """ps_ns: the pandaStates sample's log time (None: a fresh sample at t)"""
    while self.fed < t:  # CAN batches every 10 ms up to t, so the gap checks stay quiet
      self.fed = min(self.fed + 10 * MS, t)
      self.s.can(self.fed, [(a, 0, b"") for a in WATCH_ADDRS])
    return self.s.check(t, {**CLEAN, bus: replace(CLEAN[bus], total_tx=tx, total_rx=rx)}, True, False, False, overflow,
                        t if ps_ns is None else ps_ns)

  def test_reused_sample_is_not_a_stall(self):
    # review r7: TX held and RX rose in the 100 ms sample, then TX resumed but no new pandaStates arrived. The monitor
    # still holds the 100 ms sample at 310 ms: it shows a 100 ms interval, not over 300 ms
    self.assertEqual([], self.check(100 * MS, tx=0, rx=20))
    self.assertEqual([], self.check(310 * MS, tx=0, rx=20, ps_ns=100 * MS))
    self.assertEqual([], self.check(450 * MS, tx=0, rx=20, ps_ns=100 * MS))
    self.assertEqual([], self.check(460 * MS, tx=15, rx=40))  # the next sample: TX moved, nothing to judge
    # a sample that really is over 300 ms after the last TX move still stops, whenever it is checked
    self.assertEqual(["bus 0 TX stalled: totalTxCnt 15 for 301 ms while totalRxCnt rose"],
                     self.check(770 * MS, tx=15, rx=60, ps_ns=761 * MS))

  def test_tx_move_timed_by_its_sample(self):
    # the sample where TX last moved was logged at 100 ms but read at 300 ms: the interval starts at 100 ms
    self.assertEqual([], self.check(300 * MS, tx=10, rx=20, ps_ns=100 * MS))
    self.assertEqual([], self.check(400 * MS, tx=10, rx=40))
    self.assertEqual(["bus 0 TX stalled: totalTxCnt 10 for 301 ms while totalRxCnt rose"], self.check(401 * MS, tx=10, rx=60))

  def test_arm(self):
    def ps(tx, overflow):
      cs = {f"canState{i}": SimpleNamespace(totalErrorCnt=0, totalTxLostCnt=0, busOff=False, errorPassive=False, totalTxCnt=tx * (i != 1),
                                            totalRxCnt=tx) for i in range(3)}
      return SimpleNamespace(txBufferOverflow=overflow, **cs)
    still = StopCheck("left", {}, 0, 0)
    still.track(snapshot(ps(5, 2)), 50 * MS)
    still.track(snapshot(ps(5, 2)), 950 * MS)
    self.assertFalse(still.arm(ps(5, 2), 1000 * MS, 200))  # no TX in the preflight: refuse
    self.assertFalse(StopCheck("left", {}, 0, 0).arm(ps(9, 2), 1000 * MS, 200))  # no preflight sample
    s = StopCheck("left", {}, 0, 0)
    s.track(snapshot(ps(5, 2)), 50 * MS)
    s.track(snapshot(ps(9, 2)), 950 * MS)
    self.assertTrue(s.arm(ps(9, 2), 1000 * MS, 200))
    self.assertEqual((frozenset({0, 2}), 2, 1000 * MS, 1200 * MS), (s.tx_buses, s.start_overflow, s.start_ns, s.end_ns))
    # the stall interval starts at the sample where TX last moved (950 ms), not at the request's start (1000 ms)
    held = {**s.start, 0: replace(s.start[0], total_rx=99)}
    self.assertIn("bus 0 TX stalled: totalTxCnt 9 for 301 ms while totalRxCnt rose", s.check(1251 * MS, held, True, False, False, 2, 1251 * MS))

  def test_before_the_request(self):
    # review r8: what main asks right before writing the request, against the snapshot sample itself
    def armed(samples):
      s = StopCheck("left", {}, 0, 0)
      for t, tx, rx in samples:
        s.track({**CLEAN, 0: replace(CLEAN[0], total_tx=tx, total_rx=rx)}, t * MS)
      self.assertTrue(s.arm(SimpleNamespace(txBufferOverflow=0, **{f"canState{i}": SimpleNamespace(
        totalErrorCnt=b.total_error, totalTxLostCnt=b.tx_lost, busOff=b.bus_off, errorPassive=b.error_passive,
        totalTxCnt=samples[-1][1] if i == 0 else b.total_tx, totalRxCnt=samples[-1][2] if i == 0 else b.total_rx)
        for i, b in CLEAN.items()}), 1010 * MS, 200))
      return s
    # TX moves through 400 ms, then pandaStates stops: at 1010 ms the snapshot sample is 610 ms old
    s = armed([(0, 0, 0), (100, 10, 10), (200, 20, 20), (300, 30, 30), (400, 40, 40)])
    self.assertEqual(["no pandaStates for 610 ms"], s.panda_reasons(1010 * MS, s.start, 0, 400 * MS))
    self.assertEqual([], s.panda_reasons(900 * MS, s.start, 0, 400 * MS))  # 500 ms old: not over
    # pandaStates goes on, but TX stopped at 400 ms while RX rose: the stall began in the preflight
    s = armed([(0, 0, 0), (200, 20, 20), (400, 40, 40), (600, 40, 60), (800, 40, 80), (1000, 40, 100)])
    self.assertEqual(["bus 0 TX stalled: totalTxCnt 40 for 600 ms while totalRxCnt rose"], s.panda_reasons(1010 * MS, s.start, 0, 1000 * MS))
    s = armed([(0, 0, 0), (200, 20, 20), (400, 40, 40), (700, 40, 70)])
    self.assertEqual([], s.panda_reasons(1010 * MS, s.start, 0, 700 * MS))  # 300 ms: not over

  def test_no_pandastates(self):
    self.assertEqual([], self.check(600 * MS, tx=0, rx=0, ps_ns=100 * MS))
    self.assertEqual(["no pandaStates for 501 ms"], self.check(601 * MS, tx=0, rx=0, ps_ns=100 * MS))

  def test_moving_tx_is_clean(self):
    for i, t in enumerate(range(100, 3000, 100), start=1):
      self.assertEqual([], self.check(t * MS, tx=10 * i, rx=20 * i), t)

  def test_stall_stops_after_the_limit(self):
    self.assertEqual([], self.check(100 * MS, tx=10, rx=20))  # TX last moved at 100 ms
    self.assertEqual([], self.check(200 * MS, tx=10, rx=40))
    self.assertEqual([], self.check(100 * MS + TX_STALL_NS, tx=10, rx=60))  # 300 ms is not over the limit
    self.assertEqual(["bus 0 TX stalled: totalTxCnt 10 for 301 ms while totalRxCnt rose"],
                     self.check(101 * MS + TX_STALL_NS, tx=10, rx=80))

  def test_stall_from_the_snapshot(self):
    # TX never moves after the snapshot: measured from the request's start
    self.assertEqual([], self.check(TX_STALL_NS, tx=0, rx=5))
    self.assertEqual(["bus 0 TX stalled: totalTxCnt 0 for 301 ms while totalRxCnt rose"], self.check(TX_STALL_NS + MS, tx=0, rx=5))

  def test_no_rx_is_not_a_stall(self):
    # a stale pandaStates (both counters still) is not a stall: the "no CAN" and gap checks cover a silent bus
    self.assertEqual([], self.check(2000 * MS, tx=0, rx=0))
    self.assertEqual([], self.check(2100 * MS, tx=10, rx=20))  # TX moves with RX at 20 ...
    self.assertEqual([], self.check(4000 * MS, tx=10, rx=20))  # ... then neither moves: RX is compared with its value then

  def test_unwatched_core_is_not_checked(self):
    # core 1: RX without TX before the request (nothing to forward there), so it is not in tx_buses
    self.assertEqual([], self.check(2000 * MS, tx=0, rx=500, bus=1))

  def test_tx_moving_again_resets_the_clock(self):
    self.assertEqual([], self.check(250 * MS, tx=0, rx=10))
    self.assertEqual([], self.check(290 * MS, tx=1, rx=11))
    self.assertEqual([], self.check(590 * MS, tx=1, rx=30))  # 300 ms since TX moved at 290
    self.assertEqual(["bus 0 TX stalled: totalTxCnt 1 for 301 ms while totalRxCnt rose"], self.check(591 * MS, tx=1, rx=31))

  def test_overflow(self):
    self.assertEqual([], self.check(100 * MS, tx=10, rx=20, overflow=4))
    self.assertEqual(["txBufferOverflow 4 -> 5"], self.check(200 * MS, tx=20, rx=40, overflow=5))


class TestSay(unittest.TestCase):
  """review r2 (4): text after the request is written never blocks on a full pipe"""

  def test_full_pipe_drops_the_text(self):
    r, w = os.pipe()
    try:
      os.set_blocking(w, False)
      with suppress(BlockingIOError):
        while True:
          os.write(w, b"x" * 65536)
      os.set_blocking(w, True)
      t = threading.Thread(target=monitor.say, args=("STOP", w), daemon=True)
      t.start()
      t.join(2)
      self.assertFalse(t.is_alive())  # a blocking write would hang here
      self.assertTrue(os.get_blocking(w))  # restored
    finally:
      os.close(r)
      os.close(w)

  def test_writes_when_there_is_room(self):
    r, w = os.pipe()
    try:
      monitor.say("sent left", w)
      self.assertEqual(b"sent left\n", os.read(r, 100))
    finally:
      os.close(r)
      os.close(w)

  def test_stdout_without_a_file_descriptor(self):
    # review r3 (3): under unittest -b (or any io.StringIO stdout) fileno() raises io.UnsupportedOperation
    out = io.StringIO()
    with redirect_stdout(out):
      monitor.say("sent left")
    self.assertEqual("sent left\n", out.getvalue())

  def test_failing_write_is_dropped(self):
    class Broken(io.StringIO):
      def write(self, s):
        raise ValueError("closed")
    with redirect_stdout(Broken()):
      monitor.say("STOP")  # does not raise


class TestSession(unittest.TestCase):
  def test_limits(self):
    s30 = monitor.COOLDOWN_NS
    self.assertIsNone(session_refusal({}, "left", 0))
    assert "cooldown" in str(session_refusal({"last_ns": 0}, "left", s30 - 1))
    self.assertIsNone(session_refusal({"last_ns": 0}, "left", s30))
    assert "3 left" in str(session_refusal({"last_ns": 0, "left": 3}, "left", s30))
    self.assertIsNone(session_refusal({"last_ns": 0, "left": 3, "right": 2}, "right", s30))

  def test_usage(self):
    for argv in ([], ["cancel"], ["left"], ["left", "5000"], ["up", "500"]):
      self.assertEqual(2, monitor.main(argv), argv)


class TestActive(unittest.TestCase):
  """review r1 (3): the piggyback must be active in this onroad session, not only set in the param"""

  def test_inactive(self):
    on = SimpleNamespace(safetyModel="hyundaiCanfd", safetyParam=ANGLE_CAMERA_SCC | SPAS_PIGGYBACK)
    self.assertIsNone(monitor.inactive(car_params(), on))
    self.assertIn("CarParams", monitor.inactive(car_params(ANGLE_CAMERA_SCC), on))  # card started with the param at 0
    self.assertIn("CarParams", monitor.inactive(car_params(model="noOutput"), on))
    self.assertIn("pandaStates", monitor.inactive(car_params(), SimpleNamespace(safetyModel="hyundaiCanfd", safetyParam=ANGLE_CAMERA_SCC)))
    self.assertIn("pandaStates", monitor.inactive(car_params(), SimpleNamespace(safetyModel="noOutput", safetyParam=on.safetyParam)))
    self.assertIn("no CarParams", monitor.inactive(None, on))
    self.assertIn("unreadable", monitor.inactive(b"\x00garbage", on))
    self.assertIn("CarParams", monitor.inactive(car.CarParams.new_message().to_bytes(), on))  # no safety config


class FakeCar(threading.Thread):
  """publishes can, pandaStates and carState at 100 Hz; error_at: seconds after start to add a bus-0 error"""

  def __init__(self, error_at=None, controls_allowed=False, spas_gap=None, echo_until=None, tx_stall_at=None, overflow_at=None,
               ps_stop_at=None, bus_off_at=None, panda_param=ANGLE_CAMERA_SCC | SPAS_PIGGYBACK):
    super().__init__(daemon=True)
    self.panda_param = panda_param  # pandaStates safetyParam (hyundaiCanfd)
    self.error_at, self.controls_allowed = error_at, controls_allowed
    self.tx_stall_at = tx_stall_at  # seconds after start from which bus 0 TX holds still (RX goes on); 0: TX never moves
    self.overflow_at = overflow_at  # seconds after start from which txBufferOverflow is 1
    self.ps_stop_at = ps_stop_at    # seconds after start from which no pandaStates is published
    self.bus_off_at = bus_off_at    # seconds after start from which canState1 reports busOff
    self.spas_gap = spas_gap      # (from, to) seconds after start without 0x16A
    self.echo_until = echo_until  # seconds after start with a src-128 0x16A echo in every batch
    self.stop_ev = threading.Event()

  def run(self):
    pm = messaging.PubMaster(["can", "pandaStates", "carState"])
    t0 = time.monotonic()
    while not self.stop_ev.is_set():
      t = time.monotonic() - t0
      gap = self.spas_gap is not None and self.spas_gap[0] <= t < self.spas_gap[1]
      frames = [(a, 0, bytes(32)) for a in WATCH_ADDRS if not (gap and a == 0x16A)]
      if self.echo_until is not None and t < self.echo_until:
        frames.append(ours(3))
      can = messaging.new_message("can", len(frames))
      for c, (addr, src, dat) in zip(can.can, frames, strict=True):
        c.address, c.src, c.dat = addr, src, dat
      pm.send("can", can)
      ps = messaging.new_message("pandaStates", 1)
      ps.pandaStates[0].controlsAllowed = self.controls_allowed
      ps.pandaStates[0].safetyModel = "hyundaiCanfd"
      ps.pandaStates[0].safetyParam = self.panda_param
      ps.pandaStates[0].canState0.totalErrorCnt = int(self.error_at is not None and time.monotonic() - t0 > self.error_at)
      n = int(t * 100)  # forwarding: one frame each way per batch
      stalled = self.tx_stall_at is not None and t >= self.tx_stall_at
      ps.pandaStates[0].canState0.totalTxCnt = int(self.tx_stall_at * 100) if stalled else n
      ps.pandaStates[0].canState0.totalRxCnt = n
      ps.pandaStates[0].canState2.totalTxCnt = 0 if self.tx_stall_at == 0 else n
      ps.pandaStates[0].canState2.totalRxCnt = n
      ps.pandaStates[0].txBufferOverflow = int(self.overflow_at is not None and t >= self.overflow_at)
      ps.pandaStates[0].canState1.busOff = self.bus_off_at is not None and t >= self.bus_off_at
      if self.ps_stop_at is None or t < self.ps_stop_at:
        pm.send("pandaStates", ps)
      cs = messaging.new_message("carState")
      cs.carState.canValid = True
      pm.send("carState", cs)
      time.sleep(0.01)


class TestLive(OpenpilotTestCase):
  """main() end to end against fake publishers (the device's messaging and Params, not the car). main's 1 s preflight
  starts ~2 ms after FakeCar: faults meant for after the request come at 1.4 s (not near the preflight's end), faults
  meant for the preflight at 0.4 s or earlier"""

  def setUp(self):
    super().setUp()
    self.dir = monitor.Path(Params().get_param_path()).parent
    self.old = monitor.SESSION_DIR, monitor.AFTER_NS
    monitor.SESSION_DIR = self.dir / "oniq_blinker"
    monitor.AFTER_NS = 300 * MS

  def tearDown(self):
    monitor.SESSION_DIR, monitor.AFTER_NS = self.old
    super().tearDown()

  def run_main(self, argv, cp=None, **car):
    Params().put("CarParams", car_params() if cp is None else cp, block=True)  # what card wrote at this onroad start
    fake = self.fake = FakeCar(**car)
    fake.start()
    try:
      return monitor.main(argv)
    finally:
      fake.stop_ev.set()
      fake.join()

  def session_file(self):
    return monitor.SESSION_DIR / monitor.SESSION_NAME

  def lock_file(self):
    return monitor.SESSION_DIR / monitor.LOCK_NAME

  def test_clean_request(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(0, self.run_main(["left", "200"]))
    value = Params().get(PARAM_TEST)  # written with a token, so card sees a change every time
    self.assertRegex(value, r"^left 200 [0-9]+$")
    self.assertEqual(("left", 200), parse_test(value))
    self.assertEqual(2, self.run_main(["left", "200"]))     # cooldown

  def test_clean_request_with_buffered_stdout(self):
    # review r3 (3): stdout captured in an io.StringIO (unittest -b) must not turn a clean request into a cancel
    Params().put(PARAM_MODE, 1, block=True)
    out = io.StringIO()
    with redirect_stdout(out):
      self.assertEqual(0, self.run_main(["left", "200"]))
    self.assertRegex(Params().get(PARAM_TEST), r"^left 200 [0-9]+$")  # not overwritten by a cancel
    self.assertIn("sent left 200 ms", out.getvalue())
    self.assertIn("done:", out.getvalue())

  def test_stop_writes_cancel(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(1, self.run_main(["right", "1000"], error_at=1.4))
    self.assertRegex(Params().get(PARAM_TEST), r"^cancel [0-9]+$")
    self.assertEqual(("cancel", 0), parse_test(Params().get(PARAM_TEST)))

  def test_preflight_gap_refuses(self):
    # review r2: a 0x16A gap in the 1 s before the request, recovered by its end, refuses the request (r1 wrote it, used a
    # session attempt and canceled it at the first check)
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], spas_gap=(0.2, 0.3)))
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertFalse(self.session_file().exists())
    self.assertEqual(0, self.run_main(["left", "200"]))  # nothing used: the next clean run goes

  def test_preflight_echo_refuses(self):
    # FakeCar echoes left piggyback frames: they count as submitted for a left request and as the other side for a
    # right one (review r3: both counts refuse)
    Params().put(PARAM_MODE, 1, block=True)
    for side in ("left", "right"):
      with self.subTest(side=side):
        self.assertEqual(2, self.run_main([side, "200"], echo_until=0.5))
        self.assertIsNone(Params().get(PARAM_TEST))

  def test_tx_stall_writes_cancel(self):
    # bus 0 TX stops 1.4 s in (the request starts after the 1 s preflight): no error counter moves, the stall check stops it
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(1, self.run_main(["left", "1000"], tx_stall_at=1.4))
    self.assertEqual(("cancel", 0), parse_test(Params().get(PARAM_TEST)))

  def test_overflow_writes_cancel(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(1, self.run_main(["left", "1000"], overflow_at=1.4))
    self.assertEqual(("cancel", 0), parse_test(Params().get(PARAM_TEST)))

  def test_pandastates_stopping_writes_cancel(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(1, self.run_main(["left", "1000"], ps_stop_at=1.4))
    self.assertEqual(("cancel", 0), parse_test(Params().get(PARAM_TEST)))

  def test_pandastates_aging_out_during_the_record_refuses(self):
    # bundle-3 review r1 (1): every check before the record passes; pandaStates stops as the attempt is recorded, which
    # then takes 0.6 s. The newest sample is over 0.5 s old at the write: refused, nothing written
    Params().put(PARAM_MODE, 1, block=True)
    real = monitor.record_attempt

    def slow(*a):
      self.fake.ps_stop_at = 0.  # no pandaStates from now on
      real(*a)
      time.sleep(0.6)
    monitor.record_attempt = slow
    out = io.StringIO()
    try:
      with redirect_stdout(out):
        self.assertEqual(2, self.run_main(["left", "1000"]))
    finally:
      monitor.record_attempt = real
    self.assertIn("refused: after recording the attempt: no pandaStates for", out.getvalue())
    self.assertIsNone(Params().get(PARAM_TEST))

  def test_slow_record_with_fresh_pandastates_goes_on(self):
    # bundle-3 review r1 (1): the check after the record reads the newest sample, so a slow record alone refuses nothing
    Params().put(PARAM_MODE, 1, block=True)
    real = monitor.record_attempt

    def slow(*a):
      real(*a)
      time.sleep(0.6)
    monitor.record_attempt = slow
    try:
      self.assertEqual(0, self.run_main(["left", "200"]))
    finally:
      monitor.record_attempt = real
    self.assertEqual(("left", 200), parse_test(Params().get(PARAM_TEST)))

  def test_stale_pandastates_before_the_request_refuses(self):
    # review r8: TX moves, then pandaStates stops 0.4 s into the 1 s preflight: the snapshot sample is ~0.6 s old at the
    # write. Refused: nothing written, no session attempt used
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], ps_stop_at=0.4))
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertFalse(self.session_file().exists())

  def test_bus_off_in_the_preflight_refuses(self):
    # review r9: pandaStates fresh and TX moving, but bus 1 is bus-off in the last preflight samples (from 0.85 s; the
    # preflight ends at ~1.0 s). The pre-write check refuses: no lamp request, no session attempt (without it the
    # request would be written and only the first live check would cancel it, exit 1)
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], bus_off_at=0.85))
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertFalse(self.session_file().exists())

  def test_tx_stall_in_the_preflight_refuses(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], tx_stall_at=0.4))
    self.assertIsNone(Params().get(PARAM_TEST))

  def test_overflow_before_the_request_is_not_a_stop(self):
    # txBufferOverflow counts since the panda booted: only a rise against the snapshot stops
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(0, self.run_main(["left", "200"], overflow_at=0))

  def test_no_tx_before_refuses(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], tx_stall_at=0))
    self.assertIsNone(Params().get(PARAM_TEST))

  def test_second_monitor_refuses(self):
    # review r1 (1): another monitor holds the lock: refused before the session is read, nothing written or recorded
    Params().put(PARAM_MODE, 1, block=True)
    monitor.private_dir()
    with open(self.lock_file(), "a") as other:
      fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
      self.assertEqual(2, self.run_main(["left", "200"]))
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertFalse(self.session_file().exists())
    self.assertEqual(0, self.run_main(["left", "200"]))  # the lock is free again

  def test_lock_held_until_the_monitor_exits(self):
    # the lock covers the session read, the check, the record and the stop checks: a second instance started while the first
    # one still runs is refused by the lock itself (not only by the cooldown it would read after the record)
    Params().put(PARAM_MODE, 1, block=True)
    held = []
    real = monitor.record_attempt

    def record(*a):
      real(*a)
      with open(self.lock_file(), "a") as other:
        try:
          fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
          held.append(False)
        except OSError:
          held.append(True)
    monitor.record_attempt = record
    try:
      self.assertEqual(0, self.run_main(["left", "200"]))
    finally:
      monitor.record_attempt = real
    self.assertEqual([True], held)

  def test_unwritable_session_file_writes_nothing(self):
    # review r1 (2): the attempt is recorded before the request; if that fails, no request is written
    Params().put(PARAM_MODE, 1, block=True)
    monitor.private_dir()
    self.lock_file().touch(0o600)  # the lock opens; the record (a new file in the directory) cannot be written
    os.chmod(monitor.SESSION_DIR, 0o500)
    try:
      self.assertEqual(2, self.run_main(["left", "200"]))
    finally:
      os.chmod(monitor.SESSION_DIR, 0o700)
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertFalse(self.session_file().exists())

  def test_failure_after_the_write_cancels(self):
    # review r1 (2): anything that ends the monitor after the request was written (here an exception in the stop-check loop)
    # writes "cancel" on the way out
    Params().put(PARAM_MODE, 1, block=True)
    real = StopCheck.check

    def boom(*a, **k):
      raise RuntimeError("boom")
    StopCheck.check = boom
    try:
      with self.assertRaises(RuntimeError):
        self.run_main(["left", "1000"])
    finally:
      StopCheck.check = real
    self.assertEqual(("cancel", 0), parse_test(Params().get(PARAM_TEST)))
    self.assertEqual(1, monitor.json.loads(self.session_file().read_text())["left"])  # recorded before the write

  def assert_refused_untouched(self, victim, data=b"victim\n"):
    self.assertEqual(2, self.run_main(["left", "200"]))
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertEqual(data, victim.read_bytes())

  def test_symlinked_session_dir_refuses(self):
    # review r2 (3): another user plants the directory as a link to somewhere the monitor can write: refused, nothing
    # created or written there
    Params().put(PARAM_MODE, 1, block=True)
    with tempfile.TemporaryDirectory() as d:
      target = monitor.Path(d)
      os.symlink(target, monitor.SESSION_DIR)
      self.assertEqual(2, self.run_main(["left", "200"]))
      self.assertEqual([], list(target.iterdir()))
    self.assertIsNone(Params().get(PARAM_TEST))

  def test_open_session_dir_refuses(self):
    Params().put(PARAM_MODE, 1, block=True)
    os.mkdir(monitor.SESSION_DIR, 0o700)
    os.chmod(monitor.SESSION_DIR, 0o777)  # anyone could plant a link in it
    self.assertEqual(2, self.run_main(["left", "200"]))
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertEqual([], list(monitor.SESSION_DIR.iterdir()))

  def test_symlinked_files_are_not_followed(self):
    # links planted in the directory (as by an earlier owner): the lock and the session file are never opened through
    # them, and the record replaces a link instead of writing through it
    Params().put(PARAM_MODE, 1, block=True)
    with tempfile.TemporaryDirectory() as d:
      victim = monitor.Path(d) / "victim"
      victim.write_bytes(b"victim\n")
      monitor.private_dir()
      os.symlink(victim, self.lock_file())
      self.assert_refused_untouched(victim)  # the lock
      self.lock_file().unlink()
      victim.write_bytes(b"{}")  # valid JSON: followed, it would read as an empty session and go on
      os.symlink(victim, self.session_file())
      self.assert_refused_untouched(victim, b"{}")  # the session read
      self.session_file().unlink()
      victim.write_bytes(b"victim\n")
      for name in (".session-x", "session.json.tmp"):  # the staging names an attacker might guess
        os.symlink(victim, monitor.SESSION_DIR / name)
      self.assertEqual(0, self.run_main(["left", "200"]))
      self.assertEqual(b"victim\n", victim.read_bytes())
      self.assertFalse(self.session_file().is_symlink())
      self.assertEqual(1, monitor.json.loads(self.session_file().read_text())["left"])

  @unittest.skipUnless(hasattr(os, "lchmod"), "symlink modes are fixed at 0777 here, so the mode check alone refuses them")
  def test_symlink_with_private_mode_is_refused(self):
    # a link whose own mode looks private (lchmod, macOS) still is not a directory
    with tempfile.TemporaryDirectory() as d:
      os.symlink(d, monitor.SESSION_DIR)
      os.lchmod(monitor.SESSION_DIR, 0o700)
      with self.assertRaisesRegex(OSError, "not a directory"):
        monitor.private_dir()

  def test_record_replaces_a_link_at_the_session_name(self):
    # unit: a link at the session name is replaced by the new file; its target keeps its bytes
    monitor.private_dir()
    with tempfile.TemporaryDirectory() as d:
      victim = monitor.Path(d) / "victim"
      victim.write_bytes(b"victim\n")
      os.symlink(victim, self.session_file())
      monitor.record_attempt({}, "right", 5)
      self.assertEqual(b"victim\n", victim.read_bytes())
      self.assertFalse(self.session_file().is_symlink())
      self.assertEqual({"last_ns": 5, "right": 1}, monitor.json.loads(self.session_file().read_text()))
      self.assertEqual([monitor.SESSION_NAME], [p.name for p in monitor.SESSION_DIR.iterdir()])  # no staging file left

  def test_cancel_is_written_before_the_stop_message(self):
    # review r2 (4): the STOP text could block on a full stdout pipe; the cancel is written before any text
    Params().put(PARAM_MODE, 1, block=True)
    seen = []
    real = monitor.say

    def say(text, fd=None):
      seen.append((text.split(" ")[0], parse_test(Params().get(PARAM_TEST))))
    monitor.say = say
    try:
      self.assertEqual(1, self.run_main(["right", "1000"], error_at=1.4))
    finally:
      monitor.say = real
    self.assertEqual([("sent", ("right", 1000)), ("STOP", ("cancel", 0))], seen)

  def test_param_flipped_during_the_session_refuses(self):
    # review r1 (3): OniqBlinkerPiggyback set to 1 after card started this session with 0: card's CarParams and the
    # panda's safety param carry no flag, so the request is refused, not written (card would ignore it anyway)
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], cp=car_params(ANGLE_CAMERA_SCC), panda_param=ANGLE_CAMERA_SCC))
    self.assertEqual(2, self.run_main(["left", "200"], cp=car_params(ANGLE_CAMERA_SCC)))  # CarParams alone
    self.assertEqual(2, self.run_main(["left", "200"], panda_param=ANGLE_CAMERA_SCC))  # panda alone
    self.assertIsNone(Params().get(PARAM_TEST))
    self.assertFalse(self.session_file().exists())

  def test_refusals(self):
    self.assertEqual(2, self.run_main(["left", "200"]))  # mode 0
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], controls_allowed=True))
    self.assertIsNone(Params().get(PARAM_TEST))


if __name__ == "__main__":
  unittest.main()
