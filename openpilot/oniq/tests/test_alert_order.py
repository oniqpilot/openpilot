"""The alerts of four features on one screen, through selfdrived's own alert step: which one is seen, and that none stays hidden.

From strongest: "Steer Now", "Hold Your Lane", the lane change event ("Next Lane Not Clear", or what a kept request waits for),
"Lead Car Departed"."""
import unittest
from unittest import mock

from opendbc.car.hyundai.steer_watch import SteerWatch
from openpilot.cereal import log
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import lead_depart
from openpilot.oniq.lead_depart import QUIET_S, SHOW_S
from openpilot.oniq.tests.lead_rests import Selfdrive, fill, load

BLOCKED = log.OnroadEvent.EventName.laneChangeBlocked
STEER, HOLD, LANE, LEAD = "Steer Now", "Hold Your Lane", "Next Lane Not Clear", "Lead Car Departed"
GAP, AGAIN = "Waiting for a Gap", "Signal Again to Go"
SECOND = 100  # selfdrived steps


class TestAlertOrder(unittest.TestCase):
  def setUp(self):
    prefix = OpenpilotPrefix()
    prefix.__enter__()
    self.addCleanup(prefix.__exit__, None, None, None)
    self.logged = mock.patch.object(lead_depart.cloudlog, "event").start()
    self.addCleanup(mock.patch.stopall)
    self.rest = load()["28"]
    self.s = Selfdrive(True)
    self.s.engage(self.rest)
    fill(self.s.sm, self.rest, next(i for i, (v, _, gas, *_) in enumerate(self.rest["car"]) if v < .01 and not gas and self.rest["long"][i]))

  def step(self, blocked=False, hold=False, lost=False, wait=0, again=False):
    gate = self.s.sm["oniqLaneGate"]
    gate.holdLane, gate.waitSide, gate.askAgain, self.s.sm["oniqSteering"].notSteering = hold, wait, again, lost
    return self.s.step(*([BLOCKED] if blocked else [])).alertText1

  def departed(self):
    """The rule has just told a departure and the plan still holds us."""
    alert = self.s.d.lead_depart
    alert.rule.departure, alert.frames_left, alert.shown = lead_depart.Departure(0., 4., .6), int(SHOW_S * SECOND), False
    alert.quiet_frames = SECOND * 2
    self.s.sm["longitudinalPlan"].shouldStop = True

  def test_the_strongest_is_shown(self):
    for asked, seen in (({"blocked": True}, LANE), ({"blocked": True, "hold": True}, HOLD), ({"hold": True, "lost": True}, STEER),
                        ({"blocked": True, "hold": True, "lost": True}, STEER)):
      with self.subTest(asked):
        self.departed()
        self.assertEqual({self.step(**asked) for _ in range(20)}, {seen})
        for _ in range(3 * SECOND):
          self.step()

  def test_the_blocked_lane_is_seen_again_after_hold_your_lane(self):
    self.step(blocked=True, hold=True)
    seen = [self.step(blocked=True) for _ in range(2 * SECOND)]
    self.assertEqual(list(dict.fromkeys(seen)), [HOLD, LANE])

  def test_a_departure_waits_for_the_blocked_lane_and_its_sound(self):
    self.departed()
    self.assertEqual({self.step(blocked=True) for _ in range(SECOND // 2)}, {LANE})
    seen = [self.step() for _ in range(2 * SECOND)]
    self.assertGreaterEqual(seen.index(LEAD), int(QUIET_S * SECOND))

  def test_a_lane_alert_takes_the_screen_from_a_departure_at_once(self):
    for asked, text in (({"blocked": True}, LANE), ({"hold": True}, HOLD), ({"lost": True}, STEER)):
      with self.subTest(text):
        self.departed()
        self.assertEqual(self.step(), LEAD)
        self.assertEqual(self.step(**asked), text)
        self.assertNotIn(LEAD, [self.step() for _ in range(4 * SECOND)])

  def test_a_kept_request_never_hides_a_call_to_steer_and_comes_back_after_it(self):
    for again, text in ((False, GAP), (True, AGAIN)):
      kept = {"blocked": True, "wait": 1, "again": again}
      for asked, seen in (({"hold": True}, HOLD), ({"lost": True}, STEER)):
        with self.subTest(text, over=seen):
          self.assertEqual({self.step(**kept) for _ in range(20)}, {text})
          self.assertEqual(self.step(**kept, **asked), seen)
          self.assertEqual(list(dict.fromkeys(self.step(**kept) for _ in range(2 * SECOND))), [seen, text])
          for _ in range(3 * SECOND):
            self.step()

  def test_a_departure_waits_for_a_kept_request(self):
    self.departed()
    self.assertEqual({self.step(blocked=True, wait=2) for _ in range(SECOND)}, {GAP})
    self.assertEqual([t for t in dict.fromkeys(self.step() for _ in range(5 * SECOND)) if t], [GAP, LEAD])

  def let_go(self, hand):
    """openpilot steered, then let go 40 deg short of the request: what the car's own watch says, and what is seen. A lane
    change that was withdrawn at the same time asks to hold the lane. hand: torque from 0.5 s before, as it is what makes
    openpilot let go."""
    watch, seen = SteerWatch(), []
    for i in range(3 * SECOND):
      steering = i < SECOND
      sent = [(watch.counter, False)] if i else []
      torque = hand if i >= SECOND // 2 else 0.
      watch.update(sent, True, False, abs(torque) > 250, 5. if steering else 40., torque)
      watch.on_sent(i & 0xFF, steering)
      seen.append(self.step(hold=not steering, lost=watch.alert))
    return seen[:SECOND], seen[SECOND:]

  def test_let_go_with_no_hand_on_the_wheel_comes_before_hold_your_lane(self):
    before, after = self.let_go(0.)
    self.assertEqual(set(before), {""})
    self.assertEqual(list(dict.fromkeys(after)), [HOLD, STEER])

  def test_a_driver_who_cancels_the_change_by_hand_is_told_to_hold_the_lane_only(self):
    self.assertEqual(set(self.let_go(-300.)[1]), {HOLD})


if __name__ == "__main__":
  unittest.main()
