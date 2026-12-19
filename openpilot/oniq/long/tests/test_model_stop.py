"""Smooth model stop (oniq/long/model_stop.py): built only with the param and openpilot long, stands down on any lead or
FCW, only lowers before the taper, never lets the request stop past the target + BOUND, falls back one way, and in closed
loop through the stock planner checks stop position and peak braking."""
import math
from types import SimpleNamespace as NS

import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import model_stop as ms
from openpilot.oniq.long.model_stop import SmoothModelStop
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.cereal import log

CP_LONG = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5)
CP_STOCK = NS(openpilotLongitudinalControl=False, longitudinalActuatorDelay=0.5)
T = np.array(ModelConstants.T_IDXS)


def plan_to(d: float | None, v: float, low_bias: float = 0.0):
  """A model plan that stops evenly at d ahead from v (or cruises when d is None or the stop is past the horizon).
  low_bias: the plan's speed reads this much low (the recorded plan reads low near rest)."""
  if d is None or v <= 0.0:
    vs, xs = np.full_like(T, max(v, 0.0)), max(v, 0.0) * T
  else:
    a = v * v / (2.0 * max(d, 0.05))
    vs = np.maximum(v - a * T, 0.0)
    xs = np.where(T < v / a, v * T - 0.5 * a * T * T, d)
  return [float(x) for x in xs], [float(x) for x in np.maximum(vs - low_bias, 0.0)]


def radar(lead_one=False, lead_two=False, radar_lead=True):
  msg = messaging.new_message('radarState')
  for ld, on in ((msg.radarState.leadOne, lead_one), (msg.radarState.leadTwo, lead_two)):
    ld.present, ld.radar = on, radar_lead and on
    ld.dRel, ld.vLead, ld.modelProb = (30., 0., 0.99) if on else (0., 0., 0.)
  return msg.as_reader().radarState


def model_msg(d, v, a_e2e=0.0, low_bias=0.0):
  msg = messaging.new_message('modelV2')
  m = msg.modelV2
  xs, vs = plan_to(d, v, low_bias)
  m.position.x, m.position.t, m.velocity.x = xs, [float(t) for t in T], vs
  m.position.y = m.position.z = m.velocity.y = m.velocity.z = [0.] * len(T)
  m.orientationRate.z = [0.] * len(T)
  m.action.desiredAcceleration, m.action.shouldStop = float(a_e2e), False
  n = len(ModelConstants.LEAD_T_IDXS)
  leads = m.init('leadsV3', 2)
  for ld in leads:
    ld.prob = 0.
    ld.x = ld.y = ld.v = ld.a = ld.xStd = ld.yStd = ld.vStd = ld.aStd = [0.] * n
  return msg.as_reader().modelV2


def sm_of(model, rad, v_ego, a_ego=0.):
  class Sm(dict):
    valid = alive = dict.fromkeys(('carState', 'modelV2', 'radarState'), True)
    logMonoTime = {'carState': 0, 'modelV2': 0}

    def all_checks(self, *a):
      return True
  return Sm({'carState': NS(vEgo=v_ego, aEgo=a_ego, vCruise=60., standstill=v_ego < 0.01, vEgoCluster=v_ego),
             'selfdriveState': NS(personality=log.LongitudinalPersonality.standard, enabled=True, experimentalMode=False),
             'controlsState': NS(forceDecel=False, longControlState=LongCtrlState.pid),
             'modelV2': model, 'radarState': rad, 'vehicleParameters': NS(roll=0.)})


def planner_stub(a=0.0, fcw=False):
  return NS(dt=DT_MDL, output_a_target=a, fcw=fcw)


def stock(a_e2e):
  return [(1.0, LongitudinalPlanSource.lead0, False), (0.5, LongitudinalPlanSource.cruise, False),
          (a_e2e, LongitudinalPlanSource.e2e, False)]


