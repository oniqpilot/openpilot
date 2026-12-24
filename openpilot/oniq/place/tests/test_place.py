"""The place log without a car. The positions are round made-up numbers; never put a real one here, this repository is public."""
import json
import math
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.basedir import BASEDIR
from openpilot.oniq.can_table import CanBatch
from openpilot.oniq.can_table import Frame as CanFrame
from openpilot.oniq.place import recorder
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


def sm_at(t, late=0, f=None, **change):
  """A SubMaster at model stamp t (ns), its other messages stamped `late` ns after it."""
  f = f if f is not None else Frame(t / S, 7.0, 0.0, True, 0, False, -1.5, 1.5, 0.9, 0.9)
  model = messaging.new_message("modelV2").modelV2
  model.init("laneLines", 4)
  for line, y in zip(model.laneLines, (-5.0, f.left, f.right, 5.0), strict=True):
    line.y = [y] * 33
  model.laneLineProbs = [0.1, f.left_prob, f.right_prob, 0.1]
  cs, cc = messaging.new_message("carState").carState, messaging.new_message("carControl").carControl
  cs.vEgo, cc.latActive, cc.enabled, cc.angularVelocity = f.v, True, True, [0.0, 0.0, f.yaw_rate]
  for key, value in change.items():
    setattr(cc if key == "latActive" else cs, key, value)
  radar = messaging.new_message("radarState").radarState
  radar.leadOne.present, radar.leadOne.dRel, radar.leadOne.yRel = True, 10.0, 1.0

  class SM(dict):
    pass
  sm = SM(modelV2=model, carState=cs, carControl=cc, radarState=radar)
  sm.recv_frame, sm.valid = dict.fromkeys(sm, 1), dict.fromkeys(sm, True)
  sm.logMonoTime = {name: t if name == "modelV2" else t + late for name in sm}
  return sm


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


