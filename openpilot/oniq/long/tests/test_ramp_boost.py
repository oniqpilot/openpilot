"""Ramp boost gate (oniq/long/ramp_boost.py): built only with the param and openpilot long, off is the stock request,
on it only removes part of the boost (never below the model's request, never above the boosted one) on steep uphill."""
import math
from types import SimpleNamespace as NS

import numpy as np

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import ramp_boost as rb
from openpilot.oniq.long.ramp_boost import RampBoostGate, target_scale
from openpilot.oniq.long.tests.test_model_stop import CP_LONG, CP_STOCK, model_msg, radar, sm_of
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner

STEEP, FLAT = math.atan(0.17), 0.0


def with_pitch(sm, pitch):
  sm['carControl'] = NS(orientationNED=[] if pitch is None else [0.0, pitch, 0.0])
  return sm


def sm_at(pitch, v):
  return with_pitch({'carState': NS(vEgo=v)}, pitch)


class TestScale(OpenpilotTestCase):
  def test_grade_band(self):
    v = 20 * CV.KPH_TO_MS
    for grade, k in ((-0.17, 1.0), (0.0, 1.0), (0.04, 1.0), (0.06, 0.5), (0.08, 0.0), (0.2, 0.0)):
      self.assertAlmostEqual(target_scale(math.atan(grade), v), k, msg=str(grade))

  def test_speed_band(self):
    for kph, k in ((0.0, 0.0), (30.0, 0.0), (33.0, 0.5), (36.0, 1.0), (80.0, 1.0)):
      self.assertAlmostEqual(target_scale(STEEP, kph * CV.KPH_TO_MS), k, msg=str(kph))

  def test_unusable_inputs_keep_the_boost(self):
    for pitch, v in ((None, 5.0), (math.nan, 5.0), (math.inf, 5.0), (STEEP, math.nan)):
      self.assertEqual(target_scale(pitch, v), 1.0)


class TestGate(OpenpilotTestCase):
  def test_default_off_and_built_only_with_param_and_openpilot_long(self):
    self.assertIs(Params().get_default_value(rb.PARAM), False)
    self.assertIsNone(RampBoostGate.create(CP_LONG))
    self.assertIsNone(LongitudinalPlanner(CP_LONG).ramp_boost)
    Params().put_bool(rb.PARAM, True, block=True)
    self.assertIsInstance(RampBoostGate.create(CP_LONG), RampBoostGate)
    self.assertIsNone(RampBoostGate.create(CP_STOCK))

  def test_on_a_ramp_only_the_boost_is_removed(self):
    gate = RampBoostGate()
    for model, boosted in ((0.42, 0.75), (-0.5, -0.2), (0.0, 0.0)):
      self.assertAlmostEqual(gate.apply(sm_at(STEEP, 6.0), model, boosted, True), model)

  def test_flat_returns_the_boosted_value_unchanged(self):
    boosted = 0.1 + 0.2 + 0.3
    self.assertEqual(RampBoostGate().apply(sm_at(FLAT, 6.0), 0.1, boosted, False), boosted)
    self.assertEqual(RampBoostGate().apply(sm_at(None, 6.0), 0.1, boosted, False), boosted)

  def test_engaging_on_a_ramp_starts_faded(self):
    gate = RampBoostGate()
    for _ in range(20):
      gate.apply(sm_at(FLAT, 6.0), 0.4, 0.7, False)
    self.assertAlmostEqual(gate.apply(sm_at(STEEP, 6.0), 0.4, 0.7, True), 0.4)

  def test_grade_changes_and_dropouts_ease_instead_of_stepping(self):
    gate = RampBoostGate()
    gate.apply(sm_at(FLAT, 6.0), 0.4, 0.7, False)
    out = [gate.apply(sm_at(STEEP, 6.0), 0.4, 0.7, False) for _ in range(60)]
    out += [gate.apply(sm_at(None, 6.0), 0.4, 0.7, False) for _ in range(60)]
    self.assertLess(max(abs(np.diff([0.7] + out))), 0.3 * DT_MDL / rb.SMOOTHING + 1e-9)
    self.assertAlmostEqual(out[59], 0.4, places=2)
    self.assertAlmostEqual(out[-1], 0.7, places=2)


def outputs(gate, pitch, frames=60, a_model=0.4, v=5.0):
  p = LongitudinalPlanner(CP_LONG, init_v=v)
  p.ramp_boost = gate
  out = []
  for _ in range(frames):
    sm = with_pitch(sm_of(model_msg(None, v + 2.0, a_model), radar(), v), pitch)
    sm['selfdriveState'].personality = log.LongitudinalPersonality.aggressive
    p.update(sm)
    out.append(float(p.output_a_target))
  return out


class TestPlanner(OpenpilotTestCase):
  def test_flat_ground_is_identical_with_the_gate(self):
    self.assertEqual(outputs(RampBoostGate(), FLAT), outputs(None, FLAT))

  def test_steep_ramp_leaves_the_model_request(self):
    off, on = outputs(None, STEEP), outputs(RampBoostGate(), STEEP)
    self.assertGreater(off[-1], 0.6)
    self.assertAlmostEqual(on[-1], 0.4)
    self.assertGreaterEqual(min(o - n for o, n in zip(off, on, strict=True)), 0.0)
