"""The steering-lost warning, from card's message to what the screen, the sound and controlsd get: it warns and changes nothing else."""
import unittest
from types import SimpleNamespace
from unittest import mock

from opendbc.car.structs import car
from openpilot.cereal import log, messaging
from openpilot.oniq.ko.event_texts import HOLD_LANE_TEXTS, REFUSED_TEXTS, START_HOLD_TEXTS, STEER_ALERT_TEXTS
from openpilot.oniq.lead_depart import LeadDepartAlert
from openpilot.oniq.owner_alert import OwnerAlert
from openpilot.oniq.steer_alert import (
  BLUE_LINE_ALERT, HOLD_LANE_ALERT, NO_LEFT_LANE_ALERT, NO_RIGHT_LANE_ALERT, SHOW_FRAMES, START_HOLD_ALERT, START_HOLD_PEDAL_ALERT, STEER_ALERT,
  SteerAlert, VisualAlert,
)
from openpilot.selfdrive.car.card import Car
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import EVENTS, ET, Alert, Events
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine

EventName = log.OnroadEvent.EventName


class Selfdrive:
  """selfdrived's own state machine, alert and publish steps, without its sockets"""

  def __init__(self):
    self.sent, self.CS = {}, car.CarState.new_message()
    self.sm = mock.MagicMock()
    self.sm.frame = 0
    self.sm.updated = {'radarState': False}
    self.lost, self.hold_lane, self.blue_line, self.alive = False, False, False, True
    self.no_left, self.no_right, self.push_ignored, self.start_hold, self.res = False, False, False, False, True
    self.sm.__getitem__.side_effect = lambda s: SimpleNamespace(notSteering=self.lost, holdLane=self.hold_lane, blueLine=self.blue_line,
                                                                 noLeftLane=self.no_left, noRightLane=self.no_right, waitSide=0,
                                                                 pushIgnored=self.push_ignored, cruiseLost=False, holding=self.start_hold, resTaken=self.res)
    self.sm.alive.__getitem__.side_effect = lambda s: self.alive
    self.d = SimpleNamespace(sm=self.sm, pm=SimpleNamespace(send=self.sent.__setitem__), state_machine=StateMachine(), AM=AlertManager(),
                             steer_alert=SteerAlert(), hold_lane_alert=SteerAlert(HOLD_LANE_ALERT), owner_alert=OwnerAlert(False),
                             lead_depart=LeadDepartAlert(), lead_depart_on=True,
                             events=Events(), events_prev=[], personality=log.LongitudinalPersonality.standard,
                             CP=car.CarParams.new_message(), is_metric=True, enabled=False, active=False)

  def step(self, *events):
    self.sm.frame += 1
    self.d.events.clear()
    for e in events:
      self.d.events.add(e)
    self.d.enabled, self.d.active = self.d.state_machine.update(self.d.events)
    SelfdriveD.update_alerts(self.d, self.CS)
    SelfdriveD.publish_selfdriveState(self.d, None)
    return self.sent['selfdriveState'].selfdriveState


def state(ss):
  return ss.enabled, ss.active, str(ss.state), ss.engageable, str(ss.alertHudVisual)


class TestStartHold(unittest.TestCase):
  def test_the_line_is_there_exactly_while_the_start_button_holds(self):
    s, ref = Selfdrive(), Selfdrive()
    s.start_hold = ref.start_hold = True
    self.assertNotEqual(s.step().alertText1, START_HOLD_TEXTS[0])  # openpilot is off
    ref.start_hold = False
    ref.step()
    s.step(EventName.buttonEnable), ref.step(EventName.buttonEnable)
    for _ in range(400):  # until the engage alert is gone
      a, b = s.step(), ref.step()
    self.assertEqual((a.alertText1, str(a.alertSound), a.alertType), (START_HOLD_TEXTS[0], 'none', START_HOLD_ALERT.alert_type))
    self.assertEqual(b.alertText1, '')
    self.assertEqual(state(a), state(b))
    s.lost = True
    self.assertEqual(s.step().alertText1, STEER_ALERT.alert_text_1)
    s.lost = False
    for _ in range(SHOW_FRAMES):
      s.step()
    self.assertEqual(s.step().alertText1, START_HOLD_TEXTS[0])
    s.alive = False
    self.assertEqual(s.step().alertText1, '')
    s.alive, s.start_hold = True, False
    self.assertEqual(s.step().alertText1, '')

  def test_it_names_res_only_while_a_press_would_be_taken(self):
    s = Selfdrive()
    s.step(EventName.buttonEnable)
    s.start_hold = True
    for _ in range(400):
      s.step()
    for s.res in (True, False, True):
      a = s.step()
      self.assertEqual((a.alertText1, str(a.alertSound)), (START_HOLD_TEXTS[0 if s.res else 1], 'none'))
    self.assertEqual((START_HOLD_ALERT.alert_text_1, START_HOLD_PEDAL_ALERT.alert_text_1), START_HOLD_TEXTS)
    self.assertNotIn('RES', START_HOLD_PEDAL_ALERT.alert_text_1)

  def test_a_selfdrived_that_never_hears_of_it_does_not_mind(self):
    with mock.patch('openpilot.selfdrive.selfdrived.selfdrived.messaging.SubMaster', side_effect=InterruptedError) as sub, self.assertRaises(InterruptedError):
      SelfdriveD(car.CarParams.new_message(brand='mock'))
    self.assertIn('oniqStart', sub.call_args.args[0])
    self.assertTrue(all('oniqStart' in sub.call_args.kwargs[k] for k in ('ignore_alive', 'ignore_avg_freq', 'ignore_valid')))


