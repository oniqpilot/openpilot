"""placed without a car. The positions are round made-up numbers; never put a real one here, this repository is public."""
import json
import math
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from openpilot.cereal import messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.basedir import BASEDIR
from openpilot.oniq.can_table import CanBatch
from openpilot.oniq.can_table import Frame as CanFrame
from openpilot.oniq.place import placed
from openpilot.oniq.place.crossing import LEFT, RIGHT, Crossing, CrossingWatch, Frame
from openpilot.oniq.place.memory import Memory
from openpilot.oniq.place.position import LAG_S, Point, VehiclePosition, decode, moved, offset

S = 1_000_000_000
HOME = Point(40.0, 100.0)


def raw(p):
  return round(p.latitude * 1e6).to_bytes(4, "little") + round(p.longitude * 1e6).to_bytes(4, "little")


def driven(speed=10.0, seconds=6, heading=math.pi / 2, start=HOME):
  """A position after `seconds` at 20 Hz with one frame per second."""
  pos = VehiclePosition()
  for k in range(seconds * 20 + 1):
    t = S + k * S // 20
    pos.drive(t, speed)
    if k % 20 == 0:
      pos.feed(raw(moved(start, heading, speed * k / 20)), t, speed)
  return pos, t


class TestPosition(unittest.TestCase):
  def test_decode_refuses_what_was_never_seen(self):
    self.assertAlmostEqual(decode(raw(HOME)).latitude, 40.0)
    for bad in (b"", raw(HOME)[:-1], raw(HOME) + b"\0", bytes(8), b"\xff" * 8, raw(Point(86, 100))):
      self.assertIsNone(decode(bad))

  def test_valid_after_three_samples_with_the_direction_of_travel(self):
    pos = VehiclePosition()
    self.assertFalse(pos.fix(0).available)
    for k, valid in enumerate((False, False, True)):
      for i in range(20):
        pos.drive(k * S + i * S // 20, 10.0)
      pos.feed(raw(moved(HOME, math.pi / 2, 10 * k)), k * S + S - 1, 10.0)
      self.assertEqual(pos.fix(k * S + S - 1).valid, valid)
    self.assertAlmostEqual(pos.fix(3 * S - 1).heading, math.pi / 2, places=2)

  def test_ahead_makes_up_for_the_lag_and_the_way_since(self):
    pos, t = driven()
    for k in range(1, 11):
      pos.drive(t + k * S // 20, 10.0)
    here, _heading = pos.ahead(t + S // 2, 10.0)
    north, east = offset(HOME, here)
    self.assertAlmostEqual(east, 60 + 5 + 10 * LAG_S, delta=0.3)
    self.assertAlmostEqual(north, 0, delta=0.3)

  def test_lost_when_old_jumped_frozen_or_after_a_hole(self):
    pos, t = driven()
    self.assertTrue(pos.fix(t).valid)
    self.assertFalse(pos.fix(t + 3 * S).valid)
    pos.feed(raw(moved(HOME, 0.0, 5000)), t + S, 10.0)
    self.assertFalse(pos.fix(t + S).valid)
    pos, t = driven()
    pos.drive(t + 3 * S, 10.0)
    self.assertFalse(pos.fix(t + 3 * S).valid)
    pos, t = driven()
    point = pos.fix(t).point
    for k in range(1, 61):
      pos.drive(t + k * S // 20, 10.0)
      if k % 20 == 0:
        pos.feed(raw(point), t + k * S // 20, 10.0)
    self.assertFalse(pos.fix(t + 3 * S).valid)

  def test_standing_still_is_not_frozen_and_reverse_has_no_heading(self):
    pos, t = driven(speed=0.0)
    self.assertTrue(pos.fix(t).valid)
    self.assertIsNone(pos.ahead(t, 0.0))
    pos, t = driven()
    pos.drive(t + S // 20, -2.0)
    self.assertIsNone(pos.ahead(t + S // 20, -2.0))


def frames(gap_s=4.0, exit_offset=0.0, lead=None, v=10.0, after_s=3.0, **change):
  """3.5 s of good lines, a gap, good lines again with the car `exit_offset` right of the centre."""
  out = []
  n0, n1 = 70, int(gap_s * 20)
  for k in range(n0 + n1 + int(after_s * 20)):
    gap, after = n0 <= k < n0 + n1, k >= n0 + n1
    prob, off = (0.1 if gap else 0.9), exit_offset if after else 0.0
    out.append(Frame(100 + k * 0.05, v, 0.0, True, 0, False, -1.5 - off, 1.5 - off, prob, prob, (20.0, lead) if lead is not None else None))
  for i, kw in change.get("at", {}).items():
    out[n0 + i] = out[n0 + i]._replace(**kw)
  return out


def run(fs):
  crossings = CrossingWatch()
  return [x for x in map(crossings.step, fs) if x is not None]


class TestCrossing(unittest.TestCase):
  def one(self, *a, **kw) -> Crossing:
    out = run(frames(*a, **kw))
    self.assertEqual(len(out), 2, out)
    self.assertEqual(out[0], "start")
    return out[1]

  def test_fine(self):
    c = self.one()
    self.assertEqual((c.outcome, c.side, c.blinker), ("fine", 0, 0))
    self.assertAlmostEqual(c.length, 40, delta=1)
    self.assertAlmostEqual(c.offset, 0, places=5)
    self.assertIsNone(c.lead_offset)

  def test_on_the_line_names_the_other_side(self):
    c = self.one(exit_offset=0.8)
    self.assertEqual((c.outcome, c.side), ("onLine", LEFT))
    self.assertAlmostEqual(c.offset, 0.8)
    self.assertEqual(self.one(exit_offset=-0.8).side, RIGHT)

  def test_a_little_off_in_a_narrow_lane_is_fine(self):
    narrow = [f._replace(left=f.left + 0.3, right=f.right - 0.3) for f in frames(exit_offset=0.4)]
    self.assertEqual([(c.outcome, c.side) for c in run(narrow)[1:]], [("fine", 0)])

  def test_the_lead_is_measured_against_the_exit_lane(self):
    self.assertAlmostEqual(self.one(exit_offset=0.6, lead=0.3).lead_offset, 0.9, places=2)

  def test_driver_correction_and_a_plain_blinker(self):
    left = {"at": {60: {"blinker": LEFT}}}
    self.assertEqual((self.one(exit_offset=0.9, **left).outcome, self.one(exit_offset=0.9, **left).side), ("corrected", LEFT))
    self.assertEqual((self.one(exit_offset=0.1, **left).outcome, self.one(exit_offset=0.1, **left).side), ("blinker", 0))
    self.assertEqual(self.one(exit_offset=-0.9, **left).outcome, "blinker")

  def test_steering_lost_inside(self):
    c = self.one(at={30: {"active": False}})
    self.assertEqual((c.outcome, c.side), ("lost", 0))
    self.assertTrue(math.isnan(c.offset))

  def test_not_a_crossing(self):
    self.assertEqual(run(frames(gap_s=0.3)), ["start"])                       # a flicker
    self.assertEqual(run([f._replace(yaw_rate=0.3) for f in frames()]), ["start"])   # a turn
    self.assertEqual(run([f._replace(active=False) for f in frames()]), [])
    self.assertEqual(run([f._replace(blinker=RIGHT) for f in frames()]), [])
    self.assertEqual(run(frames(at={-20: {"blinker": RIGHT}})), [])            # signalled one second before
    self.assertEqual(run(frames(gap_s=20.0)), ["start"])                      # a road without lines

  def test_bad_input_drops_it_and_never_raises(self):
    for name in ("v", "yaw_rate", "left", "left_prob"):
      self.assertEqual(run(frames(at={10: {name: math.nan}})), ["start"])
    fs = frames()
    self.assertEqual(run(fs[:100] + fs[110:]), ["start"])
    self.assertEqual(run(fs[:100] + [fs[20]] + fs[100:]), ["start"])

  def test_a_short_return_of_the_lines_does_not_end_it(self):
    back = {i: {"left_prob": 0.9, "right_prob": 0.9} for i in range(30, 36)}
    self.assertAlmostEqual(self.one(at=back).length, 40, delta=1)


class TestMemory(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.dir.cleanup)
    self.path = Path(self.dir.name) / "place" / "crossings.json"

  def test_round_trip_and_matching(self):
    m = Memory(self.path)
    m.load()
    self.assertFalse(m.note(HOME, 0.0, "fine", 0))
    self.assertTrue(m.note(HOME, 0.0, "onLine", LEFT))
    m.save()
    back = Memory(self.path)
    back.load()
    self.assertEqual(back.places, m.places)
    self.assertEqual(back.find(moved(HOME, 0.0, 30), 0.3).side, LEFT)
    self.assertIsNone(back.find(moved(HOME, 0.0, 50), 0.0))
    self.assertIsNone(back.find(HOME, math.pi))    # the other way

  def test_counts(self):
    m = Memory(self.path)
    for outcome, side in (("onLine", LEFT), ("corrected", LEFT), ("fine", 0), ("blinker", 0), ("lost", 0)):
      m.note(HOME, 0.0, outcome, side)
    self.assertEqual([(p.side, p.bad, p.good) for p in m.places], [(LEFT, 2, 1)])
    m.note(HOME, 0.0, "onLine", RIGHT)
    self.assertEqual([(p.side, p.bad, p.good) for p in m.places], [(RIGHT, 1, 0)])

  def test_a_damaged_file_raises_and_is_kept(self):
    self.path.parent.mkdir()
    for text in ("", "[]", '{"version": 2}', json.dumps({"version": 1, "places": [{"latitude": 1}]})):
      self.path.write_text(text)
      with self.assertRaises((ValueError, TypeError, KeyError)):
        Memory(self.path).load()
      self.assertEqual(self.path.read_text(), text)


class TestPlaced(unittest.TestCase):
  def test_second_pass_says_what_it_would_have_asked(self):
    with tempfile.TemporaryDirectory() as d:
      memory = Memory(Path(d) / "crossings.json")
      for go, (outcome, would) in enumerate((("onLine", 0), ("fine", LEFT))):
        log = placed.PlaceLog(memory)
        done = None
        for k, f in enumerate(frames(exit_offset=0.8 if go == 0 else 0.0)):
          t = int(f.t * 1e9)
          log.drive(t, f.v)
          if k % 20 == 0:
            dat = raw(moved(HOME, 0.0, k * 0.5))
            batch = CanBatch(t, True, [CanFrame(0x374, bytes(8), 130), CanFrame(0x374, dat, 0)])
            self.assertTrue(log.can([batch]))
          done = log.frame(f) or done
        event = placed.build(log, t, done)
        msg = messaging.log_from_bytes(event.to_bytes()).oniqPlace
        self.assertTrue(msg.valid and msg.headingKnown and msg.crossing.placed)
        self.assertEqual((msg.crossing.outcome, msg.crossing.wouldAsk), (outcome, would))
        self.assertAlmostEqual(msg.odometer, (len(frames()) - 1) * 0.5, delta=1)
      self.assertEqual([(p.bad, p.good) for p in memory.places], [(1, 1)])
      self.assertTrue(memory.path.is_file())

  def test_works_without_memory_and_without_position(self):
    log = placed.PlaceLog(None)
    done = [d for d in map(log.frame, frames(exit_offset=0.8)) if d]
    msg = placed.build(log, 5 * S, done[0]).oniqPlace
    self.assertFalse(msg.available or msg.valid or msg.crossing.placed)
    self.assertEqual((msg.crossing.outcome, msg.crossing.wouldAsk), ("onLine", 0))

  def test_stale_messages_are_not_used(self):
    class SM(dict):
      seen = valid = dict.fromkeys(placed.SERVICES, True)
      logMonoTime = dict.fromkeys(placed.SERVICES, S)
    model = messaging.new_message("drivingModelData").drivingModelData
    model.meta.laneChangeState, model.meta.laneChangeDirection = "preLaneChange", "right"
    radar = messaging.new_message("radarState").radarState
    radar.leadOne.present, radar.leadOne.dRel, radar.leadOne.yRel = True, 10.0, 1.0
    state = messaging.new_message("selfdriveState").selfdriveState
    state.active = True
    sm = SM(drivingModelData=model, radarState=radar, selfdriveState=state, deviceMotion=messaging.new_message("deviceMotion").deviceMotion)
    f = placed.to_frame(sm, S)
    self.assertEqual((f.active, f.blinker, f.lead[1]), (True, RIGHT, -1.0))
    f = placed.to_frame(sm, 2 * S)
    self.assertEqual((f.active, f.lead), (False, None))
    self.assertFalse(f.finite)

  def test_runs_on_the_ioniq_9_only_and_can_be_switched_off(self):
    from openpilot.system.manager.process_config import managed_processes, oniq_place
    params = SimpleNamespace(get_bool=lambda key: key == "OniqPlaceLog")
    off = SimpleNamespace(get_bool=lambda key: False)
    car = SimpleNamespace(carFingerprint="HYUNDAI_IONIQ_9")
    self.assertTrue(oniq_place(True, params, car))
    for args in ((False, params, car), (True, off, car), (True, params, SimpleNamespace(carFingerprint="HYUNDAI_IONIQ_5"))):
      self.assertFalse(oniq_place(*args))
    self.assertFalse(managed_processes["placed"].get_process_state_msg().shouldBeRunning)


class TestPrivate(unittest.TestCase):
  """The position stays in the car's own full log."""
  def test_never_in_the_qlog(self):
    self.assertTrue(SERVICE_LIST["oniqPlace"].should_log)
    self.assertIsNone(SERVICE_LIST["oniqPlace"].decimation)

  def test_nothing_else_reads_it(self):
    allowed = {"openpilot/cereal/services.py", "openpilot/cereal/log.capnp"}
    root = Path(BASEDIR)
    for path in (root / "openpilot").rglob("*"):
      name = str(path.relative_to(root))
      if path.suffix not in (".py", ".cc", ".h", ".capnp") or name.startswith(("openpilot/oniq/place/", "openpilot/cereal/gen")) or name in allowed:
        continue
      if path.name == "services.h":
        continue
      self.assertNotIn("oniqPlace", path.read_text(errors="ignore"), name)

  def test_does_not_log_a_position_as_text_or_send_anything_to_the_car(self):
    for path in Path(placed.__file__).parent.glob("*.py"):
      text = path.read_text()
      self.assertNotIn("sendcan", text)
      for call in re.findall(r"cloudlog\.\w+\((.*)\)", text):
        self.assertNotRegex(call, r"latitude|longitude|point|start|\{")


if __name__ == "__main__":
  unittest.main()
