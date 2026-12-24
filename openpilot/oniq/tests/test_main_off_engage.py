"""Every engagement with the camera's MAIN off: what is logged, and when openpilot is asked to disengage and does."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from opendbc.car.hyundai.standstill_engage import StandstillEngage
from opendbc.car.hyundai.tests.test_standstill_engage import StopLoop
from opendbc.car.hyundai.values import CAR, Buttons
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.oniq import main_off_engage
from openpilot.oniq.main_off_engage import ALERTS, FAULTS, MAIN_BUTTON_FRAMES, NO_ANSWER_FRAMES, MainOffEngage
from openpilot.oniq.tests.test_standstill_engage import card_block
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.selfdrived.events import ET, EVENTS, Alert, Events
from openpilot.selfdrive.selfdrived.state import StateMachine

EventName = log.OnroadEvent.EventName


def frame(fields, **values):
  bits = 0
  for name, value in values.items():
    bits |= value << fields[name][0]
  return bits.to_bytes(32, "little")


class Drive:
  def __init__(self):
    self.car = NS(standstill_engage=StandstillEngage(True), cluster_dat=b"", cluster_cars_dat=b"", camera_main=False, main_buttons=[0])
    self.main_off, self.events = MainOffEngage(self.car), []

  def run(self, n=1, enabled=True, start=False, answer=True, brake=False, fault=False, v=5.):
    for _ in range(n):
      self.car.standstill_engage.started = start
      self.car.standstill_engage.active |= start
      start = False
      CS = car.CarState.new_message(brakePressed=brake, vEgoRaw=v, accFaulted=fault)
      CS.cruiseState.enabled = answer
      with mock.patch.object(main_off_engage.cloudlog, "event", lambda name, **kw: self.events.append((name, kw))):
        self.main_off.update(CS, enabled)
    return self.main_off.lost

  def end(self):
    self.car.standstill_engage.active = False
    self.run(enabled=False)

  def engage(self, **kw):
    self.run(start=True, enabled=False, answer=False, **kw)
    return self

  @property
  def steps(self):
    return [kw["step"] for name, kw in self.events if name == "oniq_main_off_engage"]


class TestMainOffEngage(unittest.TestCase):
  def test_followed(self):
    d = Drive().engage(v=50 / 3.6)
    d.run(4, answer=False)
    self.assertFalse(d.run(3000))
    d.end()
    self.assertEqual(["start", "followed", "end"], d.steps)
    self.assertEqual((50.0, False), (d.events[0][1]["v_kph"], d.events[0][1]["brake"]))
    self.assertEqual(.05, d.events[1][1]["after"])
    self.assertEqual((True, False), (d.events[2][1]["followed"], d.events[2][1]["lost"]))

  def test_no_answer(self):
    d = Drive().engage()
    self.assertFalse(d.run(NO_ANSWER_FRAMES - 1, answer=False))
    self.assertTrue(d.run(1, answer=False))
    self.assertTrue(d.run(50, answer=False), "until openpilot is off")
    d.end()
    self.assertFalse(d.main_off.lost)
    self.assertEqual(["start", "lost", "end"], d.steps)
    self.assertEqual("no_answer", d.events[1][1]["why"])
    d.engage()  # the next press starts over
    self.assertFalse(d.run(NO_ANSWER_FRAMES - 1, answer=False))

  def test_the_answer_goes_away_later(self):
    d = Drive().engage()
    d.run(500)
    self.assertFalse(d.run(NO_ANSWER_FRAMES - 1, answer=False))
    self.assertFalse(d.run(1))
    self.assertTrue(d.run(NO_ANSWER_FRAMES, answer=False))

  def test_brake_held_at_a_stop_is_no_request(self):
    d = Drive().engage(brake=True, v=0.)
    self.assertFalse(d.run(3000, brake=True, answer=False, v=0.))
    self.assertFalse(d.run(NO_ANSWER_FRAMES - 1, answer=False))
    self.assertTrue(d.run(1, answer=False))

  def test_camera_faults(self):
    for name in FAULTS:
      d = Drive()
      d.car.cluster_cars_dat = frame(FAULTS, **{name: 2})  # up before: not of this engagement
      d.engage()
      self.assertFalse(d.run(200), name)
      d.car.cluster_cars_dat = frame(FAULTS, **{name: 1})
      self.assertTrue(d.run(1), name)
      self.assertEqual(("camera_fault", {name: 1}), (d.events[-1][1]["why"], d.events[-1][1]["faults"]))

  def test_a_camera_fault_that_comes_back(self):
    d = Drive()
    d.car.cluster_cars_dat = frame(FAULTS, scc=2)
    d.engage()
    self.assertFalse(d.run(50))
    d.car.cluster_cars_dat = frame(FAULTS)
    self.assertFalse(d.run(50))
    d.car.cluster_cars_dat = frame(FAULTS, scc=2)
    self.assertTrue(d.run(1))

  def test_on_the_real_car_state(self):
    from opendbc.car.hyundai.interface import CarInterface
    from opendbc.car.hyundai.tests.test_hyundai_ioniq9 import get_params
    CI = CarInterface(get_params(alpha_long=True))
    d = Drive()
    d.car, d.main_off = CI.CS, MainOffEngage(CI.CS)
    d.car.standstill_engage.enabled = True
    CI.update([])
    d.engage()
    self.assertFalse(d.run(NO_ANSWER_FRAMES - 1, answer=False))
    self.assertTrue(d.run(1, answer=False))
    d.end()
    self.assertEqual(["start", "lost", "end"], d.steps)

  def test_fault_fields_are_the_dbc_ones(self):
    from opendbc.can.dbc import DBC
    signals = {k.lower(): (s.start_bit, s.size) for m in ("CCNC_0x161", "CCNC_0x162")
               for k, s in DBC("hyundai_canfd_generated").name_to_msg[m].sigs.items()}
    self.assertEqual({f"fault_{k}": v for k, v in FAULTS.items()}, {k: v for k, v in signals.items() if k.startswith("fault_")})
    self.assertEqual(ALERTS, {k: v for k, v in signals.items() if k.startswith("alerts_")})

  def test_esc_fault(self):
    d = Drive().engage()
    self.assertTrue(d.run(1, fault=True))
    self.assertEqual("esc_fault", d.events[-1][1]["why"])

  def test_warnings_are_logged_only(self):
    d = Drive()
    d.car.cluster_dat = frame(ALERTS, alerts_5=4)
    d.engage()
    d.run(10)
    d.car.cluster_dat = frame(ALERTS, alerts_5=4, alerts_1=2)
    self.assertFalse(d.run(100))
    self.assertEqual([{"alerts_1": 2}], [kw["alerts"] for _, kw in d.events if kw["step"] == "warning"])

  def test_ends_with_the_cameras_main(self):
    d = Drive().engage()
    d.run(10)
    d.car.standstill_engage.active, d.car.camera_main = False, True
    self.assertFalse(d.run(500, answer=False))
    self.assertEqual((["start", "followed", "end"], True), (d.steps, d.events[-1][1]["camera_main"]))

  def test_camera_drops_its_main(self):
    for pressed in (False, True):
      d = Drive()
      d.car.camera_main = True
      d.run(MAIN_BUTTON_FRAMES)
      d.car.main_buttons = [int(pressed)]
      d.run(1)
      d.car.main_buttons = [0]
      d.run(5)
      d.car.camera_main = False
      d.run(100, enabled=False)
      self.assertEqual([] if pressed else ["oniq_camera_main_lost"], [name for name, _ in d.events], pressed)
      if not pressed:
        self.assertEqual((18.0, False), (d.events[0][1]["v_kph"], d.events[0][1]["enabled"]))


class TestDisengage(unittest.TestCase):
  def test_openpilot_disengages_with_an_alert(self):
    for alive, lost in ((True, True), (True, False), (False, True)):
      state, events = StateMachine(), Events()
      for event in (EventName.buttonEnable, None):
        events.clear()
        if event is not None:
          events.add(event)
        state.update(events)
      events.clear()
      self.lost_event(events, alive, lost)
      enabled, _ = state.update(events)
      self.assertEqual(not (alive and lost), enabled)
      if not enabled:
        self.assertIn(ET.IMMEDIATE_DISABLE, state.current_alert_types)
        alert = EVENTS[EventName.cruiseDisabled][ET.IMMEDIATE_DISABLE]
        assert isinstance(alert, Alert)
        self.assertEqual(("TAKE CONTROL IMMEDIATELY", "Cruise Is Off"), (alert.alert_text_1, alert.alert_text_2))
      # a press while the flag is still up is not refused, and does nothing by itself while off
      self.assertFalse(events.contains(ET.NO_ENTRY))

  @staticmethod
  def lost_event(events, alive, lost):
    class SM(dict):
      alive: dict[str, bool] = {}
    sm = SM(oniqSteering=NS(cruiseLost=lost))
    sm.alive = {"oniqSteering": alive}
    exec(card_block("update_events", "cruiseLost", "selfdrive/selfdrived/selfdrived.py"), {"self": NS(sm=sm, events=events), "EventName": EventName})


class OnCar:
  """the real carState, controller and panda safety, the real MainOffEngage, events and state machine. The ESC follows (ACC_REQ) while the
  panda lets openpilot's SCC_CONTROL through"""

  def __init__(self, speed):
    self.loop, self.events, self.state = StopLoop(), CarEvents(car.CarParams.new_message(brand="hyundai", carFingerprint=str(CAR.HYUNDAI_IONIQ_9),
                                                                                       openpilotLongitudinalControl=True)), StateMachine()
    self.main_off, self.prev, self.enabled, self.alerts, self.log = MainOffEngage(self.loop.CI.CS), car.CarState.new_message(), False, [], []
    self.loop.set_speed(speed)
    self.run(20)

  def run(self, n=1, door=False):
    for _ in range(n):
      self.loop.on = self.enabled
      sends = self.loop.step(enabled=self.enabled, long_active=self.enabled)
      self.loop.bench.values['TCS']['ACC_REQ'] = int(self.enabled and any(a == 0x1A0 and ok for a, _, _, ok in sends))
      CS = self.loop.cs
      with mock.patch.object(main_off_engage.cloudlog, "event", lambda name, **kw: self.log.append(kw)):
        self.main_off.update(CS, self.enabled)
      events = self.events.update(CS, self.prev, car.CarControl.new_message())
      if door:
        events.add(EventName.doorOpen)
      TestDisengage.lost_event(events, True, self.main_off.lost)
      self.enabled, _ = self.state.update(events)
      self.alerts += [(e, t) for e in events.names for t in self.state.current_alert_types]
      self.prev = CS

  def press(self, **kw):
    self.loop.buttons(Buttons.SET_DECEL)
    self.run(5)
    self.loop.buttons()
    self.run(self.loop.ANSWER, **kw)