class TestRecorder(unittest.TestCase):
  def test_second_pass_says_what_it_would_have_asked(self):
    with tempfile.TemporaryDirectory() as d:
      memory = Memory(Path(d) / "crossings.json")
      for go, (outcome, would) in enumerate((("onLine", 0), ("fine", LEFT))):
        log = recorder.PlaceLog(memory)
        done = None
        for k, f in enumerate(frames(exit_offset=0.8 if go == 0 else 0.0)):
          t = int(f.t * 1e9)
          log.drive(t, f.v)
          if k % 20 == 0:
            dat = raw(moved(HOME, 0.0, k * 0.5))
            batch = CanBatch(t, True, [CanFrame(0x374, bytes(8), 130), CanFrame(0x374, dat, 0)])
            self.assertTrue(log.can([batch]))
          done = log.frame(f) or done
        event = recorder.build(log, t, done)
        msg = messaging.log_from_bytes(event.to_bytes()).oniqPlace
        self.assertTrue(msg.valid and msg.headingKnown and msg.crossing.placed)
        self.assertEqual((msg.crossing.outcome, msg.crossing.wouldAsk), (outcome, would))
        self.assertAlmostEqual(msg.odometer, (len(frames()) - 1) * 0.5, delta=1)
      self.assertEqual([(p.bad, p.good) for p in memory.places], [(1, 1)])
      self.assertTrue(log.changed)

  def test_works_without_memory_and_without_position(self):
    log = recorder.PlaceLog(None)
    done = [d for d in map(log.frame, frames(exit_offset=0.8)) if d]
    msg = recorder.build(log, 5 * S, done[0]).oniqPlace
    self.assertFalse(msg.available or msg.valid or msg.crossing.placed)
    self.assertEqual((msg.crossing.outcome, msg.crossing.wouldAsk), ("onLine", 0))

  def test_stamped_just_after_the_model_counts_and_old_does_not(self):
    ms = 1_000_000
    for late in (0, 2 * ms, 8 * ms, -40 * ms):
      f = recorder.to_frame(sm_at(5 * S, late=late), 5 * S)
      self.assertEqual((f.active, f.finite, f.lead), (True, True, (10.0 + recorder.RADAR_TO_CAMERA, -1.0)), late)
    for old in (-S, S):
      f = recorder.to_frame(sm_at(5 * S, late=old), 5 * S)
      self.assertEqual((f.active, f.finite, f.lead), (False, False, None), old)

  def test_invalid_model_or_input_drops_the_frame(self):
    for name in ("modelV2", "carState", "carControl"):
      sm = sm_at(5 * S)
      sm.valid[name] = False
      self.assertFalse(recorder.to_frame(sm, 5 * S).finite, name)
    sm = sm_at(5 * S)
    sm.valid["radarState"] = False
    f = recorder.to_frame(sm, 5 * S)
    self.assertTrue(f.finite and f.lead is None)

  def test_reads_the_lamp_and_the_standing_car(self):
    for (left, right), want in {(True, False): LEFT, (False, True): RIGHT, (True, True): 0, (False, False): 0}.items():
      self.assertEqual(recorder.to_frame(sm_at(S, leftBlinker=left, rightBlinker=right), S).blinker, want)
    self.assertFalse(recorder.to_frame(sm_at(S, latActive=False), S).active)
    self.assertTrue(recorder.to_frame(sm_at(S, latActive=False, standstill=True), S).active)
    self.assertTrue(recorder.to_frame(sm_at(S, latActive=False, vEgo=0.3), S).active)
    self.assertEqual(recorder.forward_speed(sm_at(S, gearShifter="reverse"), S), -7.0)

  def test_a_signalled_crossing_at_25_kmh_keeps_the_drivers_side(self):
    """Review r1: the lane-change state is off below 32 km/h, the lamp is not. Every input stamped 4 ms after the model."""
    for lamp, outcome, side in ((True, "corrected", LEFT), (False, "onLine", LEFT)):
      with tempfile.TemporaryDirectory() as d:
        rec, pm = self.recorder(d)
        for k, f in enumerate(frames(exit_offset=0.9, v=7.0)):
          t = round(f.t * S)
          rec.tick(sm_at(t, late=4_000_000, f=f, leftBlinker=lamp and 80 <= k < 150), [])
        got = [m.oniqPlace.crossing for m in pm.sent if m.oniqPlace.crossing.outcome]
        self.assertEqual([(c.outcome, c.side) for c in got], [(outcome, side)])

  def recorder(self, d, fingerprint="HYUNDAI_IONIQ_9", on=True):
    pm = SimpleNamespace(sent=[])
    pm.send = lambda service, msg: pm.sent.append(messaging.log_from_bytes(msg.to_bytes()))
    cp = car.CarParams.new_message(carFingerprint=fingerprint).to_bytes()
    params = SimpleNamespace(get_bool=lambda key: key == "OniqPlaceLog" and on, get=lambda key: cp)
    return recorder.Recorder(pm, params, Memory(Path(d) / "crossings.json")), pm

  def drive(self, rec, exit_offset=0.8):
    """One crossing with the position frames, 4 ms after the model."""
    for k, f in enumerate(frames(exit_offset=exit_offset)):
      t = round(f.t * S)
      can = [CanBatch(t + 4_000_000, True, [CanFrame(0x374, raw(moved(HOME, 0.0, k * 0.5)), 0)])] if k % 20 == 0 else []
      rec.tick(sm_at(t, late=4_000_000, f=f), can)

  def test_records_and_remembers_on_disk(self):
    with tempfile.TemporaryDirectory() as d:
      rec, pm = self.recorder(d)
      self.drive(rec)
      rec.writer.join(5)
      again = Memory(Path(d) / "crossings.json")
      again.load()
      self.assertEqual([(p.side, p.bad) for p in again.places], [(LEFT, 1)])
      self.assertTrue(pm.sent[-1].oniqPlace.valid)
      self.assertEqual(sum(bool(m.oniqPlace.crossing.placed) for m in pm.sent), 1)

  def test_other_cars_and_the_switch(self):
    with tempfile.TemporaryDirectory() as d:
      for kw in ({"fingerprint": "HYUNDAI_IONIQ_5"}, {"on": False}):
        rec, pm = self.recorder(d, **kw)
        self.drive(rec)
        self.assertEqual((pm.sent, rec.off), ([], True))

  def test_a_fault_is_logged_once_and_ends_the_log(self):
    with tempfile.TemporaryDirectory() as d, mock.patch.object(recorder.cloudlog, "exception") as logged:
      rec, pm = self.recorder(d)
      with mock.patch.object(recorder.PlaceLog, "frame", side_effect=RuntimeError("bug")):
        self.drive(rec)
      sent = len(pm.sent)
      self.drive(rec)
      self.assertEqual((logged.call_count, rec.off, len(pm.sent)), (1, True, sent))

  def test_a_full_disk_still_publishes(self):
    with tempfile.TemporaryDirectory() as d, mock.patch.object(recorder.cloudlog, "exception") as logged, \
         mock.patch.object(Memory, "write", side_effect=OSError("full")):
      rec, pm = self.recorder(d)
      self.drive(rec)
      rec.writer.join(5)
      rec._save()
      self.assertEqual([m.oniqPlace.crossing.outcome for m in pm.sent if m.oniqPlace.crossing.outcome], ["onLine"])
      self.assertEqual((logged.call_count, rec.off), (1, False))

  def test_no_process_of_its_own(self):
    from openpilot.system.manager.process_config import managed_processes
    self.assertNotIn("placed", managed_processes)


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
    for path in Path(recorder.__file__).parent.glob("*.py"):
      text = path.read_text()
      self.assertNotIn("sendcan", text)
      for call in re.findall(r"cloudlog\.\w+\((.*)\)", text):
        self.assertNotRegex(call, r"latitude|longitude|point|start|\{")


if __name__ == "__main__":
  unittest.main()
