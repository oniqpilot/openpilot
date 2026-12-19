"""Early lead decel (oniq/long/early_decel.py): built only with the param and openpilot long, acts only on a steady
radar lead, only ever adds a lower candidate, moves without steps, and in closed loop through the stock planner brakes
earlier and lighter without a smaller gap."""
import math
from types import SimpleNamespace as NS

import numpy as np

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import early_decel as ed
from openpilot.oniq.long.early_decel import EarlyLeadDecel
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS, LongitudinalPlanner
from openpilot.selfdrive.modeld.constants import ModelConstants

CP_LONG = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5)
CP_STOCK = NS(openpilotLongitudinalControl=False, longitudinalActuatorDelay=0.5)
STANDARD = log.LongitudinalPersonality.standard


def lead(d=100., v_lead=0., v_ego=14., radar=True, status=True, a=0.):
  """A radarState lead with the 1.0 schema's field names only (LeadData has `present`, no `status`)."""
  return NS(present=status, dRel=d, vLead=v_lead, vRel=v_lead - v_ego, aLeadK=a, aLeadTau=1.5,
            modelProb=0.99 if status else 0., radar=radar, yRel=0.)


def sm_of(lead0, v_ego=14., a_ego=0.):
  n = len(ModelConstants.LEAD_T_IDXS)
  model = NS(action=NS(desiredAcceleration=10., shouldStop=False), position=NS(x=[], t=[]), velocity=NS(x=[]),
             orientationRate=NS(z=[]), leadsV3=[NS(prob=0.99 if lead0.present else 0., a=[lead0.aLeadK] * n), NS(prob=0., a=[0.] * n)])

  class Sm(dict):
    valid = alive = dict.fromkeys(('carState', 'modelV2', 'radarState'), True)
    logMonoTime = {'carState': 0, 'modelV2': 0}

    def all_checks(self, *a):
      return True
  return Sm({'carState': NS(vEgo=v_ego, aEgo=a_ego, vCruise=70., standstill=v_ego < 0.01, vEgoCluster=v_ego),
             'selfdriveState': NS(personality=STANDARD, enabled=True, experimentalMode=False),
             'controlsState': NS(forceDecel=False, longControlState=LongCtrlState.pid),
             'modelV2': model, 'radarState': NS(leadOne=lead0, leadTwo=lead(status=False)), 'vehicleParameters': NS(roll=0.)})


def planner_stub(a=0.0):
  return NS(dt=DT_MDL, output_a_target=a)


STOCK = [(0.4, LongitudinalPlanSource.lead0, False), (0.6, LongitudinalPlanSource.cruise, False),
         (1.0, LongitudinalPlanSource.e2e, False)]


def steady(e, lead0, frames=None, v_ego=14., plan=0.0):
  out = None
  for _ in range(frames or int(ed.PERSIST / DT_MDL) + 2):
    out = e.apply(planner_stub(plan), sm_of(lead0, v_ego), STOCK, False)
  return out


class TestCreate(OpenpilotTestCase):
  def test_default_on(self):
    self.assertEqual(Params().get_default_value(ed.PARAM), True)

  def test_built_only_with_the_param_and_openpilot_long(self):
    Params().put_bool(ed.PARAM, True)
    self.assertIsInstance(EarlyLeadDecel.create(CP_LONG), EarlyLeadDecel)
    self.assertIsNone(EarlyLeadDecel.create(CP_STOCK))
    Params().put_bool(ed.PARAM, False)
    self.assertIsNone(EarlyLeadDecel.create(CP_LONG))
    self.assertIsNone(LongitudinalPlanner(CP_LONG).early_decel)


