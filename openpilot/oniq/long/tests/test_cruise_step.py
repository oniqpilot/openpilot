"""Row 3: a held cruise +/- steps 10 with CRUISE_STEP_10, exactly as Carrot's _long_button_speed; stock 5 otherwise."""
import math

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import flags
from openpilot.oniq.long.cruise_step import CARROT_STEP, STOCK_STEP, long_press_step
from openpilot.selfdrive.car.cruise import CRUISE_LONG_PRESS, VCruiseHelper

ButtonType = car.CarState.ButtonEvent.Type


def carrot_long_button_speed(speed, accel):
  """Carrot a8506841a selfdrive/car/cruise.py:568-574 (metric), the button test made a bool."""
  factor = 1.0
  selected = round(speed / factor, 6)
  if accel:
    return (math.floor(selected / 10) + 1) * 10 * factor
  return (math.ceil(selected / 10) - 1) * 10 * factor


def cp(long=True):
  return car.CarParams(openpilotLongitudinalControl=long, pcmCruise=False)


def hold(helper, button, frames):
  """Press, hold, release after `frames` updates; v_cruise at the end."""
  for i in range(frames + 1):
    events = [{"type": button, "pressed": True}] if i == 0 else [{"type": button, "pressed": False}] if i == frames else []
    cs = car.CarState(vEgo=20., cruiseState={"available": True, "standstill": False}, buttonEvents=events)
    helper.update_v_cruise(cs, enabled=True, is_metric=True)
  return helper.v_cruise_kph


class TestCruiseStep(OpenpilotTestCase):
  def test_step_by_setting(self):
    self.assertEqual(long_press_step(cp()), STOCK_STEP)
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    self.assertEqual(long_press_step(cp()), CARROT_STEP)
    self.assertEqual(long_press_step(cp(long=False)), STOCK_STEP)
    Params().put(flags.PARAM, flags.VISION_CURVE)
    self.assertEqual(long_press_step(cp()), STOCK_STEP)

  def test_held_button_matches_carrot(self):
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    for start in (43, 50, 57, 120):
      for button in (ButtonType.accelCruise, ButtonType.decelCruise):
        helper = VCruiseHelper(cp())
        helper.v_cruise_kph = start
        # one long-press step, then the release (a release after a long press adds no short step)
        got = hold(helper, button, CRUISE_LONG_PRESS + 1)
        self.assertEqual(got, carrot_long_button_speed(start, button == ButtonType.accelCruise), (start, button))

  def test_stock_step_unchanged_when_off(self):
    helper = VCruiseHelper(cp())
    helper.v_cruise_kph = 43
    self.assertEqual(hold(helper, ButtonType.accelCruise, CRUISE_LONG_PRESS + 1), 45)
    helper.v_cruise_kph = 43
    self.assertEqual(hold(helper, ButtonType.accelCruise, 3), 44)  # a short press is 1 either way
