"""Blinker yield (oniq/long/blinker_yield.py): built only with the param and openpilot long, acts only on a blocked lane
change, never asks for more than the planner, and enters and leaves without a step."""
from types import SimpleNamespace as NS

import numpy as np

from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import blinker_yield as by
from openpilot.oniq.long.blinker_yield import BlinkerYield
from openpilot.oniq.long.tests.test_model_stop import CP_LONG, CP_STOCK, model_msg, radar, sm_of
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner


class Sm(dict):
  ok = True

  def all_checks(self, services):
    return self.ok


def scene(v=14., side="left", state="preLaneChange", direction=None, occupied=True, long=True, **cs):
  fields = {"vEgo": v, "leftBlinker": side == "left", "rightBlinker": side == "right", "leftBlindspot": occupied and side == "left",
                "rightBlindspot": occupied and side == "right", "gasPressed": False, "brakePressed": False}
  return Sm(carState=NS(**(fields | cs)), carControl=NS(longActive=long),
            modelV2=NS(meta=NS(laneChangeState=state, laneChangeDirection=direction or side or "none")))


def drive(y, planned, seconds, reset=False, **kw):
  return [y.update(scene(**kw), planned, DT_MDL, reset) for _ in range(round(seconds / DT_MDL))]


class TestGate(OpenpilotTestCase):
  def test_default_off_and_built_only_with_param_and_openpilot_long(self):
    self.assertIs(Params().get_default_value(by.PARAM), False)
    self.assertIsNone(BlinkerYield.create(CP_LONG))
    self.assertIsNone(LongitudinalPlanner(CP_LONG).blinker_yield)
    Params().put_bool(by.PARAM, True, block=True)
    self.assertIsInstance(BlinkerYield.create(CP_LONG), BlinkerYield)
    self.assertIsNone(BlinkerYield.create(CP_STOCK))

  def test_slowing_is_off_while_the_rear_is_unknown(self):
    self.assertFalse(by.REAR_UNKNOWN_MAY_SLOW)
    self.assertEqual(min(drive(BlinkerYield(), 0.8, 8.)), 0.0)

  def test_both_sides_hold(self):
    for side in ("left", "right"):
      self.assertEqual(drive(BlinkerYield(), 0.8, 2., side=side)[-1], 0.0)

  def test_anything_else_leaves_the_plan_alone(self):
    for kw in ({"side": None}, {"occupied": False}, {"state": "off"}, {"state": "laneChangeStarting"}, {"direction": "right"},
               {"long": False}, {"gasPressed": True}, {"brakePressed": True}, {"rightBlinker": True}, {"v": by.MIN_SPEED - 0.1},
               {"v": float("nan")}, {"reset": True}, {"leftBlindspot": False, "rightBlindspot": True}):
      with self.subTest(**kw):
        self.assertEqual(set(drive(BlinkerYield(may_slow=True), 0.8, 2., **kw)), {0.8})

  def test_guided_turn_leaves_the_plan_alone_for_the_whole_activation(self):
    guided = [True]
    y = BlinkerYield(lambda cs: guided[0], may_slow=True)
    self.assertEqual(set(drive(y, 0.8, 1.)), {0.8})
    guided[0] = False
    self.assertEqual(set(drive(y, 0.8, 1.)), {0.8})
    drive(y, 0.8, 0.1, side=None)
    self.assertEqual(drive(y, 0.8, 2.)[-1], -0.5)

  def test_stale_inputs_release(self):
    y = BlinkerYield()
    drive(y, 0.8, 2.)
    sm = scene()
    sm.ok = False
    self.assertEqual([y.update(sm, 0.8, DT_MDL, False) for _ in range(60)][-1], 0.8)


