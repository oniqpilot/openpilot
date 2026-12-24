"""The place log without a car. The positions are round made-up numbers; never put a real one here, this repository is public."""
import math
import re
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
from openpilot.oniq.place.lane import PAINT_ADDRESS, PAINT_BUS, LaneLog, Paint, View, decode_paint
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
    self.assertEqual((c.outcome, c.nearest_side, c.blinker), ("fine", 0, 0))
    self.assertAlmostEqual(c.length, 40, delta=1)
    self.assertAlmostEqual(c.offset, 0, places=5)
    self.assertIsNone(c.lead_offset)

  def test_on_the_line_says_where_the_nearest_lane_is(self):
    c = self.one(exit_offset=0.8)
    self.assertEqual((c.outcome, c.nearest_side), ("onLine", LEFT))
    self.assertAlmostEqual(c.offset, 0.8)
    self.assertEqual(self.one(exit_offset=-0.8).nearest_side, RIGHT)

  def test_a_little_off_in_a_narrow_lane_is_fine(self):
    narrow = [f._replace(left=f.left + 0.3, right=f.right - 0.3) for f in frames(exit_offset=0.4)]
    self.assertEqual([(c.outcome, c.nearest_side) for c in run(narrow)[1:]], [("fine", 0)])

  def test_the_lead_is_measured_against_the_exit_lane(self):
    self.assertAlmostEqual(self.one(exit_offset=0.6, lead=0.3).lead_offset, 0.9, places=2)

  def test_the_blinker_is_told_apart_from_the_outcome(self):
    left = {"at": {60: {"blinker": LEFT}}}
    for off, want in ((0.9, ("onLine", LEFT, LEFT)), (-0.9, ("onLine", RIGHT, LEFT)), (0.1, ("fine", 0, LEFT))):
      c = self.one(exit_offset=off, **left)
      self.assertEqual((c.outcome, c.nearest_side, c.blinker), want)

  def test_steering_lost_inside(self):
    c = self.one(at={30: {"active": False}})
    self.assertEqual((c.outcome, c.nearest_side), ("lost", 0))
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


def paint(left, right, sure=3):
  dat = bytearray(32)
  dat[6], dat[7] = left | right << 4, sure | sure << 4
  return bytes(dat)


W, Y = 1, 2