class TestTarget(OpenpilotTestCase):
  def test_constant_decel_to_the_hand_over(self):
    follow = 1.45
    room = 100. - ed.STOP_DISTANCE - ed.HANDOFF_GAP
    stopped = ed.target(100., 0., 12., follow)
    assert stopped is not None
    self.assertAlmostEqual(stopped, -(12. ** 2 - ed.HANDOFF_CLOSING ** 2) / (2 * room))
    room = 80. - (ed.STOP_DISTANCE + follow * 5.) - ed.HANDOFF_GAP
    moving = ed.target(80., 5., 8., follow)
    assert moving is not None
    self.assertAlmostEqual(moving, -(8. ** 2 - ed.HANDOFF_CLOSING ** 2) / (2 * room))

  def test_does_not_act(self):
    self.assertIsNone(ed.target(100., 0., ed.HANDOFF_CLOSING, 1.45))  # closing slowly: stock finishes
    self.assertIsNone(ed.target(ed.MAX_DISTANCE + 1., 0., 14., 1.45))  # too far
    self.assertIsNone(ed.target(140., 10., 3., 1.45))  # too early: room / closing > ACT_TIME
    self.assertIsNone(ed.target(10., 0., 5., 1.45))  # inside the target gap: stock's

  def test_floor(self):
    self.assertEqual(ed.target(30., 0., 14., 1.45), ed.A_FLOOR)


class TestApply(OpenpilotTestCase):
  def test_acts_only_on_a_steady_radar_lead(self):
    e = EarlyLeadDecel()
    self.assertEqual(e.apply(planner_stub(), sm_of(lead(100.)), STOCK, False), STOCK)  # not steady yet
    self.assertGreater(len(steady(e, lead(100.))), len(STOCK))
    e = EarlyLeadDecel()
    self.assertEqual(steady(e, lead(100., radar=False), frames=100), STOCK)  # vision only: stock's
    e = EarlyLeadDecel()
    self.assertEqual(steady(e, lead(100., status=False), frames=100), STOCK)
    for bad in (math.nan, math.inf):
      e = EarlyLeadDecel()
      self.assertEqual(steady(e, lead(bad), frames=100), STOCK)

  def test_reads_a_real_radar_state_message(self):
    import openpilot.cereal.messaging as messaging
    msg = messaging.new_message('radarState')
    l0 = msg.radarState.leadOne
    l0.present, l0.radar, l0.dRel, l0.vLead, l0.vRel = True, True, 100., 0., -14.
    reader = msg.as_reader().radarState
    sm = sm_of(lead(100.))
    sm['radarState'] = reader
    e = EarlyLeadDecel()
    for _ in range(int(ed.PERSIST / DT_MDL) + 2):
      out = e.apply(planner_stub(), sm, STOCK, False)
    self.assertTrue(e.holding)
    self.assertLess(out[-1][0], 0.0)

  def test_a_new_lead_restarts_the_persistence(self):
    e = EarlyLeadDecel()
    steady(e, lead(100.))
    self.assertTrue(e.holding)
    out = e.apply(planner_stub(), sm_of(lead(100. - ed.JUMP - 1.)), STOCK, False)  # a jump: another object
    self.assertFalse(e.last['steady'])
    self.assertTrue(len(out) == len(STOCK) or out[-1][0] < min(a for a, _, _ in STOCK))  # releasing, never a step

  def test_only_adds_a_lower_candidate_that_never_stops(self):
    rng = np.random.default_rng(0)
    for _ in range(300):
      e = EarlyLeadDecel()
      stock = [(float(rng.uniform(-3, 2)), LongitudinalPlanSource.lead0, bool(rng.integers(2))),
               (float(rng.uniform(-1, 2)), LongitudinalPlanSource.cruise, False)]
      l0 = lead(float(rng.uniform(5, 200)), float(rng.uniform(0, 20)), float(rng.uniform(0, 30)), radar=bool(rng.integers(2)))
      for _ in range(int(rng.integers(1, 40))):
        out = e.apply(planner_stub(float(rng.uniform(-2, 2))), sm_of(l0, float(rng.uniform(0, 30))), stock, bool(rng.integers(5) == 0))
        self.assertEqual(out[:len(stock)], stock)
        self.assertTrue(all(not stop for _, _, stop in out[len(stock):]))

  def test_starts_from_the_last_plan_and_is_jerk_limited(self):
    e = EarlyLeadDecel()
    vals = []
    plan = 0.6  # stock still accelerating toward the set speed
    for _ in range(80):
      out = e.apply(planner_stub(plan), sm_of(lead(120., v_ego=14.)), STOCK, False)
      if e.holding:
        vals.append(out[-1][0])
    self.assertAlmostEqual(vals[0], plan - ed.EASE_JERK * DT_MDL)
    steps = np.diff(vals)
    self.assertTrue(np.all(steps >= -ed.EASE_JERK * DT_MDL - 1e-9))
    self.assertTrue(np.all(steps[np.array(vals[1:]) < 0] >= -max(ed.APPLY_JERK, ed.EASE_JERK) * DT_MDL - 1e-9))
    expected = ed.target(120., 0., 14., 1.45)
    assert expected is not None
    self.assertAlmostEqual(vals[-1], expected, delta=0.05)  # settled on the target

  def test_release_is_jerk_limited_and_drops_without_a_step(self):
    e = EarlyLeadDecel()
    steady(e, lead(60., v_ego=10.), frames=80, v_ego=10.)
    a0 = e.a
    j = float(np.interp(10., J_CRUISE_BP, J_CRUISE_VALS))
    out = e.apply(planner_stub(), sm_of(lead(status=False), 10.), STOCK, False)  # lead gone
    self.assertAlmostEqual(out[-1][0], a0 + j * DT_MDL)
    n = 0
    while e.holding:
      out = e.apply(planner_stub(), sm_of(lead(status=False), 10.), STOCK, False)
      n += 1
      self.assertLess(n, 200)
    self.assertGreaterEqual(e.a, min(a for a, _, _ in STOCK))  # dropped only once not below every other candidate

  def test_reset_drops_it(self):
    e = EarlyLeadDecel()
    steady(e, lead(100.))
    self.assertEqual(e.apply(planner_stub(), sm_of(lead(100.)), STOCK, True), STOCK)
    self.assertFalse(e.holding)