class TestPandaOff(unittest.TestCase):
  """two orders in which the panda has turned off without openpilot seeing why, a SET held meanwhile"""

  def heartbeat_check(self, d):
    d.press(door=True)  # refused by openpilot, taken by the panda
    self.assertTrue(d.loop.panda and not d.enabled)
    while d.loop.lib.safety_a.state.heartbeat_engaged_mismatches < 2:
      d.run(1)
    d.run(90)
    d.loop.buttons(Buttons.SET_DECEL)
    d.run(20)
    self.assertTrue(d.loop.heartbeat_exit and not d.loop.panda, "with the button held")
    d.alerts.clear()
    d.loop.buttons()

  def main_drops(self, d):
    d.loop.camera_main(1)
    d.run(20)
    d.press()
    d.run(20)
    self.assertTrue(d.loop.panda and d.enabled)
    d.loop.camera_main(0)
    d.run(1)
    d.loop.buttons(Buttons.SET_DECEL)
    d.run(10)
    d.alerts.clear()
    d.loop.buttons()

  def test_the_press_is_refused(self):
    for order in (self.heartbeat_check, self.main_drops):
      for speed in (0., 18.):
        d = OnCar(speed)
        order(d)
        d.run(120)
        self.assertFalse(d.enabled or d.loop.panda)
        self.assertEqual({EventName.wrongCarMode, EventName.buttonEnable}, {e for e, t in d.alerts if t == ET.NO_ENTRY}, speed)
        self.assertNotIn(EventName.cruiseDisabled, [e for e, _ in d.alerts])
        d.press()
        d.run(300)
        self.assertTrue(d.enabled and d.loop.panda and not d.main_off.lost)

  def engaged_alone(self, order, speed):
    """openpilot on and the panda off, as before openpilot asked the panda: the answer is made up"""
    d = OnCar(speed)
    order(d)
    engage = d.loop.engage_state
    with mock.patch.object(engage, "panda_state", lambda allowed, ns, real=engage.panda_state: real(True, ns)):
      for _ in range(d.loop.ANSWER):
        d.run(1)
        if d.enabled:
          break
      self.assertTrue(d.enabled and not d.loop.panda)
      yield d
      frames = 0
      while d.enabled and frames < 200:
        d.run(1)
        frames += 1
      self.assertFalse(d.enabled)
      self.assertIn((EventName.cruiseDisabled, ET.IMMEDIATE_DISABLE), d.alerts)
      yield frames

  def test_no_answer_disengages_with_the_alert(self):
    for order in (self.heartbeat_check, self.main_drops):
      for speed in (0., 18.):
        run = self.engaged_alone(order, speed)
        d = next(run)
        self.assertLessEqual(next(run), NO_ANSWER_FRAMES + 3)  # the ESC gets no request: nothing openpilot sends passes the panda
        self.assertEqual("no_answer", next(kw["why"] for kw in d.log if kw.get("step") == "lost"))
        run.close()

  def test_the_pandas_next_report_disengages_with_the_alert(self):
    for order in (self.heartbeat_check, self.main_drops):
      run = self.engaged_alone(order, 18.)
      d = next(run)
      engage = d.loop.engage_state
      engage.panda_state = StandstillEngage.panda_state.__get__(engage)  # the truth from here on
      self.assertLessEqual(next(run), d.loop.ANSWER + 2)
      self.assertEqual("panda_off", next(kw["why"] for kw in d.log if kw.get("step") == "lost"))
      run.close()


if __name__ == "__main__":
  unittest.main()