class TestLane(unittest.TestCase):
  """10 m/s at 20 Hz: 0.5 m a frame, four frames to a cell."""
  def setUp(self):
    self.log, self.t = LaneLog(), 0.0

  def go(self, metres, left=W, right=W, sure=3, lines=(-1.5, 1.5), prob=0.9, view=None):
    for _ in range(round(metres / 0.5)):
      self.t += 0.05
      self.log.paint(self.t, paint(left, right, sure))
      self.log.drive(self.t, 0.05, 10.0, 0.0, *lines, prob, view)

  def change(self, side, speed, sideways=0.8, wide=3.5):
    """One lane change on white lines, then two seconds in the new lane."""
    n = round(wide / sideways * 20)
    for k in range(n + 40):
      y = min(k / n, 1.0) * wide
      y = side * (y if y < wide / 2 else y - wide)
      self.t += 0.05
      self.log.paint(self.t, paint(W, W))
      self.log.drive(self.t, 0.05, speed, 0.0, -wide / 2 - y, wide / 2 - y, 0.9, None)

  def shift(self, side):
    """Into the next lane: the lines slide by and the one crossed becomes the other side's."""
    for k in range(20):
      y = side * k * 0.15
      self.go(0.5, lines=(-1.5 - y, 1.5 - y) if k < 10 else (-1.5 - y + side * 3, 1.5 - y + side * 3))

  def lane(self):
    return self.log.entry.lane, self.log.entry.at_least

  def test_decode(self):
    self.assertEqual(decode_paint(paint(Y, W)), Paint(Y, W))
    self.assertEqual(decode_paint(paint(Y, W, sure=1)), Paint(0, 0))
    self.assertIsNone(decode_paint(bytes(31)))

  def test_beside_the_centre_line(self):
    self.go(8, left=Y)
    self.assertEqual(self.lane(), (None, False))
    self.go(26, left=Y)
    self.assertEqual(self.lane(), (1, False))
    self.go(50)                            # a turn lane opens on the left
    self.assertEqual(self.lane(), (1, False))

  def test_counts_our_lane_changes(self):
    self.go(34, left=Y)
    self.shift(RIGHT)
    self.go(20)
    self.assertEqual(self.lane(), (2, False))
    self.shift(RIGHT)
    self.go(20)
    self.assertEqual(self.lane(), (3, False))
    self.shift(LEFT)
    self.assertEqual(self.lane(), (2, False))

  def test_one_lane_change_counts_once_at_any_speed(self):
    for speed in (3.0, 10.0, 20.0, 28.0, 40.0):
      for sideways in (0.5, 0.8, 1.2):
        with self.subTest(speed=speed, sideways=sideways):
          self.setUp()
          self.go(34, left=Y)
          got = []
          for side in (RIGHT, RIGHT, LEFT):
            self.change(side, speed, sideways)
            got.append(self.lane())
          self.assertEqual(got, [(2, False), (3, False), (2, False)])

  def test_a_short_yellow_line_is_no_centre_line(self):
    """2026-12-24 23:39:19: 18 m of a painted island's edge on our left, two lanes from the centre line."""
    self.go(20)
    self.go(18, left=Y)
    self.assertEqual(self.lane(), (1, False))   # nothing speaks against it yet
    self.go(4)
    self.assertEqual(self.lane(), (None, False))
    self.go(18, left=Y)
    self.go(4, left=0)                     # unsure says nothing
    self.assertEqual(self.lane(), (1, False))
    self.go(4, left=3)
    self.assertEqual(self.lane(), (None, False))

  def test_an_unsure_piece_does_not_start_the_proof_again(self):
    for then, lane in ((lambda: self.go(20), 1), (lambda: (self.shift(RIGHT), self.go(20)), 2)):
      with self.subTest(lane=lane):
        self.setUp()
        self.go(20, left=Y)
        self.go(2, left=0)
        self.go(20, left=Y)
        then()
        self.assertEqual(self.lane(), (lane, False))

  def test_two_islands_do_not_add_up(self):
    for _ in range(3):
      self.go(18, left=Y)
      self.go(6)
    self.assertEqual(self.lane(), (None, False))

  def test_a_lane_change_away_from_a_short_yellow_line_is_not_counted(self):
    self.go(18, left=Y)
    self.shift(RIGHT)
    self.go(20)
    self.assertEqual(self.lane(), (None, False))

  def test_an_island_beside_a_proven_centre_line_changes_nothing(self):
    self.go(34, left=Y)
    self.go(20)
    self.go(18, left=Y)
    self.go(20)
    self.assertEqual(self.lane(), (1, False))

  def test_an_alley_yellow_on_both_sides_is_no_answer(self):
    self.go(14, right=Y)
    self.assertEqual(self.lane(), (2, True))
    self.go(12, left=Y, right=Y)
    self.go(30, right=Y)
    self.assertEqual(self.lane(), (None, False))
    self.go(12, prob=0.1)                  # another road
    self.go(14, right=Y)
    self.assertEqual(self.lane(), (2, True))

  def test_a_yellow_crosswalk_is_no_centre_line(self):
    self.go(14, left=Y, right=Y)
    self.go(20)
    self.assertEqual(self.lane(), (None, False))

  def test_beside_the_kerb_is_two_or_more(self):
    self.go(14, right=Y)
    self.assertEqual(self.lane(), (2, True))
    self.shift(LEFT)
    self.assertEqual(self.lane(), (None, False))

  def test_a_guess_or_an_unsure_colour_is_no_answer(self):
    self.go(50)
    self.go(50, left=Y, sure=1)
    self.assertEqual(self.lane(), (None, False))

  def test_lines_gone_for_a_while_void_the_count_but_not_the_start(self):
    self.go(34, left=Y)
    self.log.begin(self.t)
    self.go(6, prob=0.1)
    self.assertEqual(self.lane(), (1, False))
    self.go(6, prob=0.1)
    self.assertEqual(self.lane(), (None, False))
    self.assertEqual(self.log.finish(None)[:2], (1, False))

  def test_exit_from_the_left_edge(self):
    """A path 0.1 m further right each metre, an edge 5 m to the left. The exit is 30 m on, seen at 10 m/s."""
    xs = [0.0, 25.0, 50.0]
    view = View(xs, [0.1 * x for x in xs], xs, [-5.0] * 3, 0.3)
    self.go(10, view=view)
    self.go(30, view=view)
    end = self.t
    self.go(10, view=view)                  # the judging
    got = self.log.finish(end).exit
    for (d, std), want in zip(got, (5.5, 6.0, 7.0, 8.0), strict=True):
      self.assertAlmostEqual(d, want, places=2)
      self.assertEqual(std, 0.3)

  def test_exit_from_the_left_edge_in_a_bend(self):
    """A path along the bend we drive and an edge 4 m to its left are 4 m apart at the exit, seen from anywhere before."""
    for curvature in (0.008, -0.008):       # right, left
      with self.subTest(curvature=curvature):
        self.setUp()
        angles = [curvature * 0.5 * k for k in range(121)]
        arc = [(math.sin(a) / curvature, (1 - math.cos(a)) / curvature, a) for a in angles]
        view = View([x for x, _, _ in arc], [y for _, y, _ in arc],
                    [x + 4 * math.sin(a) for x, _, a in arc], [y - 4 * math.cos(a) for _, y, a in arc], 0.3)
        for _ in range(100):
          self.t += 0.05
          self.log.drive(self.t, 0.05, 10.0, 10.0 * curvature, -1.5, 1.5, 0.9, view)
        for d, _ in self.log.finish(self.t - 1.0).exit:
          self.assertAlmostEqual(d, 4.0, delta=0.05)

  def test_exit_not_reached_or_not_seen_is_nan(self):
    short = View([0.0, 15.0], [0.0, 0.0], [0.0, 15.0], [-5.0, -5.0], 0.3)
    self.go(20, view=short)
    got = [d for d, _ in self.log.finish(self.t).exit]
    self.assertAlmostEqual(got[1], 5.0)
    self.assertTrue(math.isnan(got[2]) and math.isnan(got[3]))

  def test_yellow_after_the_exit(self):
    self.go(10, left=Y)
    self.log.begin(self.t)
    self.go(3, left=Y, prob=0.1)            # still the entry's
    self.go(20, prob=0.1)
    end = self.t
    self.go(3)
    self.assertTrue(math.isnan(self.log.finish(end).left_yellow))
    self.go(1, left=Y)
    got = self.log.finish(end)
    self.assertAlmostEqual(got.left_yellow, 0.35)
    self.assertEqual((got.left_sure, got.left_yellow_n), (9, 2))   # the frame at the exit, 6 white, 2 yellow

  def test_standing_for_long_keeps_little(self):
    self.go(14, left=Y)
    for _ in range(100_000):
      self.t += 0.05
      self.log.paint(self.t, paint(Y, W))
    self.assertLess(len(self.log.lefts), 200)
    self.assertLessEqual(len(self.log.entry.left), 4)
    self.assertEqual(self.lane(), (1, False))


