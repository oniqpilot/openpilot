"""Blinker yield (oniq/long/blinker_yield.py): built only with the param and openpilot long, acts only on a blocked lane
change, never asks for more than the planner, and enters and leaves without a step."""
import time
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import numpy as np

from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import blinker_yield as by
from openpilot.oniq.long.blinker_yield import BlinkerYield
from openpilot.oniq.long.tests.test_model_stop import CP_LONG, CP_STOCK, model_msg, radar, sm_of
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_SPEED_MIN
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner


class Sm(dict):
  ok = True  # every check of every service
  valid = {"carState": True}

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
    self.assertIsInstance(LongitudinalPlanner(CP_LONG).blinker_yield, BlinkerYield)
    self.assertIsNone(BlinkerYield.create(CP_STOCK))
    Params().remove(by.PARAM)
    Params().put_bool(by.PARAM_WAIT, True, block=True)
    y = BlinkerYield.create(CP_LONG)
    assert y is not None
    self.assertFalse(y.by_lamp)
    self.assertIsNone(y.gate())  # modeld is not running

  def test_a_kept_request_is_followed_through_the_gate(self):
    # OniqLaneChangeWait: card hides the lamp from carState, and any sensor may have seen the neighbour
    gate = NS(waitSide=1, makeRoom=True)
    kept = {"leftBlinker": False, "leftBlindspot": False}
    y = BlinkerYield(by_lamp=False, gate=lambda: gate)
    self.assertEqual(drive(y, 0.8, 2., **kept)[-1], by.SLOW_ACCEL)
    self.assertGreaterEqual(min(drive(y, 0.8, 9., **kept)), by.SLOW_ACCEL)  # the same budget as for a lamp
    drive(y, 0.8, 1., **kept)  # easing out
    self.assertEqual(set(drive(y, 0.8, 3., **kept)), {0.8})
    gate.makeRoom = False  # it falls back by itself, whatever the blind-spot sensor says
    self.assertEqual(set(drive(BlinkerYield(gate=lambda: gate), 0.8, 2.)), {0.8})
    self.assertEqual(set(drive(BlinkerYield(by_lamp=False), 0.8, 2.)), {0.8})  # nothing kept: that setting alone does not act

  def test_a_lost_gate_frame_does_not_give_a_new_budget(self):
    # Codex wait r1: 3 s, one planner frame without the gate, 3 s more
    gate = NS(waitSide=1, makeRoom=True)
    kept = {"leftBlinker": False, "leftBlindspot": False}
    seen = [gate]
    y = BlinkerYield(by_lamp=False, gate=lambda: seen[0])
    out = drive(y, 0.8, 3., **kept)
    seen[0] = None
    out += drive(y, 0.8, DT_MDL, **kept)
    seen[0] = gate
    out += drive(y, 0.8, 6., **kept)
    self.assertLessEqual(sum(a < 0 for a in out) * DT_MDL, by.MAX_SLOW_TIME + 1.1)
    gate.waitSide = 0  # over: the next request has its own
    drive(y, 0.8, 2., **kept)
    gate.waitSide = 1
    self.assertEqual(drive(y, 0.8, 2., **kept)[-1], by.SLOW_ACCEL)

  def test_a_side_that_does_not_exist_is_no_request(self):
    y = BlinkerYield(by_lamp=False, gate=lambda: NS(waitSide=255, makeRoom=True))
    self.assertEqual(set(drive(y, 0.8, 2., side="right", rightBlinker=False, rightBlindspot=False)), {0.8})

  def test_both_sides_slow(self):
    for side in ("left", "right"):
      self.assertEqual(drive(BlinkerYield(), 0.8, 2., side=side)[-1], by.SLOW_ACCEL)

  def test_anything_else_leaves_the_plan_alone(self):
    for kw in ({"side": None}, {"occupied": False}, {"state": "off"}, {"state": "laneChangeStarting"}, {"direction": "right"},
               {"long": False}, {"gasPressed": True}, {"brakePressed": True}, {"rightBlinker": True}, {"v": BlinkerYield().min_speed - 0.1},
               {"v": float("nan")}, {"reset": True}, {"leftBlindspot": False, "rightBlindspot": True}):
      with self.subTest(**kw):
        self.assertEqual(set(drive(BlinkerYield(), 0.8, 2., **kw)), {0.8})

  def test_guided_turn_leaves_the_plan_alone_for_the_whole_activation(self):
    guided = [True]
    y = BlinkerYield(lambda cs: guided[0])
    self.assertEqual(set(drive(y, 0.8, 1.)), {0.8})
    guided[0] = False
    self.assertEqual(set(drive(y, 0.8, 1.)), {0.8})
    drive(y, 0.8, 0.1, side=None)
    self.assertEqual(drive(y, 0.8, 2.)[-1], -0.5)

  def test_guidance_reaches_the_built_object(self):
    from openpilot.cereal import messaging
    Params().put_bool(by.PARAM, True, block=True)
    turn = NS(valid=True, distance=80., direction="left")
    navi = NS(enabled=True, error="", guidance=NS(valid=True, state=1), ts=time.monotonic_ns(), nextTurn=turn)
    sub = MagicMock(valid={"oniqNavi": True}, alive={"oniqNavi": True})
    sub.__getitem__.return_value = navi
    # The boot clock runs ahead of the monotonic one after a suspend; navid stamps with the monotonic one.
    with patch.object(messaging, "SubMaster", return_value=sub):
      y = BlinkerYield.create(CP_LONG)
    self.assertTrue(y.turn_intent(scene()["carState"]))
    self.assertFalse(y.turn_intent(scene(side="right")["carState"]))

  def test_stale_inputs_ease_out(self):
    y = BlinkerYield()
    drive(y, 0.8, 2.)
    sm = scene()
    sm.ok = False
    out = [y.update(sm, 0.8, DT_MDL, False) for _ in range(60)]
    self.assertAlmostEqual(out[0], by.SLOW_ACCEL + by.RELEASE_JERK * DT_MDL)
    self.assertLessEqual(np.diff(out).max(), by.RELEASE_JERK * DT_MDL + 1e-9)
    self.assertEqual(out[-1], 0.8)

  def test_opposite_change_in_progress_does_not_end_the_new_side(self):
    y = BlinkerYield()
    drive(y, 0.8, 0.5, state="laneChangeStarting", direction="left")
    drive(y, 0.8, 0.5, side="right", state="laneChangeStarting", direction="left")
    self.assertEqual(drive(y, 0.8, 2., side="right")[-1], by.SLOW_ACCEL)