class TestShape(OpenpilotTestCase):
  def test_never_above_the_plan_and_braking_is_untouched(self):
    rng = np.random.default_rng(0)
    y = BlinkerYield(may_slow=True)
    for _ in range(4000):
      planned = float(rng.uniform(-3.5, 2.0))
      sm = scene(v=float(rng.uniform(8, 25)), side=rng.choice(["left", "right"]), occupied=bool(rng.random() < 0.8))
      out = y.update(sm, planned, DT_MDL, False)
      self.assertLessEqual(out, planned)
      if planned <= by.SLOW_ACCEL:
        self.assertEqual(out, planned)

  def test_enters_and_leaves_without_a_step(self):
    for kw in ({"occupied": False}, {"side": None}, {"state": "laneChangeStarting"}):
      with self.subTest(**kw):
        y = BlinkerYield(may_slow=True)
        out = drive(y, 1.0, 0.5, occupied=False) + drive(y, 1.0, 2.) + drive(y, 1.0, 4., **kw)
        steps = np.diff(out)
        self.assertEqual(min(out), by.SLOW_ACCEL)
        self.assertGreaterEqual(steps.min(), -by.APPLY_JERK * DT_MDL - 1e-9)
        self.assertLessEqual(steps.max(), by.RELEASE_JERK * DT_MDL + 1e-9)
        self.assertEqual(out[-1], 1.0)

  def test_gas_brake_and_disengage_end_at_once(self):
    for kw in ({"gasPressed": True}, {"brakePressed": True}, {"long": False}, {"reset": True}):
      y = BlinkerYield(may_slow=True)
      drive(y, 0.8, 2.)
      self.assertEqual(drive(y, 0.8, DT_MDL, **kw), [0.8])

  def test_flickering_blind_spot_does_not_renew_the_budget(self):
    y = BlinkerYield()
    for _ in range(12):
      drive(y, 0.8, 0.9)
      drive(y, 0.8, 0.1, occupied=False)
    self.assertEqual(drive(y, 0.8, 4.)[-1], 0.8)

  def test_closed_loop_speed_loss_and_time_are_bounded(self):
    for v0 in (9.2, 10., 12., 20.):
      with self.subTest(v0=v0):
        y, v, a, speeds, slow = BlinkerYield(may_slow=True), v0, 0., [], 0
        for _ in range(round(15 / DT_MDL)):
          out = y.update(scene(v=v), 0., DT_MDL, False)
          a += (out - a) * DT_MDL / 0.3
          v += a * DT_MDL
          slow += out < 0
          speeds.append(v)
        self.assertLessEqual(v0 - min(speeds), 2.0)
        self.assertGreaterEqual(min(speeds), min(v0, by.MIN_SPEED))
        self.assertLessEqual(slow * DT_MDL, by.MAX_SLOW_TIME + 1.1)


def planner_outputs(y, **kw):
  p = LongitudinalPlanner(CP_LONG, init_v=14.)
  p.blinker_yield = y
  out = []
  for _ in range(60):
    sm = sm_of(model_msg(None, 15., 0.4), radar(), 14.)
    extra = scene(**kw)
    sm['carState'] = NS(**(vars(sm['carState']) | vars(extra['carState'])))
    sm['carControl'] = NS(longActive=True, orientationNED=[])
    # The planner reads the real model message; the cap only reads its meta.
    sm['modelV2'] = Meta(sm['modelV2'], extra['modelV2'].meta)
    p.update(sm)
    out.append((p.published_a_target, float(p.output_a_target), p.output_should_stop))
  return out


class Meta:
  def __init__(self, model, meta):
    self.model, self.meta = model, meta

  def __getattr__(self, name):
    return getattr(self.model, name)


class TestPlanner(OpenpilotTestCase):
  def test_not_waiting_is_identical(self):
    self.assertEqual(planner_outputs(BlinkerYield(may_slow=True), occupied=False), planner_outputs(None))

  def test_waiting_changes_only_the_published_target(self):
    off, on = planner_outputs(None), planner_outputs(BlinkerYield())
    self.assertGreater(off[-1][0], 0.2)
    self.assertAlmostEqual(on[-1][0], 0.0)
    self.assertEqual([x[1:] for x in off], [x[1:] for x in on])
