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


REAL_0F_33 = [  # (reset, last plan, vEgo, (present, radar, dRel, vLead, vRel), lowest stock candidate)
  (True, -0.3822, 8.122, (True, True, 29.85, -0.074, -8.2), -0.9613),  # 1130
  (True, -0.2853, 8.116, (True, True, 29.45, -0.018, -8.14), -0.9483),  # 1131
  (True, -0.0787, 8.127, (True, True, 29.0, 0.016, -8.1), -0.9135),  # 1132
  (True, 0.1197, 8.148, (True, True, 28.6, 0.087, -8.04), -0.9065),  # 1133
  (True, 0.3643, 8.183, (True, True, 28.2, 0.098, -8.05), -0.898),  # 1134
  (True, 0.4469, 8.212, (True, True, 27.75, 0.103, -8.08), -0.9644),  # 1135
  (True, 0.5808, 8.251, (True, True, 27.35, 0.092, -8.12), -1.0034),  # 1136
  (True, 0.6105, 8.284, (True, True, 27.0, 0.081, -8.17), -1.0898),  # 1137
  (True, 0.6069, 8.314, (True, True, 26.5, 0.064, -8.22), -1.177),  # 1138
  (True, 0.6124, 8.346, (True, True, 26.1, 0.104, -8.21), -1.2389),  # 1139
  (True, 0.4925, 8.362, (True, True, 25.7, 0.076, -8.27), -1.3408),  # 1140
  (True, 0.3255, 8.366, (True, True, 25.3, -0.028, -8.39), -1.4633),  # 1141
  (True, 0.2335, 8.37, (True, True, 24.85, -0.084, -8.45), -1.5664),  # 1142
  (True, 0.1206, 8.368, (True, True, 24.45, -0.11, -8.48), -1.6462),  # 1143
  (False, -1.6462, 8.366, (True, True, 24.0, -0.132, -8.5), -0.9195),  # 1144
  (False, -0.9195, 8.366, (True, True, 23.6, -0.174, -8.54), -1.6659),  # 1145
  (False, -1.6659, 8.357, (True, True, 23.1, -0.194, -8.56), -1.4117),  # 1146
  (False, -1.4117, 8.35, (True, True, 22.7, -0.193, -8.55), -1.7565),  # 1147
  (False, -1.7565, 8.332, (True, True, 22.35, -0.17, -8.52), -1.6802),  # 1148
  (False, -1.6802, 8.297, (True, True, 21.95, -0.168, -8.5), -1.8532),  # 1149
  (False, -1.8532, 8.235, (True, True, 21.5, -0.173, -8.47), -1.8474),  # 1150
  (False, -1.8474, 8.166, (True, True, 21.1, -0.255, -8.49), -1.9436),  # 1151
  (False, -1.9436, 8.085, (True, True, 20.65, -0.284, -8.45), -1.9674),  # 1152
  (False, -1.9674, 8.006, (True, True, 20.2, -0.345, -8.43), -2.0285),  # 1153
  (False, -2.0285, 7.913, (True, True, 19.8, -0.374, -8.38), -2.0565),  # 1154
  (False, -2.0565, 7.814, (True, True, 18.9, -0.387, -8.3), -2.1115),  # 1155
  (False, -2.1115, 7.722, (True, True, 19.0, -0.396, -8.21), -2.1098),  # 1156
  (True, -1.8062, 7.63, (True, True, 18.55, -0.468, -8.19), -2.5118),  # 1157
  (True, -1.5655, 7.567, (True, True, 18.2, -0.41, -8.04), -2.5075),  # 1158
  (True, -1.503, 7.499, (True, True, 17.8, -0.333, -7.9), -2.5445),  # 1159
  (True, -1.4075, 7.433, (True, True, 17.35, -0.271, -7.77), -2.579),  # 1160
]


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
    self.assertLess(out[-1][0], min(a for a, _, _ in STOCK))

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

  def test_starts_from_the_stock_plan_and_is_jerk_limited(self):
    e = EarlyLeadDecel()
    vals = []
    lowest = min(a for a, _, _ in STOCK)  # stock still accelerating toward the set speed
    for _ in range(80):
      out = e.apply(planner_stub(0.6), sm_of(lead(120., v_ego=14.)), STOCK, False)
      if e.holding:
        vals.append(out[-1][0])
    self.assertAlmostEqual(vals[0], lowest - ed.EASE_JERK * DT_MDL)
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

  def test_reset_frames_do_not_count_toward_persistence(self):
    e = EarlyLeadDecel()
    l0 = lead(100.)
    for _ in range(int(ed.PERSIST / DT_MDL) + 5):
      e.apply(planner_stub(), sm_of(l0), STOCK, True)
    for _ in range(int(ed.PERSIST / DT_MDL) - 1):
      self.assertEqual(e.apply(planner_stub(), sm_of(l0), STOCK, False), STOCK)  # engaged again: not steady yet
    self.assertGreater(len(steady(e, l0, frames=3)), len(STOCK))

  def test_a_deep_last_plan_is_not_carried_over(self):
    # Review repro (D1): the plan computed while longitudinal was off (gas override) is -2.5, stock now wants -0.3 and the
    # goal is about -0.2. It must not start from -2.5 (or below A_FLOOR) and release at cruise jerk.
    stock = [(-0.3, LongitudinalPlanSource.lead0, False), (0.6, LongitudinalPlanSource.cruise, False),
             (1.0, LongitudinalPlanSource.e2e, False)]
    l0 = lead(d=60., v_lead=8., v_ego=12.)
    goal = ed.target(60., 8., 4., 1.45)
    assert goal is not None and goal > -0.3
    e = EarlyLeadDecel()
    for _ in range(12):
      e.apply(planner_stub(-2.5), sm_of(l0, 12.), stock, True)
    for _ in range(40):
      # Keep the previous request deep through the first eligible frame to test seeding independently of reset.
      out = e.apply(planner_stub(-2.5), sm_of(l0, 12.), stock, False)
      plan = min(a for a, _, _ in out)
      self.assertAlmostEqual(plan, -0.3)  # stock's, which is already lower than the goal
      if e.holding:
        self.assertGreaterEqual(e.a, goal - 1e-9)

  def test_does_not_stay_below_the_goal_while_stock_is_lower(self):
    # A cut-in: stock brakes harder than the goal while the candidate is at the floor, then relaxes. The candidate must
    # not be left deep (and win) once stock relaxes.
    e = EarlyLeadDecel()
    steady(e, lead(30., v_ego=14.), frames=80)
    self.assertAlmostEqual(e.a, ed.A_FLOOR)
    hard = [(-1.6, LongitudinalPlanSource.lead0, False), (0.6, LongitudinalPlanSource.cruise, False)]
    l1 = lead(34., v_lead=10., v_ego=14.)  # the same lead (no jump) now pulling away: a lighter goal
    goal = ed.target(34., 10., 4., 1.45)
    assert goal is not None and goal > ed.A_FLOOR + 0.2
    e.apply(planner_stub(-1.6), sm_of(l1), hard, False)
    self.assertGreaterEqual(e.a, goal - 1e-9)
    light = [(-0.2, LongitudinalPlanSource.lead0, False), (0.6, LongitudinalPlanSource.cruise, False)]
    out = e.apply(planner_stub(-1.6), sm_of(l1), light, False)
    self.assertGreaterEqual(min(a for a, _, _ in out), goal - 1e-9)  # the goal at most, not the old floor

  def test_real_gas_release_0f_seg33(self):
    # 12-18 route 0f seg 33 frames 1130-1160 (the review's D1 case): the driver releases the gas at frame 1144 closing on
    # a stopped car at 24 m; the plan computed while overridden was -1.65 and stock wanted -0.92. Recorded radar lead,
    # vEgo, reset flag and the lowest stock candidate of the real planner; personality aggressive.
    e = EarlyLeadDecel()
    for reset, plan, v, (present, radar, d, v_lead, v_rel), low in REAL_0F_33:
      l0 = NS(present=present, radar=radar, dRel=d, vLead=v_lead, vRel=v_rel)
      sm = sm_of(lead(), v)
      sm['radarState'] = NS(leadOne=l0, leadTwo=lead(status=False))
      sm['selfdriveState'].personality = log.LongitudinalPersonality.aggressive
      stock = [(low, LongitudinalPlanSource.lead0, False)]
      out = e.apply(planner_stub(plan), sm, stock, reset)
      self.assertAlmostEqual(min(a for a, _, _ in out), low)  # stock is lower than the early candidate throughout
      if e.holding:
        self.assertGreaterEqual(e.a, ed.A_FLOOR - 1e-9)

  def test_reset_drops_it(self):
    e = EarlyLeadDecel()
    steady(e, lead(100.))
    self.assertEqual(e.apply(planner_stub(), sm_of(lead(100.)), STOCK, True), STOCK)
    self.assertFalse(e.holding)
    self.assertEqual(e.seen, 0.)
    self.assertTrue(math.isnan(e.last_d))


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
