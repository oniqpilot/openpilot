"""the E1-A monitor's stop conditions and session limits (the live loop needs a device: see the report)"""
import unittest
from dataclasses import replace
from types import SimpleNamespace

from openpilot.oniq.blinker import monitor
from openpilot.oniq.blinker.monitor import WATCH_ADDRS, Bus, StopCheck, session_refusal, snapshot

MS = 1_000_000
CLEAN = {0: Bus(0, 0, False, False), 1: Bus(14454, 2, False, False), 2: Bus(0, 0, False, False)}


class TestWatch(unittest.TestCase):
  def setUp(self):
    self.w = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    self.feed(0)

  def feed(self, t, addrs=WATCH_ADDRS, src=0):
    self.w.can(t, [(a, src) for a in addrs])

  def check(self, t, buses=None, can_valid=True, left=False, right=False):
    return self.w.check(t, buses or CLEAN, can_valid, left, right)

  def test_clean_run(self):
    for t in range(10, 6000, 10):
      self.feed(t * MS)
      self.assertEqual([], self.check(t * MS, left=t <= 1300), t)
    self.assertTrue(self.w.done(6000 * MS))
    self.assertFalse(self.w.done(5999 * MS))
    self.assertEqual(10 * MS, self.w.lamp_on_ns)
    self.assertEqual(1310 * MS, self.w.lamp_off_ns)  # the first frame off after the request's end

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
    w = StopCheck("left", start, 0, 1000 * MS)
    w.can(0, [(a, 0) for a in WATCH_ADDRS])
    self.assertEqual([], w.check(10 * MS, start, True, False, False))
    self.assertEqual(["bus 1 busOff"], w.check(10 * MS, {**start, 1: Bus(14454, 2, True, True)}, True, False, False))

  def test_gaps(self):
    self.assertEqual([], self.check(50 * MS))
    self.assertEqual([f"0x{a:X} gap 51 ms" for a in WATCH_ADDRS], self.check(51 * MS))
    self.feed(40 * MS, [a for a in WATCH_ADDRS if a != 0xEA])
    self.assertEqual(["0xEA gap 51 ms"], self.check(51 * MS))

  def test_only_received_frames_count(self):
    w = StopCheck("left", dict(CLEAN), 0, 1000 * MS)
    w.can(0, [(0x16A, 128), (0x16A, 3)])  # openpilot's own sends, or a bus we do not stops
    self.assertIn("0x16A gap never seen", w.stale(0))

  def test_can_valid(self):
    self.assertEqual(["carState.canValid false"], self.check(10 * MS, can_valid=False))

  def test_lamps(self):
    self.assertEqual(["lamp on the other side"], self.check(10 * MS, right=True))
    w = StopCheck("right", dict(CLEAN), 0, 1000 * MS)
    w.can(2500 * MS, [(a, 0) for a in WATCH_ADDRS])
    self.assertEqual([], w.check(10 * MS, CLEAN, True, False, True) + w.check(10 * MS, CLEAN, True, False, False))
    self.assertEqual([], w.check(2500 * MS, CLEAN, True, False, True))
    self.assertEqual(["lamp still on 1.5 s after the request"], w.check(2501 * MS, CLEAN, True, False, True))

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


if __name__ == "__main__":
  unittest.main()