def open_loop(m, d0, v0, a_req, frames, lead_at=None, fcw_at=None):
  """Feeds a car that keeps v0 decelerating at a_req along a plan to the stop d0 ahead; returns per-frame outputs."""
  x, v, outs = 0.0, v0, []
  for k in range(frames):
    rad = radar(lead_one=lead_at is not None and k >= lead_at)
    sm = sm_of(model_msg(d0 - x, v, a_req), rad, v)
    outs.append(m.apply(planner_stub(a_req, fcw=fcw_at is not None and k >= fcw_at), sm, stock(a_req), False))
    v = max(0.0, v + a_req * DT_MDL)
    x += v * DT_MDL
  return outs


class TestCreate(OpenpilotTestCase):
  def test_default_off(self):
    self.assertIs(Params().get_default_value(ms.PARAM), False)

  def test_built_only_with_the_param_and_openpilot_long(self):
    Params().put_bool(ms.PARAM, True)
    self.assertIsInstance(SmoothModelStop.create(CP_LONG), SmoothModelStop)
    self.assertIsNone(SmoothModelStop.create(CP_STOCK))
    Params().put_bool(ms.PARAM, False)
    self.assertIsNone(SmoothModelStop.create(CP_LONG))
    self.assertIsNone(LongitudinalPlanner(CP_LONG).model_stop)


class TestPlan(OpenpilotTestCase):
  def test_stop_distance(self):
    xs, vs = plan_to(30., 10.)
    distance = ms.model_stop_distance(xs, vs)
    assert distance is not None
    self.assertAlmostEqual(distance, 30. - 0.3 ** 2 / (2 * 10. ** 2 / 60.), delta=0.6)
    self.assertIsNone(ms.model_stop_distance(*plan_to(None, 10.)))
    self.assertIsNone(ms.model_stop_distance([0., math.nan], [10., 0.]))
    self.assertEqual(ms.model_stop_distance([0., 1.], [0.1, 0.]), 0.0)

  def test_taper_reaches_the_distance(self):
    for v in (0.5, 1.0, 2.0):
      for d in (1.0, 2.0, 4.0):
        g = ms.taper_gain(v, d)
        if g is None:
          self.assertGreater(ms.taper_distance(v, ms.G_MAX), d)
        elif g > ms.G_MIN:
          self.assertAlmostEqual(ms.taper_distance(v, g), d, delta=1e-3)


class TestStandDown(OpenpilotTestCase):
  def test_any_lead_or_fcw_keeps_stock(self):
    for kw in ({'lead_at': 0}, {'fcw_at': 0}):
      with self.subTest(**kw):
        outs = open_loop(SmoothModelStop(), 40., 10., -1.0, 60, **kw)
        self.assertTrue(all(o == stock(-1.0) for o in outs))

  def test_vision_only_and_second_lead_count(self):
    for rad in (radar(lead_one=True, radar_lead=False), radar(lead_two=True)):
      m = SmoothModelStop()
      for _ in range(30):
        out = m.apply(planner_stub(-1.0), sm_of(model_msg(40., 10., -1.0), rad, 10.), stock(-1.0), False)
      self.assertEqual(out, stock(-1.0))

  def test_lead_mid_stop_is_one_way(self):
    m = SmoothModelStop()
    outs = open_loop(m, 40., 10., -1.0, 40, lead_at=20)
    self.assertNotEqual(outs[19], stock(-1.0))
    self.assertTrue(all(o == stock(-1.0) for o in outs[20:]))
    self.assertTrue(m.stock)
    out = m.apply(planner_stub(-1.0), sm_of(model_msg(30., 8., -1.0), radar(), 8.), stock(-1.0), False)  # lead gone
    self.assertEqual(out, stock(-1.0))  # still stock for this stop
    m.apply(planner_stub(0.), sm_of(model_msg(None, 8.), radar(), 8.), stock(0.), False)  # stop no longer planned
    self.assertFalse(m.stock)  # the next stop is acted on

  def test_target_jumping_closer_is_one_way(self):
    m = SmoothModelStop()
    for i in range(20):
      m.apply(planner_stub(-0.5), sm_of(model_msg(50. - i * 0.5, 10., -0.5), radar(), 10.), stock(-0.5), False)
    self.assertEqual(m.phase, "early")
    for i in range(6):
      out = m.apply(planner_stub(-0.5), sm_of(model_msg(40. - i * 0.5 - 5., 10., -0.5), radar(), 10.), stock(-0.5), False)
    self.assertEqual(out, stock(-0.5))
    self.assertEqual(m.reason, "target_jump")

  def test_bad_input_and_reset(self):
    m = SmoothModelStop()
    open_loop(m, 40., 10., -0.5, 20)
    self.assertEqual(m.apply(planner_stub(), sm_of(model_msg(40., 10.), radar(), math.nan), stock(-0.5), False), stock(-0.5))
    open_loop(m, 40., 10., -0.5, 20)
    self.assertEqual(m.apply(planner_stub(), sm_of(model_msg(40., 10.), radar(), 10.), stock(-0.5), True), stock(-0.5))
    self.assertIsNone(m.target)