class TestSteerAlert(unittest.TestCase):
  def test_shown_with_sound_and_nothing_else_changes(self):
    s, ref = Selfdrive(), Selfdrive()
    for x in (s, ref):
      x.step(EventName.buttonEnable)
      for _ in range(400):
        x.step()
    s.lost = True
    for i in range(300):
      s.lost = i < 30
      ss, r = s.step(), ref.step()
      self.assertEqual(state(ss), state(r))
      self.assertTrue(ss.enabled and ss.active)
      if i < 30 + SHOW_FRAMES - 1:
        self.assertEqual((ss.alertText1, ss.alertText2, str(ss.alertSound), str(ss.alertStatus)),
                         ('Steer Now', 'Steering Assist Stopped', 'promptRepeat', 'userPrompt'))
      else:
        self.assertEqual(ss.alertText1, r.alertText1)
      self.assertEqual(s.d.events.names, ref.d.events.names)

  def test_not_shown_disengaged_or_without_card(self):
    s = Selfdrive()
    s.lost = True
    self.assertEqual(s.step().alertText1, '')
    s.step(EventName.buttonEnable)
    for _ in range(25):  # the engage sound first, 0.2 s
      ss = s.step()
    self.assertEqual(ss.alertText1, 'Steer Now')
    self.assertNotEqual(s.step(EventName.buttonCancel).alertText1, 'Steer Now')  # at once
    s = Selfdrive()
    s.lost, s.alive = True, False
    s.step(EventName.buttonEnable)
    for _ in range(25):
      ss = s.step()
    self.assertNotEqual(ss.alertText1, 'Steer Now')

  def test_every_alert_that_matters_more_or_reaches_the_cluster_stays(self):
    # controlsd passes alertHudVisual to the car port, which decides by it what the cluster gets (hide_hands_off)
    for name, alerts in EVENTS.items():
      for kind, alert in alerts.items():
        if isinstance(alert, Alert):
          shown = SteerAlert().update(True, True, alert)
          self.assertEqual(shown.visual_alert, alert.visual_alert, name)
          if kind in (ET.IMMEDIATE_DISABLE, ET.SOFT_DISABLE) or alert.priority > STEER_ALERT.priority:
            self.assertIs(shown, alert, name)
    # and a lane change or a car in the blind spot, when steering is lost, gives way
    self.assertIs(SteerAlert().update(True, True, EVENTS[EventName.laneChange][ET.WARNING]), STEER_ALERT)

  def test_texts_are_the_translated_ones(self):
    self.assertEqual((STEER_ALERT.alert_text_1, STEER_ALERT.alert_text_2), STEER_ALERT_TEXTS)
    self.assertEqual((HOLD_LANE_ALERT.alert_text_1, HOLD_LANE_ALERT.alert_text_2), HOLD_LANE_TEXTS)
    refused = (BLUE_LINE_ALERT, NO_LEFT_LANE_ALERT, NO_RIGHT_LANE_ALERT)
    self.assertEqual(tuple(a.alert_text_1 for a in refused), REFUSED_TEXTS)
    self.assertEqual({a.visual_alert for a in refused}, {VisualAlert.none})
    self.assertEqual((STEER_ALERT.visual_alert, HOLD_LANE_ALERT.visual_alert), (VisualAlert.none, VisualAlert.none))

  def test_withdrawn_lane_change_asks_the_driver_to_hold_the_lane(self):
    s = Selfdrive()
    s.step(EventName.buttonEnable)
    for _ in range(400):
      s.step()
    s.hold_lane = True
    ss = s.step()
    self.assertEqual((ss.alertText1, str(ss.alertSound)), ('Hold Your Lane', 'promptRepeat'))
    self.assertTrue(ss.enabled and ss.active)
    s.lost = True  # no steering at all matters more
    self.assertEqual(s.step().alertText1, 'Steer Now')
    s = Selfdrive()
    s.hold_lane = True
    self.assertEqual(s.step().alertText1, '')  # not engaged

  def test_blue_line_takes_the_place_of_steer_left_only(self):
    s = Selfdrive()
    s.step(EventName.buttonEnable)
    for _ in range(400):
      s.step()
    s.blue_line = True
    self.assertEqual(s.step().alertText1, '')
    for event in (EventName.preLaneChangeLeft, EventName.preLaneChangeRight):
      self.assertEqual(s.step(event).alertText1, 'Blue Line, No Lane Change')
    for _ in range(50):
      s.step()
    self.assertEqual(s.step(EventName.laneChangeBlocked).alertText1, 'Next Lane Not Clear')
    for _ in range(50):
      s.step()
    s.blue_line = False
    self.assertNotIn(s.step(EventName.preLaneChangeLeft).alertText1, ('', 'Blue Line, No Lane Change'))

  def test_no_lane_goes_before_steer_but_never_hides_a_blocked_lane(self):
    for side, event, text in (("no_left", EventName.preLaneChangeLeft, "No Lane on the Left"),
                              ("no_right", EventName.preLaneChangeRight, "No Lane on the Right")):
      s = Selfdrive()
      s.step(EventName.buttonEnable)
      for _ in range(400):
        s.step()
      setattr(s, side, True)
      self.assertEqual(s.step().alertText1, "")
      self.assertEqual(s.step(event).alertText1, text)
      for _ in range(50):
        s.step()
      # held back by radar, the model or memory: no blind-spot bit
      self.assertEqual(s.step(EventName.laneChangeBlocked).alertText1, "Next Lane Not Clear")

  def test_does_not_ask_for_a_push_that_would_not_count(self):
    for event in (EventName.preLaneChangeLeft, EventName.preLaneChangeRight):
      s = Selfdrive()
      s.step(EventName.buttonEnable)
      for _ in range(400):
        s.step()
      s.push_ignored = True
      self.assertEqual(s.step(event).alertText1, "")
      s.no_left = True
      self.assertEqual(s.step(event).alertText1, "No Lane on the Left")
      s.no_left = False
      self.assertEqual(s.step(EventName.laneChangeBlocked).alertText1, "Next Lane Not Clear")
      for _ in range(50):
        s.step()
      s.push_ignored = False
      self.assertIn("to Start Lane Change", s.step(event).alertText1)


