"""SET / RES at a full stop with the camera's MAIN off: card's opt-in, the set speed, and the real events and state machine."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from opendbc.car.hyundai.standstill_engage import StandstillEngage
from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
from opendbc.car.structs import car
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.cereal import log
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET, VCruiseHelper
from openpilot.selfdrive.selfdrived.events import ET, EVENTS, Events
from openpilot.selfdrive.selfdrived.state import StateMachine

CARD = Path(__file__).resolve().parents[2] / "selfdrive/car/card.py"
ButtonType = car.CarState.ButtonEvent.Type
EventName = log.OnroadEvent.EventName
State = log.SelfdriveState.OpenpilotState
FLAG = ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_STANDSTILL_ENGAGE


def card_block(function: str, source: str):
  """the production statement of card.py whose test is source"""
  func = next(n for n in ast.walk(ast.parse(CARD.read_text())) if isinstance(n, ast.FunctionDef) and n.name == function)
  node = next(n for n in func.body if isinstance(n, ast.If) and source in ast.unparse(n.test))
  return compile(ast.Module(body=[node], type_ignores=[]), str(CARD), "exec")


class TestOptIn(unittest.TestCase):
  def opt_in(self, *, param=0xEC0D, on=True, fingerprint=CAR.HYUNDAI_IONIQ_9, long_control=True, controller=True):
    CP = NS(carFingerprint=fingerprint, openpilotLongitudinalControl=long_control, alternativeExperience=0,
            safetyConfigs=[NS(safetyParam=param)])
    card = NS(CP=CP, CI=NS(CS=NS(standstill_engage=StandstillEngage())), standstill_engage=None,
              params=NS(get_bool=lambda key: {"OniqStandstillEngage": on}[key]))
    exec(card_block("__init__", "OniqStandstillEngage"),
         {"self": card, "controller_available": controller, "HyundaiCar": CAR, "HyundaiSafetyFlags": HyundaiSafetyFlags,
          "ALTERNATIVE_EXPERIENCE": ALTERNATIVE_EXPERIENCE})
    # both sides together, never one of them
    self.assertEqual(CP.alternativeExperience == FLAG, card.CI.CS.standstill_engage.enabled)
    self.assertEqual(CP.alternativeExperience == FLAG, card.standstill_engage is not None)
    self.assertEqual(param, CP.safetyConfigs[0].safetyParam)
    return CP.alternativeExperience

  def test_opt_in(self):
    for param in (0x040D, 0x640D, 0xEC0D):
      self.assertEqual(FLAG, self.opt_in(param=param))
    for kw in ({"on": False}, {"fingerprint": CAR.HYUNDAI_IONIQ_5}, {"long_control": False}, {"controller": False}, {"param": 0x000D},
               {"param": 0x640D | HyundaiSafetyFlags.CANFD_ALT_BUTTONS}):
      self.assertEqual(0, self.opt_in(**kw), kw)


class Drive:
  """carState frames through card's cruise helper, the real car events and the real state machine"""

  BUTTONS = (ButtonType.accelCruise, ButtonType.decelCruise)

  def __init__(self):
    self.CP = car.CarParams.new_message(brand="hyundai", carFingerprint=str(CAR.HYUNDAI_IONIQ_9), openpilotLongitudinalControl=True)
    self.events, self.state = CarEvents(self.CP), StateMachine()
    self.standstill = StandstillEngage(True)
    self.card = NS(v_cruise_helper=VCruiseHelper(self.CP), standstill_engage=self.standstill, initial_cruise_speed=40)
    self.block = card_block("state_update", "self.standstill_engage is not None")
    self.prev, self.button, self.enabled, self.enabled_prev, self.ns, self.blocked = car.CarState.new_message(), 0, False, False, 0, False
    self.alerts: Events = Events()

  def frame(self, button=0, brake=False, **kw):
    self.ns += 20_000_000
    CS = car.CarState.new_message(canValid=True, standstill=True, brakePressed=brake, gearShifter="drive", **kw)
    if button != self.button:
      kind = {1: ButtonType.accelCruise, 2: ButtonType.decelCruise}
      CS.buttonEvents = [car.CarState.ButtonEvent.new_message(pressed=bool(button), type=kind[button or self.button])]
    self.button = button
    CS.buttonEnable = any(b.type in self.BUTTONS and not b.pressed for b in CS.buttonEvents)  # CarInterface.update
    CS.cruiseState.available = self.standstill.update(False, True, brake, [button], [0], [self.ns // 20_000_000 % 15], self.ns)
    helper = self.card.v_cruise_helper
    helper.update_v_cruise(CS, self.enabled, True)
    self.card.sm = {"carControl": NS(enabled=self.enabled)}
    exec(self.block, {"self": self.card, "CS": CS})
    if self.enabled and not self.enabled_prev:
      helper.initialize_v_cruise(self.prev, 40)
    self.enabled_prev = self.enabled
    CS.vCruise = float(helper.v_cruise_kph)

    events = self.events.update(CS, self.prev, car.CarControl.new_message())
    # selfdrived.py: a resume with no set speed is refused
    self.blocked = CS.vCruise > 250 and any(b.type in (ButtonType.accelCruise, ButtonType.resumeCruise) for b in CS.buttonEvents)
    if self.blocked and not button:
      events.add(EventName.resumeBlocked)
    self.alerts = events
    self.enabled, _ = self.state.update(events)
    self.prev = CS
    return CS


class TestEngage(unittest.TestCase):
  def press(self, button, **kw):
    drive = Drive()
    for b in [0] * 12 + [button] * 5:
      drive.frame(b, **kw)
    drive.frame(0, **kw)
    return drive

  def test_set_and_res_engage_at_40(self):
    for button in (1, 2):
      drive = self.press(button)
      self.assertEqual(State.enabled, drive.state.state, button)
      for _ in range(5):
        CS = drive.frame()
        self.assertEqual(40, CS.vCruise)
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