class TestShape(OpenpilotTestCase):
  def test_lead_fcw_and_invalid_frames_cancel_an_active_request_immediately(self):
    for v, d in ((8., 25.), (1., 2.)):
      for event in ("lead", "lead2", "fcw", "invalid", "standstill", "resume"):
        with self.subTest(v=v, event=event):
          m = SmoothModelStop()
          for i in range(10):
            sm = sm_of(model_msg(d - i * v * DT_MDL, v), radar(), v)
            shaped = m.apply(planner_stub(-0.9), sm, stock(-0.9), False)
          self.assertNotEqual(shaped, stock(-0.9))
          sm = sm_of(model_msg(d, v), radar(event == "lead", event == "lead2"), 0. if event == "standstill" else v)
          if event == "invalid":
            sm.all_checks = lambda *_: False
          raw = stock(0.2 if event == "resume" else -0.1)
          self.assertIs(m.apply(planner_stub(-0.9, event == "fcw"), sm, raw, False), raw)
          self.assertIsNone(m.a)

  def test_taper_preserves_stop_flags_and_other_candidates(self):
    m = SmoothModelStop()
    raw = stock(-1.0)
    raw[2] = (-1.0, LongitudinalPlanSource.e2e, True)
    for i in range(12):
      shaped = m.apply(planner_stub(-1.), sm_of(model_msg(2. - i * DT_MDL, 1.), radar(), 1.), raw, False)
    self.assertEqual(shaped[:2], raw[:2])
    self.assertEqual(shaped[2][1:], raw[2][1:])
    self.assertGreater(shaped[2][0], raw[2][0])
    self.assertLessEqual(shaped[2][0], raw[2][0] + ms.MAX_RELIEF)

  def test_taper_continues_through_stop_request_then_unwinds(self):
    m = SmoothModelStop()
    # Establish a latched target, then replay the last PID frames from 0f segment 35.
    open_loop(m, 2., 1., -0.45, 12)
    last = -0.394
    for v, request, stop in ((0.31, -0.492, False), (0.30, -0.451, False), (0.28, -0.413, True)):
      sm = sm_of(model_msg(0.5, v), radar(), v)
      raw = stock(request)
      raw[0] = (1., LongitudinalPlanSource.lead0, stop)
      shaped = m.apply(planner_stub(last), sm, raw, False)
      self.assertEqual(shaped[:2], raw[:2])
      self.assertEqual(shaped[2][1:], raw[2][1:])
      self.assertGreater(shaped[2][0], request + 0.10)
      self.assertLessEqual(abs(shaped[2][0] - last), ms.RELEASE_JERK * DT_MDL + 1e-9)
      last = shaped[2][0]

    sm['controlsState'].longControlState = LongCtrlState.stopping
    for _ in range(5):
      shaped = m.apply(planner_stub(last), sm, raw, False)
      self.assertAlmostEqual(shaped[2][0], max(request, last - ms.APPLY_JERK * DT_MDL))
      last = shaped[2][0]
    self.assertEqual(shaped, raw)

  def test_no_new_taper_below_stop_speed(self):
    m = SmoothModelStop()
    sm = sm_of(model_msg(1., 0.29), radar(), 0.29)
    raw = stock(-0.45)
    for _ in range(20):
      self.assertIs(m.apply(planner_stub(-0.45), sm, raw, False), raw)
    self.assertIsNone(m.target)

  def test_early_part_only_adds_a_lower_candidate(self):
    rng = np.random.default_rng(1)
    for _ in range(100):
      m = SmoothModelStop()
      d, v = float(rng.uniform(5, 60)), float(rng.uniform(2.5, 20))
      for _ in range(int(rng.integers(5, 40))):
        a = float(rng.uniform(-2.5, 1.0))
        out = m.apply(planner_stub(float(rng.uniform(-2, 1))), sm_of(model_msg(d, v, a), radar(), v), stock(a), False)
        self.assertEqual(out[:3], stock(a))
        self.assertTrue(all(not stop for _, _, stop in out[3:]))

  def test_early_part_is_jerk_limited_from_the_last_plan(self):
    m = SmoothModelStop()
    vals = []
    plan = 0.4
    x, v = 0.0, 12.
    for _ in range(60):
      out = m.apply(planner_stub(plan), sm_of(model_msg(50. - x, v, -0.1), radar(), v), stock(-0.1), False)
      if len(out) > 3:
        vals.append(out[-1][0])
      x += v * DT_MDL
    self.assertLessEqual(m.extra, ms.MAX_EXTRA + 1e-9)
    self.assertAlmostEqual(vals[0], plan - ms.APPLY_JERK * DT_MDL)
    self.assertTrue(np.all(np.abs(np.diff(vals)) <= max(ms.APPLY_JERK, ms.RELEASE_JERK) * DT_MDL + 1e-9))

  def test_taper_never_lighter_than_the_bound(self):
    rng = np.random.default_rng(2)
    checked = 0
    for _ in range(200):
      m = SmoothModelStop()
      d, v = float(rng.uniform(0.5, 8)), float(rng.uniform(0.6, ms.V_TAPER))
      m.apply(planner_stub(-1.), sm_of(model_msg(d + 10., 6.), radar(), 6.), stock(-1.), False)  # an episode with a target
      for _ in range(int(ms.PERSIST / DT_MDL) + 1):
        out = m.apply(planner_stub(-1.), sm_of(model_msg(d, v, -1.), radar(), v), stock(-1.), False)
      if m.phase != "taper":
        continue
      checked += 1
      assert m.target is not None
      remaining = m.target - m.odo
      self.assertLessEqual(out[2][0], -v * v / (2. * max(remaining + ms.DISTANCE_MARGIN, 0.05)) + 1e-9)

    self.assertGreater(checked, 100)

  def test_e2e_asking_much_more_falls_back(self):
    m = SmoothModelStop()
    x, v = 0.0, 1.2
    for _ in range(int(ms.PERSIST / DT_MDL) + 3):
      m.apply(planner_stub(-0.6), sm_of(model_msg(6. - x, v, -0.6), radar(), v), stock(-0.6), False)
      x += v * DT_MDL
    self.assertEqual(m.phase, "taper")
    assert m.a is not None and m.e2e_start is not None
    a_new = min(m.e2e_start, m.a) - ms.JUMP - 0.1
    out = m.apply(planner_stub(-0.6), sm_of(model_msg(6. - x, v, a_new), radar(), v), stock(a_new), False)
    self.assertEqual(out, stock(a_new))
    self.assertEqual(m.reason, "e2e_more")