class TestCard(unittest.TestCase):
  def test_published_on_change_and_at_5_hz(self):
    sent, lost = [], SimpleNamespace(alert=False)
    CC = car.CarControl.new_message()
    CI = SimpleNamespace(CC=SimpleNamespace(steer_watch=lost), apply=lambda CC, now: (car.CarControl.Actuators.new_message(), []))
    sm = mock.MagicMock()
    c = SimpleNamespace(initialized_prev=True, sm=sm, CI=CI, oniq_steering=(False, False, 0), start_press=None, main_off_engage=None, smooth_stop=None,
                        steady_hand=None, hides_unwatched=False,
                        blinker_piggyback=SimpleNamespace(update=lambda CS, CC, now: CC),
                        pm=SimpleNamespace(send=lambda s, m: sent.append((s, sm.frame, m))))
    for i in range(1, 101):
      sm.frame, lost.alert = i, 33 <= i < 47
      Car.controls_update(c, car.CarState.new_message(), CC)
    got = [(f, messaging.log_from_bytes(m.to_bytes()).oniqSteering.notSteering) for s, f, m in sent if s == 'oniqSteering']
    self.assertEqual(got, [(20, False), (33, True), (40, True), (47, False), (60, False), (80, False), (100, False)])

  def test_an_engagement_without_effect_is_sent_at_once(self):
    sent, main_off = [], SimpleNamespace(lost=False)
    CI = SimpleNamespace(CC=SimpleNamespace(steer_watch=SimpleNamespace(alert=False)),
                         apply=lambda CC, now: (car.CarControl.Actuators.new_message(), []))
    sm = mock.MagicMock()
    c = SimpleNamespace(initialized_prev=True, sm=sm, CI=CI, oniq_steering=(False, False, 0), start_press=None, main_off_engage=main_off, smooth_stop=None,
                        steady_hand=None, hides_unwatched=False,
                        blinker_piggyback=SimpleNamespace(update=lambda CS, CC, now: CC),
                        pm=SimpleNamespace(send=lambda s, m: sent.append((s, sm.frame, m))))
    for i in range(1, 41):
      sm.frame, main_off.lost = i, 7 <= i < 13
      Car.controls_update(c, car.CarState.new_message(), car.CarControl.new_message())
    got = [(f, messaging.log_from_bytes(m.to_bytes()).oniqSteering) for s, f, m in sent if s == 'oniqSteering']
    self.assertEqual([(f, m.notSteering, m.cruiseLost) for f, m in got], [(7, False, True), (13, False, False), (20, False, False), (40, False, False)])

  def test_a_car_without_it(self):
    sent = []
    CI = SimpleNamespace(CC=SimpleNamespace(), apply=lambda CC, now: (car.CarControl.Actuators.new_message(), []))
    sm = mock.MagicMock()
    sm.frame = 20
    c = SimpleNamespace(initialized_prev=True, sm=sm, CI=CI, oniq_steering=(False, False, 0), start_press=None, main_off_engage=None, smooth_stop=None,
                        steady_hand=None, hides_unwatched=False,
                        blinker_piggyback=SimpleNamespace(update=lambda CS, CC, now: CC),
                        pm=SimpleNamespace(send=lambda s, m: sent.append(s)))
    Car.controls_update(c, car.CarState.new_message(), car.CarControl.new_message())
    self.assertEqual(sent, ['sendcan'])


if __name__ == '__main__':
  unittest.main()