class TestShape(OpenpilotTestCase):
  def test_never_above_the_plan_and_braking_is_untouched(self):
    rng = np.random.default_rng(0)
    y = BlinkerYield()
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
        y = BlinkerYield()
        out = drive(y, 1.0, 0.5, occupied=False) + drive(y, 1.0, 2.) + drive(y, 1.0, 4., **kw)
        steps = np.diff(out)
        self.assertEqual(min(out), by.SLOW_ACCEL)
        self.assertGreaterEqual(steps.min(), -by.APPLY_JERK * DT_MDL - 1e-9)
        self.assertLessEqual(steps.max(), by.RELEASE_JERK * DT_MDL + 1e-9)
        self.assertEqual(out[-1], 1.0)

  def test_gas_brake_and_disengage_end_at_once(self):
    for kw in ({"gasPressed": True}, {"brakePressed": True}, {"long": False}, {"reset": True}):
      y = BlinkerYield()
      drive(y, 0.8, 2.)
      self.assertEqual(drive(y, 0.8, DT_MDL, **kw), [0.8])

  def test_pedal_ends_the_whole_activation(self):
    for pedal in ("gasPressed", "brakePressed"):
      y = BlinkerYield()
      drive(y, 0.8, 1.)
      drive(y, 0.8, 0.1, **{pedal: True})
      self.assertEqual(set(drive(y, 0.8, 2.)), {0.8})
      drive(y, 0.8, 0.1, side=None)
      self.assertEqual(drive(y, 0.8, 2.)[-1], by.SLOW_ACCEL)

  def test_pedal_held_as_the_signal_appears_ends_that_side(self):
    for pedal in ("gasPressed", "brakePressed"):
      for before in (None, "right"):
        y = BlinkerYield()
        drive(y, 0.2, 0.5, side=before, occupied=False)
        drive(y, 0.2, DT_MDL, v=22., **{pedal: True})
        self.assertEqual(set(drive(y, 0.2, 3., v=22.)), {0.2})

  def test_pedal_counts_while_another_input_fails_as_the_signal_appears(self):
    # Bundle review of 1.0.25, B1: the frame with the pedal failed a check, and the next one started the side anew.
    for pedal in ("gasPressed", "brakePressed"):
      for before in (None, "right"):  # the first signalled frame, and a straight switch of sides
        with self.subTest(pedal=pedal, before=before):
          y = BlinkerYield()
          drive(y, 0.2, 0.5, side=before, occupied=False)
          sm = scene(v=22., **{pedal: True})
          sm.ok = False
          y.update(sm, 0.2, DT_MDL, False)
          self.assertEqual(set(drive(y, 0.2, 3., v=22.)), {0.2})
          drive(y, 0.2, 0.1, side=None)
          self.assertEqual(drive(y, 0.2, 2., v=22.)[-1], by.SLOW_ACCEL)

  def test_a_failed_check_without_a_pedal_only_delays(self):
    for before in (None, "right"):
      with self.subTest(before=before):
        y = BlinkerYield()
        drive(y, 0.2, 0.5, side=before, occupied=False)
        sm = scene(v=22.)
        sm.ok = False
        self.assertEqual(y.update(sm, 0.2, DT_MDL, False), 0.2)
        self.assertEqual(drive(y, 0.2, 2., v=22.)[-1], by.SLOW_ACCEL)

  def test_a_pedal_ends_it_even_with_an_invalid_car_state(self):
    y = BlinkerYield()
    drive(y, 0.2, 1., v=22.)
    sm = scene(v=22., gasPressed=True)
    sm.ok, sm.valid = False, {"carState": False}
    y.update(sm, 0.2, DT_MDL, False)
    self.assertEqual(set(drive(y, 0.2, 3., v=22.)), {0.2})

  def test_invalid_car_state_does_not_change_the_side(self):
    y = BlinkerYield()
    drive(y, 0.2, 0.1, v=22., gasPressed=True)
    sm = scene(v=22., side=None)  # looks like the blinker went off, which would allow a new activation
    sm.ok, sm.valid = False, {"carState": False}
    y.update(sm, 0.2, DT_MDL, False)
    self.assertEqual(set(drive(y, 0.2, 3., v=22.)), {0.2})

  def test_waiting_while_disengaged_spends_nothing(self):
    y = BlinkerYield()
    drive(y, 0.8, 20., long=False)
    self.assertEqual(drive(y, 0.8, 2.)[-1], by.SLOW_ACCEL)

  def test_budget_holds_however_the_blind_spot_flickers(self):
    for lit, dark in ((1, 0), (1, 1), (1, 2), (18, 2), (3, 7)):
      with self.subTest(lit=lit, dark=dark):
        y = BlinkerYield()
        out = [y.update(scene(v=20., occupied=k % (lit + dark) < lit), 0.8, DT_MDL, False) for k in range(round(20 / DT_MDL))]
        self.assertLessEqual(sum(a < 0 for a in out) * DT_MDL, by.MAX_SLOW_TIME + 1.1)
        limited = [k for k, a in enumerate(out) if a < 0.8]
        self.assertLessEqual((limited[-1] - limited[0]) * DT_MDL, by.MAX_TIME + 2.7)

  def test_failing_input_checks_do_not_stretch_the_budget(self):
    y, out = BlinkerYield(), []
    for k in range(round(20 / DT_MDL)):
      sm = scene(v=20.)
      sm.ok = k % 2 == 0
      out.append(y.update(sm, 0.8, DT_MDL, False))
    self.assertLessEqual(sum(a < 0 for a in out) * DT_MDL, by.MAX_SLOW_TIME + 1.1)
    self.assertLessEqual(sum(a < 0.8 for a in out) * DT_MDL, by.MAX_TIME + 2.7)

  def test_switching_sides_shares_one_budget(self):
    y, out = BlinkerYield(), []
    for k in range(6):
      out += drive(y, 0.8, 3., v=20., side=("left", "right")[k % 2])
    self.assertLessEqual(sum(a < 0 for a in out) * DT_MDL, by.MAX_SLOW_TIME + 1.1)
    self.assertEqual(out[-1], 0.8)

  def test_higher_lever_minimum_is_respected(self):
    Params().put_bool(by.PARAM, True, block=True)
    Params().put("LaneChangeLeverMinKph", 50, block=True)
    self.assertEqual(set(drive(BlinkerYield.create(CP_LONG), 0.8, 2., v=49 / 3.6)), {0.8})

  def test_closed_loop_speed_loss_and_time_are_bounded(self):
    for v0 in (9.3, 10., 12., 20.):
      with self.subTest(v0=v0):
        y, v, a, speeds, slow = BlinkerYield(), v0, 0., [], 0
        for _ in range(round(15 / DT_MDL)):
          out = y.update(scene(v=v), 0., DT_MDL, False)
          a += (out - a) * DT_MDL / 0.3
          v += a * DT_MDL
          slow += out < 0
          speeds.append(v)
        self.assertLessEqual(v0 - min(speeds), 2.0)
        self.assertGreaterEqual(min(speeds), min(v0, LANE_CHANGE_SPEED_MIN))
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
    pm = MagicMock()
    sm['radarState'] = radar()
    p.publish(sm, pm)
    out.append((pm.send.call_args.args[1].longitudinalPlan.aTarget, float(p.output_a_target), p.output_should_stop))
  return out


class Meta:
  def __init__(self, model, meta):
    self.model, self.meta = model, meta

  def __getattr__(self, name):
    return getattr(self.model, name)


class TestPlanner(OpenpilotTestCase):
  def test_not_waiting_is_identical(self):
    self.assertEqual(planner_outputs(BlinkerYield(), occupied=False), planner_outputs(None))

  def test_waiting_changes_only_the_published_target(self):
    off, on = planner_outputs(None), planner_outputs(BlinkerYield())
    self.assertGreater(off[-1][0], 0.2)
    self.assertAlmostEqual(on[-1][0], by.SLOW_ACCEL)
    self.assertEqual([x[1:] for x in off], [x[1:] for x in on])