def stock_e2e(v, d, started):
  """Synthetic late braking, capped near the recorded peak and easing to about -0.4 at 0.3 m/s."""
  need = v * v / (2. * max(d, 0.01))
  started = started or need >= 1.5
  return (-min(1.85, 0.18 + 0.72 * v, need) if started else -0.1), started


def drive(on: bool, d0=80., v0=40 / 3.6, low_bias=0.15, noise=0.0, seed=0, T_end=40.):
  """Closed loop through the stock planner and a lagged car toward a stop line d0 ahead with no lead. The model plans an
  even stop at the line (once it is inside the plan's 10 s), its speed reading low_bias low below 1.5 m/s like the
  recorded plan; its desiredAcceleration is stock_e2e. Returns (stop position - line, peak decel, request at 0.3 m/s)."""
  rng = np.random.default_rng(seed)
  p = LongitudinalPlanner(CP_LONG, init_v=v0)
  p.long_pack = p.early_decel = None
  p.model_stop = SmoothModelStop() if on else None
  x, v, a = 0.0, v0, 0.0
  q = [0.] * 5
  rad = radar()
  peak, a_03, started = 0.0, None, False
  for _ in range(int(T_end / DT_MDL)):
    d = d0 - x
    a_e2e, started = stock_e2e(v, d, started)
    sm = sm_of(model_msg(d + noise * rng.standard_normal(), v, a_e2e, low_bias if v < 1.5 else 0.), rad, v, a)
    if a_03 is None and v < 0.3:
      a_03 = float(p.output_a_target)
    p.update(sm)
    q.append(float(p.output_a_target))
    a += (q.pop(0) - a) * DT_MDL / 0.25
    v = max(0., v + a * DT_MDL)
    x += v * DT_MDL
    peak = max(peak, -a)
    if v < 0.01 and a < 0:
      break
  assert v < 0.01 and a_03 is not None
  return x - d0, peak, a_03


