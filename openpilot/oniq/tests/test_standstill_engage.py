"""SET / RES with the camera's MAIN off: card arms both sides by itself, the set speed, and the real events and state machine."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from opendbc.car.hyundai.standstill_engage import StandstillEngage
from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
from opendbc.car.structs import car
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.cereal import log
from openpilot.oniq.main_off_engage import MainOffEngage
from openpilot.oniq.resume_start import ENGAGE_FRAMES, ResumeStart
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.car.cruise import V_CRUISE_INITIAL, V_CRUISE_UNSET, VCruiseHelper
from openpilot.selfdrive.selfdrived.events import ET, EVENTS, Events
from openpilot.selfdrive.selfdrived.state import StateMachine

OPENPILOT = Path(__file__).resolve().parents[2]
CARD = "selfdrive/car/card.py"
ButtonType = car.CarState.ButtonEvent.Type
EventName = log.OnroadEvent.EventName
State = log.SelfdriveState.OpenpilotState
FLAG = ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_STANDSTILL_ENGAGE


def card_block(function: str, source: str, file: str = CARD, does: str = ""):
  """the production statement of card.py (or another file) whose test has source, and whose body has does"""
  func = next(n for n in ast.walk(ast.parse((OPENPILOT / file).read_text())) if isinstance(n, ast.FunctionDef) and n.name == function)
  node = next(n for n in func.body if isinstance(n, ast.If) and source in ast.unparse(n.test) and does in ast.unparse(n))
  return compile(ast.Module(body=[node], type_ignores=[]), file, "exec")


class TestOptIn(unittest.TestCase):
  def opt_in(self, *, param=0xEC0D, fingerprint=CAR.HYUNDAI_IONIQ_9, long_control=True, controller=True):
    CP = NS(carFingerprint=fingerprint, openpilotLongitudinalControl=long_control, alternativeExperience=0,
            safetyConfigs=[NS(safetyParam=param)])
    card = NS(CP=CP, CI=NS(CS=NS(standstill_engage=StandstillEngage())), standstill_engage=None, main_off_engage=None,
              resume_start=None)  # no params: there is no setting to read
    exec(card_block("__init__", "CANFD_ALT_BUTTONS"),
         {"self": card, "controller_available": controller, "HyundaiCar": CAR, "HyundaiSafetyFlags": HyundaiSafetyFlags,
          "ALTERNATIVE_EXPERIENCE": ALTERNATIVE_EXPERIENCE, "MainOffEngage": MainOffEngage, "ResumeStart": ResumeStart})
    # both sides together, never one of them
    self.assertEqual(CP.alternativeExperience == FLAG, card.CI.CS.standstill_engage.enabled)
    self.assertEqual(CP.alternativeExperience == FLAG, card.standstill_engage is not None)
    self.assertEqual(CP.alternativeExperience == FLAG, card.main_off_engage is not None)
    self.assertEqual(CP.alternativeExperience == FLAG, card.resume_start is not None)
    self.assertEqual(param, CP.safetyConfigs[0].safetyParam)
    return CP.alternativeExperience

  def test_opt_in(self):
    for param in (0x040D, 0x640D, 0xEC0D):
      self.assertEqual(FLAG, self.opt_in(param=param))
    for kw in ({"fingerprint": CAR.HYUNDAI_IONIQ_5}, {"long_control": False}, {"controller": False}, {"param": 0x000D},
               {"param": 0x640D | HyundaiSafetyFlags.CANFD_ALT_BUTTONS}):
      self.assertEqual(0, self.opt_in(**kw), kw)


class SM(dict):
  updated: dict[str, bool] = {}
  logMonoTime: dict[str, int] = {}


class Drive:
  """carState frames through card's cruise helper, the real car events and the real state machine. The panda takes every press unless
  panda is False, and reports at 10 Hz"""

  BUTTONS = (ButtonType.accelCruise, ButtonType.decelCruise)

  def __init__(self, camera_main=False, on=True, panda=True):
    self.camera_main, self.panda, self.frames = camera_main, panda, 0
    self.CP = car.CarParams.new_message(brand="hyundai", carFingerprint=str(CAR.HYUNDAI_IONIQ_9), openpilotLongitudinalControl=True)
    self.events, self.state = CarEvents(self.CP), StateMachine()
    self.standstill = StandstillEngage(on)
    self.card = NS(v_cruise_helper=VCruiseHelper(self.CP), standstill_engage=self.standstill if on else None,
                   main_off_engage=NS(update=lambda CS, enabled: None))
    self.card.resume_start = ResumeStart()
    self.block = card_block("state_update", "self.standstill_engage is not None")
    self.prev, self.button, self.enabled, self.enabled_prev, self.ns, self.blocked = car.CarState.new_message(), 0, False, False, 0, False
    self.alerts: Events = Events()

  def frame(self, button=0, brake=False, **kw):
    self.ns += 20_000_000
    CS = car.CarState.new_message(canValid=True, brakePressed=brake, gearShifter="drive", **{"standstill": True, **kw})
    pressed = []
    if button != self.button:
      kind = {1: ButtonType.accelCruise, 2: ButtonType.decelCruise}
      pressed = [car.CarState.ButtonEvent.new_message(pressed=bool(button), type=kind[button or self.button])]
    self.button = button
    active = self.standstill.update(self.camera_main, [not kw.get("standstill", True)], [brake], [button], [0], self.ns)
    CS.cruiseState.available = (self.camera_main or active) and not self.standstill.refused  # carstate.py
    CS.buttonEvents = self.standstill.button_events(pressed) if self.standstill.enabled else pressed
    CS.buttonEnable = any(b.type in self.BUTTONS and not b.pressed for b in CS.buttonEvents)  # CarInterface.update
    helper = self.card.v_cruise_helper
    helper.update_v_cruise(CS, self.enabled, True)
    self.card.sm = SM(carControl=NS(enabled=self.enabled), pandaStates=[NS(controlsAllowed=self.panda)])
    self.frames += 1
    self.card.sm.updated = {"pandaStates": self.frames % 5 == 0}
    self.card.sm.logMonoTime = {"pandaStates": self.ns + 1_000_000}
    exec(self.block, {"self": self.card, "CS": CS, "V_CRUISE_INITIAL": V_CRUISE_INITIAL})
    if self.enabled and not self.enabled_prev:
      helper.initialize_v_cruise(self.prev, 40)
    self.enabled_prev = self.enabled
    CS.vCruise = float(helper.v_cruise_kph)

    events = self.events.update(CS, self.prev, car.CarControl.new_message())
    # selfdrived.py: the brake disengages, and a resume with no set speed is refused
    if brake and (not self.prev.brakePressed or not CS.standstill):
      events.add(EventName.pedalPressed)
    self.blocked = CS.vCruise > 250 and any(b.type in (ButtonType.accelCruise, ButtonType.resumeCruise) for b in CS.buttonEvents)
    if self.blocked and not button:
      events.add(EventName.resumeBlocked)
    self.alerts = events
    self.enabled, _ = self.state.update(events)
    self.prev = CS
    return CS


class TestEngage(unittest.TestCase):
  def press(self, button, drive=None, **kw):
    drive = drive or Drive()
    for b in [0] * 12 + [button] * 5:
      drive.frame(b, **kw)
    return self.release(drive, **kw)

  def release(self, drive, **kw):
    """to the frame the release gets out: the panda's answer to it is here"""
    for _ in range(7):
      if any(not b.pressed for b in drive.frame(0, **kw).buttonEvents):
        return drive
    self.fail("the release never came")

  def test_set_and_res_engage_at_40(self):
    for button in (1, 2):
      drive = self.press(button)
      self.assertEqual(State.enabled, drive.state.state, button)
      for _ in range(5):
        CS = drive.frame()
        self.assertEqual(40, CS.vCruise)
      self.assertEqual(State.enabled, drive.state.state)

  def test_moving(self):
    for button in (1, 2):
      for kph, set_speed in ((3, 40), (10, 40), (30, 40), (46, 46), (100, 100)):
        kw = {"standstill": False, "vEgo": kph / 3.6}
        drive = self.press(button, **kw)
        self.assertEqual(State.enabled, drive.state.state, (button, kph))
        for _ in range(100):
          CS = drive.frame(**kw)
          self.assertEqual(set_speed, CS.vCruise, (button, kph))
        self.assertEqual(State.enabled, drive.state.state)
        drive.frame(brake=True, **kw)
        for _ in range(60):
          drive.frame(**kw)
        self.assertEqual((State.disabled, False), (drive.state.state, drive.standstill.active))

  def test_res_with_the_cameras_main_on_and_no_set_speed(self):
    for kph, set_speed in ((0, 40), (30, 40), (72, 72)):
      kw = {"standstill": kph == 0, "vEgo": kph / 3.6}
      off = self.press(1, Drive(camera_main=True, on=False), **kw)
      self.assertEqual((State.disabled, True), (off.state.state, off.blocked), "as before, where it is not armed")
      drive = self.press(1, Drive(camera_main=True), **kw)
      self.assertEqual(State.enabled, drive.state.state, kph)
      for _ in range(100):
        self.assertEqual(set_speed, drive.frame(**kw).vCruise)
      # now there is a set speed, and RES goes back to it whatever the speed
      drive.frame(brake=True, **kw)
      self.assertEqual(State.disabled, drive.state.state)
      kw["vEgo"] += 5.
      self.press(1, drive, **kw)
      self.assertEqual((State.enabled, set_speed), (drive.state.state, drive.frame(**kw).vCruise))

  def test_a_refused_res_leaves_no_set_speed(self):
    drive = self.press(1, Drive(camera_main=True), standstill=False, vEgo=15., doorOpen=True)
    self.assertEqual((State.disabled, 54), (drive.state.state, drive.prev.vCruise))
    for _ in range(ENGAGE_FRAMES):
      drive.frame(standstill=False, vEgo=15.)
    self.assertEqual(V_CRUISE_UNSET, drive.prev.vCruise)
    self.press(1, drive, standstill=False, vEgo=30.)
    self.assertEqual((State.enabled, 108), (drive.state.state, drive.frame(standstill=False, vEgo=30.).vCruise))

  def test_moving_with_the_brake_held_does_not_engage(self):
    drive = self.press(2, brake=True, standstill=False, vEgo=5.)
    self.assertEqual((State.disabled, False), (drive.state.state, drive.standstill.active))
    for _ in range(60):
      drive.frame(standstill=False, vEgo=5.)
    self.assertEqual(State.disabled, drive.state.state)

  def test_the_set_speed_stays_after_a_brake_with_a_button_held(self):
    kw = {"standstill": False, "vEgo": 60 / 3.6}
    for held, then in ((1, 2), (2, 1), (1, 1), (2, 2)):
      for brake_first in (True, False):
        drive = self.press(2, **kw)
        for _ in range(10):
          drive.frame(**kw)
        for brake in (False, True, not brake_first):
          drive.panda = not brake and drive.panda  # the brake makes it exit and drops the press
          for _ in range(10):
            drive.frame(held, brake=brake, **kw)
        for brake in (not brake_first, False):
          for _ in range(20):
            drive.frame(brake=brake, **kw)
        self.assertEqual(State.disabled, drive.state.state)
        drive.panda = True
        self.press(then, drive, **kw)
        drive.frame(**kw)
        self.assertEqual({60}, {drive.frame(**kw).vCruise for _ in range(300)}, (held, then, brake_first))
        self.assertEqual(State.enabled, drive.state.state)

  def test_a_press_the_panda_did_not_take_is_refused_like_any_press_with_cruise_off(self):
    drive, kw = Drive(panda=False), {"standstill": False, "vEgo": 5.}
    self.press(2, drive, **kw)
    self.assertEqual((State.disabled, False), (drive.state.state, drive.standstill.active))
    self.assertIn(EventName.wrongCarMode, drive.alerts.names)
    self.assertIn(ET.NO_ENTRY, drive.state.current_alert_types)
    drive.panda = True
    self.press(2, drive, **kw)
    self.assertEqual(State.enabled, drive.state.state)

  def test_brake_held_waits_and_says_so(self):
    drive = self.press(2, brake=True)
    self.assertEqual(State.preEnabled, drive.state.state)
    drive.frame(brake=True)
    self.assertEqual(State.preEnabled, drive.state.state)
    self.assertIn(EventName.preEnableStandstill, drive.alerts.names)
    self.assertEqual("Release Brake to Engage", EVENTS[EventName.preEnableStandstill][ET.PRE_ENABLE].alert_text_1)
    self.assertIn(ET.PRE_ENABLE, drive.state.current_alert_types)
    drive.frame()
    self.assertEqual(State.enabled, drive.state.state)
    drive.frame(brake=True)  # the next brake press ends it, and it does not come back by itself
    self.assertEqual(State.disabled, drive.state.state)
    for _ in range(60):
      drive.frame()
    self.assertEqual(State.disabled, drive.state.state)
    self.assertEqual(V_CRUISE_UNSET, drive.prev.vCruise)

  def test_no_entry_checks_still_refuse(self):
    for kw in ({"doorOpen": True}, {"seatbeltUnlatched": True}, {"parkingBrake": True}, {"espDisabled": True}, {"accFaulted": True}):
      drive = self.press(2, **kw)
      self.assertEqual(State.disabled, drive.state.state, kw)
      for _ in range(60):
        drive.frame(**kw)
      drive.frame()  # the cause is gone: the old press does not engage
      self.assertEqual(State.disabled, drive.state.state, kw)
      self.assertFalse(drive.standstill.active, kw)


if __name__ == "__main__":
  unittest.main()