class TestRecorder(unittest.TestCase):
  def test_a_hole_or_a_bad_frame_voids_the_lane_and_the_way(self):
    good = Frame(0.0, 10.0, 0.0, True, 0, False, -1.5, 1.5, 0.9, 0.9)
    for name, step, bad in (("none", 0.05, False), ("hole", 0.4, False), ("bad frame", 0.05, True)):
      with self.subTest(name):
        log = recorder.PlaceLog()
        for k in range(60):
          t = 1.0 + k * 0.05
          log.can([CanBatch(round(t * S), True, [CanFrame(PAINT_ADDRESS, paint(Y, W), PAINT_BUS)])])
          log.frame(good._replace(t=t))
        self.assertEqual(log.lanes.entry.lane, 1)
        log.frame(good._replace(t=t + step, v=math.nan if bad else 10.0))
        self.assertEqual(log.lanes.entry.lane, 1 if name == "none" else None)
        self.assertEqual(len(log.lanes.exit.seen), {"none": 61, "hole": 1, "bad frame": 0}[name])

  def test_steering_lost_inside_logs_no_exit(self):
    log, xs = recorder.PlaceLog(), [0.0, 50.0]
    view, done = View(xs, [0.0, 0.0], xs, [-3.5, -3.5], 0.3), None
    for f in frames(at={60: {"active": False}}):
      log.can([CanBatch(round(f.t * S), True, [CanFrame(PAINT_ADDRESS, paint(Y, W), PAINT_BUS)])])
      done = done or log.frame(f._replace(view=view))
    c = recorder.build(log, 5 * S, done).oniqPlace.crossing
    self.assertEqual((c.outcome, c.entryLane), ("lost", 1))
    self.assertTrue(all(map(math.isnan, [*c.exitFromLeftEdge, *c.exitEdgeStd, c.leftYellow])))
    self.assertEqual((len(c.exitFromLeftEdge), c.leftSureCount, c.leftYellowCount), (4, 0, 0))

  def test_the_lanes_reach_the_log(self):
    """In beside the kerb, out beside the centre line."""
    rec, pm = self.recorder()
    fs = frames(exit_offset=0.8)
    for k, f in enumerate(fs):
      t = round(f.t * S)
      sm = sm_at(t, late=4_000_000, f=f)
      model = sm["modelV2"]
      model.position.x, model.position.y = [0.0, 50.0], [0.0, 0.0]
      edges = model.init("roadEdges", 2)
      edges[0].x, edges[0].y = [0.0, 50.0], [-3.5, -3.5]
      model.roadEdgeStds = [0.25, 1.0]
      dat = paint(W, Y) if k < 70 else paint(0, 0) if k < 150 else paint(Y, W)
      other_bus = CanFrame(PAINT_ADDRESS, paint(Y, Y), PAINT_BUS + 1)
      rec.tick(sm, [CanBatch(t, True, [other_bus, CanFrame(PAINT_ADDRESS, dat, PAINT_BUS)])])
    self.assertFalse(rec.off)
    c, = [m.oniqPlace.crossing for m in pm.sent]
    self.assertEqual((c.entryLane, c.entryLaneAtLeast), (2, True))
    self.assertEqual([round(d, 2) for d in c.exitFromLeftEdge], [3.5] * 4)
    self.assertEqual(list(c.exitEdgeStd), [0.25] * 4)
    self.assertAlmostEqual(c.leftYellow, 0.0, places=3)
    self.assertEqual(c.leftSureCount, c.leftYellowCount)
    self.assertEqual(c.leftYellowCount, 21)

  def test_without_a_position(self):
    log = recorder.PlaceLog()
    done = [d for d in map(log.frame, frames(exit_offset=0.8)) if d]
    msg = recorder.build(log, 5 * S, done[0]).oniqPlace
    self.assertFalse(msg.available or msg.valid or msg.crossing.placed)
    self.assertEqual((msg.crossing.outcome, msg.crossing.nearestSide), ("onLine", LEFT))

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

  def test_a_signalled_crossing_at_25_kmh_logs_the_lamp(self):
    """Review r1: the lane-change state is off below 32 km/h, the lamp is not. Every input stamped 4 ms after the model."""
    for lamp in (True, False):
      rec, pm = self.recorder()
      for k, f in enumerate(frames(exit_offset=0.9, v=7.0)):
        rec.tick(sm_at(round(f.t * S), late=4_000_000, f=f, leftBlinker=lamp and 80 <= k < 150), [])
      got = [m.oniqPlace.crossing for m in pm.sent if m.oniqPlace.crossing.outcome]
      self.assertEqual([(c.outcome, c.nearestSide, c.blinker) for c in got], [("onLine", LEFT, LEFT if lamp else 0)])

  def recorder(self, fingerprint="HYUNDAI_IONIQ_9", on=True):
    pm = SimpleNamespace(sent=[])
    pm.send = lambda service, msg: pm.sent.append(messaging.log_from_bytes(msg.to_bytes()))
    cp = car.CarParams.new_message(carFingerprint=fingerprint).to_bytes()
    params = SimpleNamespace(get_bool=lambda key: key == "OniqPlaceLog" and on, get=lambda key: cp)
    return recorder.Recorder(pm, params), pm

  def drive(self, rec, exit_offset=0.8):
    """One crossing with the position frames, 4 ms after the model. The copy of the frame on another bus is not read."""
    for k, f in enumerate(frames(exit_offset=exit_offset)):
      t = round(f.t * S)
      can = [CanFrame(0x374, bytes(8), 130), CanFrame(0x374, raw(moved(HOME, 0.0, k * 0.5)), 0)]
      rec.tick(sm_at(t, late=4_000_000, f=f), [CanBatch(t + 4_000_000, True, can)] if k % 20 == 0 else [])

  def test_records_a_crossing_with_its_place(self):
    rec, pm = self.recorder()
    self.drive(rec)
    last = pm.sent[-1].oniqPlace
    self.assertTrue(last.valid and last.headingKnown)
    self.assertAlmostEqual(last.odometer, 200 * 0.5, delta=1)   # the last position frame came at step 200
    got = [m.oniqPlace.crossing for m in pm.sent if m.oniqPlace.crossing.outcome]
    self.assertEqual([(c.outcome, c.nearestSide, c.placed) for c in got], [("onLine", LEFT, True)])
    north, east = offset(HOME, Point(got[0].latitude, got[0].longitude))
    self.assertAlmostEqual(north, 70 * 0.5 + LAG_S * 10, delta=2)   # where the lines went, 3.5 s in at 10 m/s, and the lag
    self.assertAlmostEqual(east, 0, delta=1)

  def test_other_cars_and_the_switch(self):
    for kw in ({"fingerprint": "HYUNDAI_IONIQ_5"}, {"on": False}):
      rec, pm = self.recorder(**kw)
      self.drive(rec)
      self.assertEqual((pm.sent, rec.off), ([], True))

  def test_a_fault_is_logged_once_and_ends_the_log(self):
    with mock.patch.object(recorder.cloudlog, "exception") as logged:
      rec, pm = self.recorder()
      with mock.patch.object(recorder.PlaceLog, "frame", side_effect=RuntimeError("bug")):
        self.drive(rec)
      sent = len(pm.sent)
      self.drive(rec)
      self.assertEqual((logged.call_count, rec.off, len(pm.sent)), (1, True, sent))

  def test_keeps_no_file(self):
    """The position lives in the rlog only."""
    for path in Path(recorder.__file__).parent.glob("*.py"):
      self.assertNotRegex(path.read_text(), r"\bopen\(|write_text|write_bytes|os\.replace|\.put\w*\(", path.name)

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