class TestClosedLoop(OpenpilotTestCase):
  def test_stop_position_and_braking_with_a_late_model_plan(self):
    for d0, v0 in ((80., 40 / 3.6), (100., 50 / 3.6), (50., 30 / 3.6)):
      with self.subTest(d0=d0, v0=v0):
        err_off, peak_off, end_off = drive(False, d0, v0)
        err_on, peak_on, end_on = drive(True, d0, v0)
        self.assertLessEqual(abs(err_on), ms.BOUND)
        self.assertLessEqual(abs(err_on - err_off), 0.05)
        # The model can start braking before the first persistent stop plan. Compare within
        # one planner tick of jerk at the speed crossing, where the two trajectories differ.
        self.assertLessEqual(peak_on, peak_off + 0.01)
        self.assertGreaterEqual(end_on, end_off - ms.RELEASE_JERK * DT_MDL)

  def test_strong_low_speed_plan_eases_before_handoff(self):
    # A persistent stop with enough distance. Exercise the taper through the real MPC/min selection.
    plans = []
    for enabled in (False, True):
      v, x, a = 1.35, 0., -0.7
      p = LongitudinalPlanner(CP_LONG, init_v=v, init_a=a)
      p.model_stop = SmoothModelStop() if enabled else None
      queue = [a] * 5
      for _ in range(80):
        p.update(sm_of(model_msg(1.65 - x, v, -0.8), radar(), v, a))
        queue.append(float(p.output_a_target))
        a += (queue.pop(0) - a) * DT_MDL / 0.25
        v += a * DT_MDL
        x += v * DT_MDL
        if v <= ms.V_STOP:
          break
      self.assertLessEqual(v, ms.V_STOP)
      self.assertLess(x, 1.65)
      plans.append((x, float(p.output_a_target)))
    self.assertGreater(plans[1][1], plans[0][1] + 0.1)
    self.assertLessEqual(plans[1][0] - plans[0][0], ms.BOUND)

  def test_noisy_plan_stays_within_the_bound(self):
    for seed in range(5):
      err, _, _ = drive(True, 80., 40 / 3.6, noise=0.5, seed=seed)
      self.assertLessEqual(err, ms.BOUND)
