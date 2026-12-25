"""triggers.py and blinkerd: what each source wants from real cereal messages, the holds, the gates, the message."""
import math
import unittest

import numpy as np

from openpilot.cereal import custom, log, messaging
from openpilot.oniq.blinker import blinkerd
from openpilot.oniq.blinker.triggers import (AVOID_ON_M, LEFT, NONE, RIGHT, SOURCES, TURN_ON, Frame, Hold, Reason, Triggers,
                                             avoid, avoid_offset, lane_change, navi, turn)
from openpilot.selfdrive.modeld.constants import ModelConstants

T = np.array(ModelConstants.T_IDXS)
X = np.array(ModelConstants.X_IDXS)


def model(lc_state="off", lc_dir="none", turn_left=0.0, turn_right=0.0, path_y=0.0, probs=(0.9, 0.9, 0.9, 0.9), width=3.4,
          v=15.0):
  msg = log.Event.new_message()
  md = msg.init("modelV2")
  md.meta.laneChangeState = lc_state
  md.meta.laneChangeDirection = lc_dir
  dp = [0.0] * (4 * ModelConstants.DESIRE_LEN)
  for h in range(4):
    dp[h * ModelConstants.DESIRE_LEN + log.Desire.turnLeft] = turn_left
    dp[h * ModelConstants.DESIRE_LEN + log.Desire.turnRight] = turn_right
  md.meta.desirePrediction = dp
  md.position.x = [float(x) for x in T * v]
  md.position.y = [float(path_y * min(t / 1.5, 1.0)) for t in T]  # on path_y from 1.5 s  # drifts to path_y by 2 s
  lines = md.init("laneLines", 4)
  for line, off in zip(lines, (-1.5 * width, -width / 2, width / 2, 1.5 * width), strict=True):
    line.x = [float(x) for x in X]
    line.y = [float(off)] * len(X)
  md.laneLineProbs = list(probs)
  return msg.modelV2.as_reader()


def navi_msg(direction="left", distance=50.0, valid=True):
  msg = log.Event.new_message()
  n = msg.init("oniqNavi")
  n.nextTurn.valid = valid
  n.nextTurn.direction = direction
  n.nextTurn.distance = distance
  return msg.oniqNavi.as_reader()


def frame(md=None, v=15.0, engaged=True, nav=None):
  return Frame(md if md is not None else model(), v, engaged, nav)


class TestSources(unittest.TestCase):
  def test_lane_change(self):
    self.assertEqual(LEFT, lane_change(frame(model("laneChangeStarting", "left"))))
    self.assertEqual(RIGHT, lane_change(frame(model("laneChangeStarting", "right"))))
    for st in ("off", "preLaneChange", "laneChangeFinishing"):
      self.assertEqual(NONE, lane_change(frame(model(st, "left"))), st)

  def test_turn(self):
    self.assertEqual(LEFT, turn(frame(model(turn_left=TURN_ON), v=8)))
    self.assertEqual(RIGHT, turn(frame(model(turn_right=0.8), v=8)))
    self.assertEqual(NONE, turn(frame(model(turn_left=TURN_ON - 0.01), v=8)))
    self.assertEqual(NONE, turn(frame(model(turn_left=0.9), v=20)))  # not a turn at 72 km/h

  def test_avoid(self):
    self.assertAlmostEqual(-0.8, avoid_offset(model(path_y=-0.8)), places=3)
    self.assertEqual(LEFT, avoid(frame(model(path_y=-(AVOID_ON_M + 0.05)))))  # modelV2 y + right
    self.assertEqual(RIGHT, avoid(frame(model(path_y=AVOID_ON_M + 0.05))))
    self.assertEqual(NONE, avoid(frame(model(path_y=AVOID_ON_M - 0.05))))
    self.assertEqual(NONE, avoid(frame(model(path_y=-1.0), v=3)))
    self.assertEqual(NONE, avoid(frame(model(path_y=-1.0, probs=(0.9, 0.5, 0.9, 0.9)))))
    self.assertEqual(NONE, avoid(frame(model(path_y=-1.0, width=5.0))))
    self.assertEqual(NONE, avoid(frame(model("laneChangeStarting", "left", path_y=-1.0))))  # that is laneChange's
    self.assertEqual(NONE, avoid(frame(model(path_y=-1.0, turn_left=0.9), v=8)))

  def test_avoid_malformed_model(self):
    msg = log.Event.new_message()
    msg.init("modelV2")
    self.assertTrue(math.isnan(avoid_offset(msg.modelV2.as_reader())))
    self.assertEqual(NONE, avoid(frame(msg.modelV2.as_reader())))

  def test_navi(self):
    self.assertEqual(LEFT, navi(frame(nav=navi_msg("left", 40.0), v=5)))
    self.assertEqual(RIGHT, navi(frame(nav=navi_msg("right", 100.0), v=15)))  # 7 s at 54 km/h = 105 m
    self.assertEqual(NONE, navi(frame(nav=navi_msg("right", 120.0), v=15)))
    self.assertEqual(NONE, navi(frame(nav=navi_msg("left", 41.0), v=0)))
    self.assertEqual(LEFT, navi(frame(nav=navi_msg("left", -4.0), v=5)))
    self.assertEqual(NONE, navi(frame(nav=navi_msg("left", -6.0), v=5)))
    self.assertEqual(NONE, navi(frame(nav=navi_msg(valid=False), v=5)))
    self.assertEqual(NONE, navi(frame(nav=None, v=5)))