def drive(early: bool, d0=150., v0=50 / 3.6, v_lead=0., T=40.):
  """Closed loop through the stock planner (long MPC) and a lagged car, radar lead ahead."""
  p = LongitudinalPlanner(CP_LONG, init_v=v0)
  p.long_pack = None
  p.early_decel = EarlyLeadDecel() if early else None
  x, v, a, xl = 0., v0, 0., d0
  q = [0.] * 5
  gaps, accs = [], []
  for _ in range(int(T / DT_MDL)):
    l0 = lead(xl - x, v_lead, v)
    sm = sm_of(l0, v, a)
    sm['carState'].vCruise = v0 * 3.6 + 10
    p.update(sm)
    q.append(float(p.output_a_target))
    a += (q.pop(0) - a) * DT_MDL / 0.25
    v = max(0., v + a * DT_MDL)
    x += v * DT_MDL
    xl += v_lead * DT_MDL
    gaps.append(xl - x)
    accs.append(a)
  return min(gaps), -min(accs)


class TestClosedLoop(OpenpilotTestCase):
  def test_stopped_car_far_ahead_brakes_earlier_and_lighter(self):
    for d0, v0, v_lead in ((150., 50 / 3.6, 0.), (120., 40 / 3.6, 0.), (150., 60 / 3.6, 20 / 3.6)):
      with self.subTest(d0=d0, v0=v0, v_lead=v_lead):
        gap_off, peak_off = drive(False, d0, v0, v_lead)
        gap_on, peak_on = drive(True, d0, v0, v_lead)
        self.assertGreaterEqual(gap_on, gap_off - 0.01)
        self.assertLess(peak_on, peak_off - 0.3)
