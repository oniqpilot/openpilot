"""bench_replay's checks on synthetic events: frame lengths it cannot index, and a run whose requests produced nothing"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opendbc.car.structs import CarParams
from openpilot.oniq.blinker import bench_replay as br
from openpilot.oniq.blinker.bench_replay import LEFT, SPAS2, SPAS_PIGGYBACK, Event, check_sent, segment_ok, verdict

CANFD = CarParams.SafetyModel.schema.enumerants["hyundaiCanfd"]
MODE = (CANFD, 1024 | 8 | SPAS_PIGGYBACK)
MS = 1_000_000


def stock(counter: int, lamp: int = 0) -> bytes:
  dat = bytearray(32)
  dat[2], dat[3], dat[16] = counter, 0x01, lamp << 5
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


  def test_short_output_behind_a_valid_stock_frame(self):
    # bundle-3 review r1 (3): the length problem is reported; the counter pass does not index the short output
    dat = stock(7)
    for out in (b"", bytes(2)):
      with self.subTest(n=len(out)):
        sent = {**behind(20 * MS, dat), "out": out.hex()}
        events = [Event(0, "mode", mode=MODE), Event(20 * MS, "can", [(SPAS2, 0, dat)]), Event(40 * MS, "can", [(SPAS2, 0, stock(8))])]
        res = check_sent(events, [sent, behind(40 * MS, stock(8))])
        self.assertEqual([("length", sent)], res["problems"])
        self.assertEqual(0, res["stats"]["output_counter_gaps"])  # the output stream restarts after it
        self.assertFalse(segment_ok(seg(res["stats"], res["problems"])))


class TestStockChecksum(unittest.TestCase):
  """bundle-3 review r1 (2): a stock SPAS2 with a bad CRC is not eligible, and a frame sent behind it fails the segment"""

  def corrupt(self, counter: int) -> bytes:
    dat = bytearray(stock(counter))
    dat[0] ^= 0x01
    return bytes(dat)

  def test_corrupt_stock_frame_is_not_eligible(self):
    events = [Event(0, "mode", mode=MODE)]
    for i, dat in enumerate((stock(1), self.corrupt(2), stock(5))):
      events.append(Event((i + 1) * 20 * MS, "can", [(SPAS2, 0, dat)]))
    out = check_sent(events, [])
    st = out["stats"]
    self.assertEqual(1, st["stock_bad_checksum"])
    self.assertEqual(2, st["stock_requested_idle"])
    self.assertNotIn("stock_counter_jumps", st)  # the stream restarts after a corrupt frame: 1 -> 5 across it is no jump
    self.assertEqual([], out["problems"])

  def test_frame_sent_behind_a_corrupt_one_fails(self):
    dat = self.corrupt(7)
    sent = behind(20 * MS, dat)  # the output's own CRC is valid
    out = check_sent([Event(0, "mode", mode=MODE), Event(20 * MS, "can", [(SPAS2, 0, dat)])], [sent])
    self.assertEqual([("stock_checksum", sent)], out["problems"])
    self.assertEqual(1, out["stats"]["followed_bad_checksum"])
    self.assertNotIn("followed_requested_idle", out["stats"])
    self.assertFalse(segment_ok(seg(out["stats"], out["problems"])))
    # the count alone fails it, without the problem
    self.assertFalse(segment_ok(seg({"followed_bad_checksum": 1, "stock_requested_idle": 5, "followed_requested_idle": 5})))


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


class TestStockLamp(unittest.TestCase):
  """review r2 (2): a stock frame with BLINKER_CONTROL already set is never followed, so it is not eligible"""

  def test_stock_lamp_request_is_not_eligible(self):
    events = [Event(0, "mode", mode=MODE)] + [Event(i * 20 * MS, "can", [(SPAS2, 0, stock(i, lamp=LEFT))]) for i in range(1, 30)]
    st = check_sent(events, [])["stats"]
    self.assertEqual(29, st["stock_lamp_request"])
    self.assertNotIn("stock_requested_idle", st)
    self.assertTrue(segment_ok(seg(st)))  # nothing eligible here: no output is not a failure of this segment

  def test_frame_sent_behind_a_stock_lamp_request_fails(self):
    dat = stock(9, lamp=LEFT)
    out = check_sent([Event(0, "mode", mode=MODE), Event(20 * MS, "can", [(SPAS2, 0, dat)])], [behind(20 * MS, dat)])
    self.assertEqual(1, out["stats"]["followed_stock_lamp_request"])
    self.assertFalse(segment_ok(seg(out["stats"], out["problems"])))
    # the count alone fails it, without the payload check's gate problem
    self.assertFalse(segment_ok(seg({"followed_stock_lamp_request": 1, "stock_requested_idle": 5, "followed_requested_idle": 5})))


class TestSameName(unittest.TestCase):
  """review r2 (1): two segments with the same directory name (routeA/0, routeB/0) are both judged"""

  def run_main(self, segments: dict) -> tuple[int, list]:
    events = {seg: [Event(0, "mode", mode=MODE)] + [Event(i * 20 * MS, "can", [(SPAS2, 0, stock(i))]) for i in range(1, 30)]
              for seg in segments}
    by_events = {id(ev): seg for seg, ev in events.items()}

    def replay(lib, ev, flag, requests):
      sent = [behind(e.t, e.frames[0][2]) for e in ev if e.kind == "can"] if requests and segments[by_events[id(ev)]] else []
      return {"decisions": [], "sent": sent, "held": {}, "refused": {}}
    with mock.patch.object(br, "build_lib", lambda root: str(root)), mock.patch.object(br, "Lib", lambda path, piggyback: None), \
         mock.patch.object(br, "extract", lambda seg: events[seg]), mock.patch.object(br, "replay", replay), \
         mock.patch("builtins.print"):
      with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "r.json"
        rc = br.main(["--base-opendbc", "base", "--json", str(out), *map(str, segments)])
        return rc, list(br.json.loads(out.read_text()))

  def test_failing_segment_is_not_overwritten(self):
    a, b = Path("routeA/0"), Path("routeB/0")
    self.assertEqual((1, ["routeA/0", "routeB/0"]), self.run_main({a: False, b: True}))  # A produced nothing
    self.assertEqual((1, ["routeA/0", "routeB/0"]), self.run_main({a: True, b: False}))
    self.assertEqual((0, ["routeA/0", "routeB/0"]), self.run_main({a: True, b: True}))

  def test_same_path_twice(self):
    report = {}
    for _ in range(3):
      report[br.report_key(report, Path("r/0"))] = {}
    self.assertEqual(["r/0", "r/0#2", "r/0#3"], list(report))


if __name__ == "__main__":
  unittest.main()