class TestHold(unittest.TestCase):
  def test_on_and_off(self):
    h = Hold(0.5, 1.0)
    out = [h.update(LEFT) for _ in range(12)] + [h.update(NONE) for _ in range(22)]
    self.assertEqual([NONE] * 10 + [LEFT] * 2 + [LEFT] * 20 + [NONE] * 2, out)

  def test_a_flicker_does_not_start_it(self):
    h = Hold(0.5, 1.0)
    out = [h.update(LEFT if i % 5 else NONE) for i in range(40)]
    self.assertEqual({NONE}, set(out))

  def test_side_change_after_the_hold(self):
    h = Hold(0.0, 0.5)
    h.update(LEFT)
    out = [h.update(RIGHT) for _ in range(13)]
    self.assertEqual([LEFT] * 10 + [RIGHT] * 3, out)  # the owner ends the left lamp before any right one


class TestTriggers(unittest.TestCase):
  def test_enabled_only(self):
    tr = Triggers({Reason.navi})
    f = frame(model("laneChangeStarting", "left"), v=5, nav=navi_msg("right", 20.0))
    self.assertEqual([(RIGHT, Reason.navi)], tr.step(f))

  def test_engaged_only(self):
    tr = Triggers({s.reason for s in SOURCES})
    f = frame(model("laneChangeStarting", "left"), engaged=False)
    self.assertEqual([], tr.step(f))
    self.assertEqual([(LEFT, Reason.laneChange)], tr.step(frame(model("laneChangeStarting", "left"))))

  def test_disengaging_drops_the_hold(self):
    tr = Triggers({Reason.laneChange})
    tr.step(frame(model("laneChangeStarting", "left")))
    self.assertEqual([], tr.step(frame(model("laneChangeStarting", "left"), engaged=False)))

  def test_reason_codes(self):
    names = list(custom.OniqBlinker.Reason.schema.enumerants)
    self.assertEqual(["laneChange", "turn", "avoid", "navi", "autoLaneChange", "overtake", "atc"], names)

  def test_every_source_has_its_own_default_off_param(self):
    from openpilot.common.params import Params
    params = Params()
    for s in SOURCES:
      self.assertFalse(params.get_bool(s.param), s.param)
    self.assertEqual(len(SOURCES), len({s.param for s in SOURCES}))


class FakeSM(dict):
  def __init__(self, md, v=15.0, enabled=True, nav=None, nav_age_ns=0):
    cs = log.Event.new_message().init("carState")
    cs.vEgo = v
    cc = log.Event.new_message().init("carControl")
    cc.enabled = enabled
    super().__init__(modelV2=md, carState=cs.as_reader(), carControl=cc.as_reader(), oniqNavi=nav,
                     oniqLaneGate=log.Event.new_message().init("oniqLaneGate").as_reader())
    self.alive = self.valid = {"oniqLaneGate": True}
    self.seen = {"oniqNavi": nav is not None}
    self.logMonoTime = {"modelV2": 10_000_000_000, "oniqNavi": 10_000_000_000 - nav_age_ns}


