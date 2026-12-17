"""bench_replay's checks on synthetic events: frame lengths it cannot index, and a run whose requests produced nothing"""
import unittest

from opendbc.car.structs import CarParams
from openpilot.oniq.blinker import bench_replay as br
from openpilot.oniq.blinker.bench_replay import LEFT, SPAS2, SPAS_PIGGYBACK, Event, check_sent, segment_ok, verdict

CANFD = CarParams.SafetyModel.schema.enumerants["hyundaiCanfd"]
MODE = (CANFD, 1024 | 8 | SPAS_PIGGYBACK)
MS = 1_000_000


def stock(counter: int) -> bytes:
  dat = bytearray(32)
  dat[2], dat[3] = counter, 0x01
  dat[0:2] = br.spas2_checksum(bytes(dat)).to_bytes(2, "little")
  return bytes(dat)


def behind(t: int, dat: bytes, blink: int = LEFT) -> dict:
  out = bytearray(dat)
  out[2] = (dat[2] + 1) % 256
  out[16] = (dat[16] & 0x1F) | (blink << 5)
  out[0:2] = br.spas2_checksum(bytes(out)).to_bytes(2, "little")
  return {"t": t, "stock": dat.hex(), "out": bytes(out).hex(), "addr": SPAS2, "bus": 0, "mode": MODE, "request": blink}


def seg(stats: dict, problems=()) -> dict:
  same = {"identical": True}
  return {"ab_base_vs_off": same, "ab_base_vs_on_idle": same, "ab_base_vs_on_request": same, "sent_off": 0,
          "sent_on_idle": 0, "held_logged": 0, "on_request": {"problems": list(problems), "stats": stats}}


class TestLength(unittest.TestCase):
  """review r1 (5): a 0x16A shorter than 32 bytes is counted, never indexed"""

  def test_short_stock_frames_are_counted(self):
    events = [Event(0, "mode", mode=MODE)]
    for i, dat in enumerate((stock(1), b"", bytes(8), stock(5), stock(6))):
      events.append(Event((i + 1) * 20 * MS, "can", [(SPAS2, 0, dat)]))
    out = check_sent(events, [])
    st = out["stats"]
    self.assertEqual(2, st["stock_bad_length"])
    self.assertEqual(3, st["stock_requested_idle"])
    self.assertNotIn("stock_counter_jumps", st)  # the stream restarts after a bad frame: 1 -> 5 across it is no jump
    self.assertEqual([], out["problems"])

  def test_frame_sent_behind_a_short_one_fails(self):
    short = bytes(8)
    sent = [{"t": 20 * MS, "stock": short.hex(), "out": short.hex(), "addr": SPAS2, "bus": 0, "mode": MODE, "request": LEFT}]
    out = check_sent([Event(0, "mode", mode=MODE), Event(20 * MS, "can", [(SPAS2, 0, short)])], sent)
    self.assertEqual([("length", sent[0])], out["problems"])
    self.assertEqual(1, out["stats"]["followed_bad_length"])
    self.assertFalse(segment_ok(seg(out["stats"], out["problems"])))
    self.assertFalse(segment_ok(seg({"followed_bad_length": 1, "stock_requested_idle": 5, "followed_requested_idle": 5})))

  def test_followed_frames_still_check(self):
    dat = stock(7)
    events = [Event(0, "mode", mode=MODE), Event(20 * MS, "can", [(SPAS2, 0, dat)])]
    out = check_sent(events, [behind(20 * MS, dat)])
    self.assertEqual([], out["problems"])
    self.assertEqual((1, 1), (out["stats"]["stock_requested_idle"], out["stats"]["followed_requested_idle"]))


class TestNoOutput(unittest.TestCase):
  """review r1 (6): requests that met eligible stock frames but produced no frame fail the run"""

  def test_eligible_without_output_fails_the_segment(self):
    events = [Event(0, "mode", mode=MODE)] + [Event(i * 20 * MS, "can", [(SPAS2, 0, stock(i))]) for i in range(1, 30)]
    st = check_sent(events, [])["stats"]
    self.assertEqual(29, st["stock_requested_idle"])
    self.assertFalse(segment_ok(seg(st)))
    self.assertTrue(segment_ok(seg({**st, "followed_requested_idle": 1})))

  def test_segment_without_eligible_frames_is_not_a_failure_alone(self):
    self.assertTrue(segment_ok(seg({"stock_before_canfd_mode": 100})))

  def test_run_without_any_eligible_frame_fails(self):
    nothing = {**seg({"stock_before_canfd_mode": 100}), "ok": True}
    some = {**seg({"stock_requested_idle": 10, "followed_requested_idle": 9}), "ok": True}
    self.assertFalse(verdict({"a": nothing}))
    self.assertFalse(verdict({}))
    self.assertTrue(verdict({"a": nothing, "b": some}))
    self.assertFalse(verdict({"a": {**some, "ok": False}, "b": some}))


if __name__ == "__main__":
  unittest.main()
