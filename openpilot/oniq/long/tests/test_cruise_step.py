"""Row 3: a held cruise +/- steps 10 km/h or 10 mph with CRUISE_STEP_10, as Carrot's _long_button_speed; stock otherwise."""
import math

from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import flags
from openpilot.oniq.long.cruise_step import carrot_long_press
from openpilot.selfdrive.car.cruise import CRUISE_LONG_PRESS, VCruiseHelper

ButtonType = car.CarState.ButtonEvent.Type
ACCEL, DECEL = ButtonType.accelCruise, ButtonType.decelCruise
LONG, SHORT = CRUISE_LONG_PRESS + 1, 3  # one long-press step then the release (adds no short step); a tap


def carrot_long_button_speed(speed, accel, is_metric):
  """Carrot a8506841a selfdrive/car/cruise.py:568-574, the button test made a bool and is_metric an argument."""
  factor = 1.0 if is_metric else CV.MPH_TO_KPH
  selected = round(speed / factor, 6)
  if accel:
    return (math.floor(selected / 10) + 1) * 10 * factor
  return (math.ceil(selected / 10) - 1) * 10 * factor


def cp(long=True):
  return car.CarParams(openpilotLongitudinalControl=long, pcmCruise=False)


def press(helper, button, frames, is_metric=True):
  """Press, hold, release after `frames` updates; v_cruise at the end."""
  for i in range(frames + 1):
    events = [{"type": button, "pressed": True}] if i == 0 else [{"type": button, "pressed": False}] if i == frames else []
    cs = car.CarState(vEgo=20., cruiseState={"available": True, "standstill": False}, buttonEvents=events)
    helper.update_v_cruise(cs, enabled=True, is_metric=is_metric)
  return helper.v_cruise_kph


def helper_at(kph):
  helper = VCruiseHelper(cp())
  helper.v_cruise_kph = kph
  return helper


class TestCruiseStep(OpenpilotTestCase):
  def test_on_by_setting(self):
    self.assertFalse(carrot_long_press(cp()))
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    self.assertTrue(carrot_long_press(cp()))
    self.assertFalse(carrot_long_press(cp(long=False)))
    Params().put(flags.PARAM, flags.VISION_CURVE)
    self.assertFalse(carrot_long_press(cp()))

  def test_held_button_matches_carrot(self):
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    # off the stored grid; on it (80.5 km/h = 50.02 mph) Carrot's 6-digit rounding holds a held - at 50 mph, see below
    for is_metric, starts in ((True, (43, 50, 57, 120)), (False, (40.2, 80.2, 100., 113.))):
      for start in starts:
        for button in (ACCEL, DECEL):
          got = press(helper_at(start), button, LONG, is_metric)
          want = round(carrot_long_button_speed(start, button == ACCEL, is_metric), 1)  # stock stores 0.1 km/h
          self.assertEqual(got, want, (is_metric, start, button))

  def test_imperial_hold_steps_10_mph(self):
    # r1: a 16 km/h grid (IMPERIAL_INCREMENT 1.6 x 10) took a held + from 80.2 km/h (49.8 mph) to 96 km/h (59.7 mph)
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    helper = helper_at(80.2)
    mph = []
    for button in (ACCEL, ACCEL, DECEL, DECEL, DECEL):
      mph.append(round(press(helper, button, LONG, is_metric=False) * CV.KPH_TO_MPH, 2))
    # every stop on the 10 mph grid, and a held - leaves 50 mph (stored 80.5 km/h = 50.02 mph) instead of sticking
    self.assertEqual(round(carrot_long_button_speed(80.5, False, False) * CV.KPH_TO_MPH), 50)  # Carrot's would stick
    self.assertEqual([round(m) for m in mph], [50, 60, 50, 40, 30])
    for m in mph:
      self.assertAlmostEqual(m, round(m), delta=0.05)

  def test_imperial_next_to_a_boundary(self):
    # r2: rounding to 0.1 mph took 80.4 km/h (49.958 mph) for 50 mph, so a held + went to 60 mph
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    cases = {80.4: (50, 40), 80.5: (60, 40), 80.6: (60, 50)}  # stored 80.5 km/h is 50 mph; 80.4 below, 80.6 above it
    for start, (up, down) in cases.items():
      for button, want in ((ACCEL, up), (DECEL, down)):
        got = press(helper_at(start), button, LONG, is_metric=False)
        self.assertEqual(got, round(want * CV.MPH_TO_KPH, 1), (start, button))

  def test_metric_next_to_a_boundary(self):
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    for start, (up, down) in {49.9: (50, 40), 50.: (60, 40), 50.1: (60, 50)}.items():
      self.assertEqual((press(helper_at(start), ACCEL, LONG), press(helper_at(start), DECEL, LONG)), (up, down), start)

  def test_short_press_keeps_one_unit_with_step_10(self):
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    self.assertEqual(press(helper_at(43), ACCEL, SHORT), 44)
    self.assertEqual(press(helper_at(43), DECEL, SHORT), 42)
    self.assertEqual(press(helper_at(80.2), ACCEL, SHORT, is_metric=False), 81.8)  # stock's 1.6 km/h (1 mph)
    self.assertEqual(press(helper_at(80.2), DECEL, SHORT, is_metric=False), 78.6)

  def test_stock_unchanged_when_off(self):
    self.assertEqual(press(helper_at(43), ACCEL, LONG), 45)
    self.assertEqual(press(helper_at(43), ACCEL, SHORT), 44)
    self.assertEqual(press(helper_at(80.2), ACCEL, LONG, is_metric=False), 88.)  # stock's 8 km/h grid