class FakePM:
  def __init__(self):
    self.sent = []

  def send(self, service, msg):
    self.sent.append(messaging.log_from_bytes(msg.to_bytes()))


class FakeParams:
  def __init__(self, on):
    self.on = on

  def get_bool(self, key):
    return key in self.on


class TestDaemon(unittest.TestCase):
  def tick(self, sm, on=("OniqBlinkerLaneChange",)):
    pm = FakePM()
    d = blinkerd.Daemon(sm, pm, FakeParams(set(on)))
    d.tick()
    return pm.sent[-1]

  def test_publishes_the_wants(self):
    ev = self.tick(FakeSM(model("laneChangeStarting", "right")))
    self.assertTrue(ev.valid)
    self.assertEqual([("right", "laneChange")], [(str(w.side), str(w.reason)) for w in ev.oniqBlinker.wants])
    self.assertEqual(["laneChange"], [str(x) for x in ev.oniqBlinker.enabled])
    self.assertTrue(ev.oniqBlinker.engaged)

  def test_a_kept_request_wants_its_lamp(self):
    # OniqLaneChangeWait: modeld keeps a blocked request (oniqLaneGate.waitSide)
    for side, name in ((1, "left"), (2, "right")):
      sm = FakeSM(model())
      gate = log.Event.new_message().init("oniqLaneGate")
      gate.waitSide = side
      sm["oniqLaneGate"] = gate.as_reader()
      self.assertEqual([(name, "laneChange")], [(str(w.side), str(w.reason)) for w in self.tick(sm).oniqBlinker.wants])
      sm.alive = {"oniqLaneGate": False}
      self.assertEqual(0, len(self.tick(sm).oniqBlinker.wants))

  def test_the_lamp_of_a_kept_request_is_given_up_with_it(self):
    # Codex wait r1: cancelled, and the want went on for 0.5 s. A lost gate frame is no cancel, and a change that ran keeps its 0.5 s
    t = Triggers({Reason.laneChange})
    off, start = model(), model("laneChangeStarting", "left")

    def step(m, wait):
      return [side for side, _ in t.step(Frame(m, 14., True, None, wait))]
    self.assertEqual([[LEFT], [LEFT], [LEFT], []], [step(off, 1), step(off, None), step(off, 1), step(off, 0)])
    self.assertEqual([[LEFT], [LEFT], [LEFT]], [step(off, 1), step(start, 1), step(off, 0)])

  def test_a_side_that_does_not_exist_is_no_request(self):
    sm = FakeSM(model())
    gate = log.Event.new_message().init("oniqLaneGate")
    gate.waitSide = 255
    sm["oniqLaneGate"] = gate.as_reader()
    self.assertEqual(0, len(self.tick(sm).oniqBlinker.wants))

  def test_only_the_lane_change_needs_no_setting(self):
    ev = self.tick(FakeSM(model("laneChangeStarting", "right")), on=())
    self.assertEqual([("right", "laneChange")], [(str(w.side), str(w.reason)) for w in ev.oniqBlinker.wants])
    ev = self.tick(FakeSM(model(), v=5, nav=navi_msg("left", 30.0), nav_age_ns=100_000_000), on=())
    self.assertEqual(0, len(ev.oniqBlinker.wants))

  def test_stale_navi_is_none(self):
    ev = self.tick(FakeSM(model(), v=5, nav=navi_msg("left", 30.0), nav_age_ns=600_000_000), on=("OniqBlinkerNavi",))
    self.assertEqual(0, len(ev.oniqBlinker.wants))
    ev = self.tick(FakeSM(model(), v=5, nav=navi_msg("left", 30.0), nav_age_ns=100_000_000), on=("OniqBlinkerNavi",))
    self.assertEqual([("left", "navi")], [(str(w.side), str(w.reason)) for w in ev.oniqBlinker.wants])
    self.assertAlmostEqual(30.0, ev.oniqBlinker.naviDistance)

  def test_a_failed_frame_is_published_invalid(self):
    sm = FakeSM(model())
    sm["carState"] = None  # no vEgo
    ev = self.tick(sm)
    self.assertFalse(ev.valid)
    self.assertIn("AttributeError", ev.oniqBlinker.error)
    self.assertEqual(0, len(ev.oniqBlinker.wants))


if __name__ == "__main__":
  unittest.main()
