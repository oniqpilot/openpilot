"""the E1-A monitor: its stop conditions, session limits, and one live run against fake publishers"""
import threading
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker import monitor
from openpilot.oniq.blinker.monitor import WATCH_ADDRS, Bus, StopCheck, session_refusal, snapshot
from openpilot.oniq.blinker.piggyback import PARAM_MODE, PARAM_TEST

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
    self.assertEqual(100, self.s.sent)

  def test_counters(self):
    for bus in range(3):
      b = CLEAN[bus]
      for moved, reason in ((replace(b, total_error=b.total_error + 1), "totalErrorCnt"), (replace(b, tx_lost=b.tx_lost + 1), "totalTxLostCnt"),
                            (replace(b, bus_off=True), "busOff"), (replace(b, error_passive=True), "errorPassive")):
        out = self.check(10 * MS, {**CLEAN, bus: moved})
        self.assertEqual(1, len(out), (bus, reason))
        self.assertIn(f"bus {bus} {reason}", out[0])

  def test_passive_before_the_request_is_not_a_stop(self):
    start = {**CLEAN, 1: Bus(14454, 2, False, True)}
    s = StopCheck("left", start, 0, 1000 * MS)
    s.can(0, [(a, 0, b"") for a in WATCH_ADDRS])
    self.assertEqual([], s.check(10 * MS, start, True, False, False))
    self.assertEqual(["bus 1 busOff"], s.check(10 * MS, {**start, 1: Bus(14454, 2, True, True)}, True, False, False))

  def test_gaps_between_batches(self):
    self.feed(50 * MS, [])
    self.assertEqual([], self.check(50 * MS))
    self.assertEqual([], self.check(140 * MS))  # the monitor's own lag is not a gap
    self.feed(51 * MS, [a for a in WATCH_ADDRS if a != 0xEA])
    self.assertEqual(["0xEA gap 51 ms"], self.check(51 * MS))
    self.feed(60 * MS)
    self.assertEqual([], self.check(160 * MS))
    self.assertEqual(["no CAN for 101 ms"], self.check(161 * MS))

  def test_only_received_frames_count(self):
    s = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    s.can(0, [(0x16A, 128, b""), (0x16A, 130, b""), (0x16A, 3, b"")])  # echoes, or a bus we do not use
    self.assertIn("0x16A gap never seen", s.stale())
    self.assertEqual(["0x16A gap never seen", "0xEA gap never seen", "0x1A0 gap never seen", "0x12A gap never seen",
                      "0xCB gap never seen"], StopCheck("left", dict(CLEAN), 0, 0).stale())

  def test_our_frames(self):
    self.feed(10 * MS, extra=[ours(3), ours(0), (0x16A, 130, ours(3)[2]), (0x16A, 0, ours(3)[2])])
    self.assertEqual((1, 0), (self.s.sent, self.s.sent_wrong))  # only bus-0 echoes with the side asked for
    self.feed(20 * MS, extra=[ours(4)])
    self.assertEqual(["a piggyback frame for the other side went out"], self.check(20 * MS))

  def test_can_valid(self):
    self.assertEqual(["carState.canValid false"], self.check(10 * MS, can_valid=False))

  def test_lamps(self):
    self.assertEqual(["lamp on the other side"], self.check(10 * MS, right=True))
    s = StopCheck("right", dict(CLEAN), 0, 1000 * MS)
    for t in (10, 2500, 2501):
      s.can(t * MS, [(a, 0, b"") for a in WATCH_ADDRS])
      reasons = s.check(t * MS, CLEAN, True, False, True)
      self.assertEqual(["lamp still on 1.5 s after the request"] if t == 2501 else [], reasons, t)

  def test_snapshot(self):
    def can_state(i):
      return SimpleNamespace(totalErrorCnt=i, totalTxLostCnt=10 + i, busOff=i == 1, errorPassive=i == 2)
    ps = SimpleNamespace(canState0=can_state(0), canState1=can_state(1), canState2=can_state(2))
    self.assertEqual({0: Bus(0, 10, False, False), 1: Bus(1, 11, True, False), 2: Bus(2, 12, False, True)}, snapshot(ps))


class TestSession(unittest.TestCase):
  def test_limits(self):
    s30 = monitor.COOLDOWN_NS
    self.assertIsNone(session_refusal({}, "left", 0))
    self.assertIn("cooldown", str(session_refusal({"last_ns": 0}, "left", s30 - 1)))
    self.assertIsNone(session_refusal({"last_ns": 0}, "left", s30))
    self.assertIn("3 left", str(session_refusal({"last_ns": 0, "left": 3}, "left", s30)))
    self.assertIsNone(session_refusal({"last_ns": 0, "left": 3, "right": 2}, "right", s30))

  def test_usage(self):
    for argv in ([], ["cancel"], ["left"], ["left", "5000"], ["up", "500"]):
      self.assertEqual(2, monitor.main(argv), argv)


class FakeCar(threading.Thread):
  """publishes can, pandaStates and carState at 100 Hz; error_at: seconds after start to add a bus-0 error"""

  def __init__(self, error_at=None, controls_allowed=False):
    super().__init__(daemon=True)
    self.error_at, self.controls_allowed = error_at, controls_allowed
    self.stop_ev = threading.Event()

  def run(self):
    pm = messaging.PubMaster(["can", "pandaStates", "carState"])
    t0 = time.monotonic()
    while not self.stop_ev.is_set():
      can = messaging.new_message("can", len(WATCH_ADDRS))
      for c, addr in zip(can.can, WATCH_ADDRS, strict=True):
        c.address, c.src, c.dat = addr, 0, bytes(32)
      pm.send("can", can)
      ps = messaging.new_message("pandaStates", 1)
      ps.pandaStates[0].controlsAllowed = self.controls_allowed
      ps.pandaStates[0].canState0.totalErrorCnt = int(self.error_at is not None and time.monotonic() - t0 > self.error_at)
      pm.send("pandaStates", ps)
      cs = messaging.new_message("carState")
      cs.carState.canValid = True
      pm.send("carState", cs)
      time.sleep(0.01)


class TestLive(OpenpilotTestCase):
  """main() end to end against fake publishers (the device's messaging and Params, not the car)"""

  def run_main(self, argv, **car):
    old = monitor.SESSION_FILE, monitor.AFTER_NS
    monitor.SESSION_FILE = monitor.Path(Params().get_param_path()).parent / "oniq_blinker_session.json"
    monitor.AFTER_NS = 300 * MS
    fake = FakeCar(**car)
    fake.start()
    try:
      return monitor.main(argv)
    finally:
      fake.stop_ev.set()
      fake.join()
      monitor.SESSION_FILE, monitor.AFTER_NS = old

  def test_clean_request(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(0, self.run_main(["left", "200"]))
    self.assertEqual("left 200", Params().get(PARAM_TEST))  # written (card, not running here, would consume it)
    self.assertEqual(2, self.run_main(["left", "200"]))     # cooldown

  def test_stop_writes_cancel(self):
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(1, self.run_main(["right", "500"], error_at=1.2))
    self.assertEqual("cancel", Params().get(PARAM_TEST))

  def test_refusals(self):
    self.assertEqual(2, self.run_main(["left", "200"]))  # mode 0
    Params().put(PARAM_MODE, 1, block=True)
    self.assertEqual(2, self.run_main(["left", "200"], controls_allowed=True))
    self.assertIsNone(Params().get(PARAM_TEST))


if __name__ == "__main__":
  unittest.main()
