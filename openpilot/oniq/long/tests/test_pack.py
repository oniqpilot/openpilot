"""LongPack in the planner: off builds nothing, on only ever lowers the plan, and what it publishes."""
import random
from types import SimpleNamespace

import numpy as np

from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import flags
from openpilot.oniq.long.carrot import NO_LIMIT_KPH
from openpilot.oniq.long.navi import NaviInput, from_oniq_navi
from openpilot.oniq.long.pack import A_CAP_MIN, LongPack, clu_ratio
from openpilot.oniq.long.replay import Sm
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS, LongitudinalPlanner
from openpilot.selfdrive.modeld.constants import ModelConstants

CP_LONG = SimpleNamespace(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.5)
CP_STOCK = SimpleNamespace(openpilotLongitudinalControl=False, longitudinalActuatorDelay=0.5)
CAMERA_50 = NaviInput(camera_kph=50., camera_distance=30.)


def straight_model(v=20.):
  t = np.array(ModelConstants.T_IDXS)
  zero = list(np.zeros_like(t))
  return SimpleNamespace(position=SimpleNamespace(x=list(v * t), y=zero, z=zero, t=list(t)),
                         velocity=SimpleNamespace(x=[v] * len(t)), orientationRate=SimpleNamespace(z=zero),
                         meta=SimpleNamespace(desire=0), roadEdgeStds=[0.5, 0.5])


def make_sm(v_ego=20., v_cluster=None):
  sm = Sm()
  cs = SimpleNamespace(vEgo=v_ego, aEgo=0., vEgoCluster=v_ego if v_cluster is None else v_cluster, vCruise=100.,
                       gasPressed=False, steeringAngleDeg=0., steeringTorque=0.)
  for name, msg in (("carState", cs), ("modelV2", straight_model(v_ego))):
    sm.data[name], sm.logMonoTime[name], sm.valid[name], sm.alive[name] = msg, 1_000_000_000, True, True
  return sm


def planner_stub(a_cruise=0.3):
  return SimpleNamespace(v_desired_filter=SimpleNamespace(x=20.), output_a_target=0.3, dt=DT_MDL, a_cruise=a_cruise)


def candidates(a_mpc=0.5, a_cruise=0.3, a_e2e=0.8):
  return [(a_mpc, LongitudinalPlanSource.lead0, False), (a_cruise, LongitudinalPlanSource.cruise, False),
          (a_e2e, LongitudinalPlanSource.e2e, False)]


def pack_with(bits, navi_input=None):
  return LongPack(flags.parse(bits), DT_MDL, publish=False, navi=(lambda sm: navi_input) if bits & flags.NAVI else None)


class TestLongPack(OpenpilotTestCase):
  def test_off_by_default_builds_nothing(self):
    self.assertIsNone(LongitudinalPlanner(CP_LONG).long_pack)
    Params().put(flags.PARAM, flags.VISION_CURVE)
    self.assertIsNone(LongitudinalPlanner(CP_STOCK).long_pack)  # never without openpilot longitudinal
    Params().put(flags.PARAM, flags.CRUISE_STEP_10)
    self.assertIsNone(LongitudinalPlanner(CP_LONG).long_pack)  # a cruise.py-only bit: nothing in the planner

  def test_on_with_the_param(self):
    Params().put(flags.PARAM, flags.VISION_CURVE | flags.ACCEL_PROFILE)
    pack = LongPack.create(CP_LONG, DT_MDL, publish=False)
    self.assertIsNotNone(pack)
    self.assertIsNotNone(pack.vision)
    self.assertIsNone(pack.navi)

  def test_camera_cap_adds_a_lower_candidate(self):
    pack = pack_with(flags.NAVI_CAMERA, CAMERA_50)
    out = pack.apply(planner_stub(), make_sm(), candidates(), v_cruise=100 / 3.6, reset_state=False)
    self.assertEqual(len(out), 4)
    a, source, stop = out[-1]
    self.assertEqual((source, stop), (LongitudinalPlanSource.cruise, False))
    self.assertTrue(A_CAP_MIN <= a < 0.3)
    self.assertEqual(pack.last["source"], "camera")
    self.assertAlmostEqual(pack.last["v_cap"], 52.5 / 3.6)

  def test_cap_above_cruise_or_reset_adds_nothing(self):
    c = candidates()
    pack = pack_with(flags.NAVI_CAMERA, NaviInput(camera_kph=120., camera_distance=30.))
    self.assertEqual(pack.apply(planner_stub(), make_sm(), c, v_cruise=100 / 3.6, reset_state=False), c)
    pack = pack_with(flags.NAVI_CAMERA, CAMERA_50)
    self.assertEqual(pack.apply(planner_stub(a_cruise=-0.1), make_sm(), c, v_cruise=100 / 3.6, reset_state=True), c)
    self.assertEqual(pack.a_cap, -0.1)  # tracks stock's cruise accel while it does not act

  def test_accel_ceiling(self):
    pack = pack_with(flags.ACCEL_PROFILE)
    out = pack.apply(planner_stub(), make_sm(v_ego=200 / 3.6), candidates(1.5, 1.2, 1.9), v_cruise=60., reset_state=False)
    for a, _, _ in out:
      self.assertAlmostEqual(a, 0.8)

  def test_only_ever_lowers(self):
    rng = random.Random(0)
    for bits in (flags.ACCEL_PROFILE | flags.NAVI_CAMERA, flags.NAVI_BUMP_SCHOOL, flags.PLANNER):
      for _ in range(300):
        inp = NaviInput(camera_kph=rng.choice([None, 30., 60., 110.]), camera_distance=rng.uniform(0, 800),
                        bump_distance=rng.choice([None, rng.uniform(0, 200)]), school_zone=rng.random() < 0.1)
        c = candidates(*(rng.uniform(-3.5, 2.0) for _ in range(3)))
        out = pack_with(bits, inp).apply(planner_stub(), make_sm(v_ego=rng.uniform(0, 40)), c,
                                         v_cruise=rng.uniform(5, 40), reset_state=rng.random() < 0.2)
        self.assertLessEqual(min(a for a, _, _ in out), min(a for a, _, _ in c) + 1e-12)
        self.assertFalse(any(stop for _, _, stop in out[3:]))

  def test_cluster_ratio_scales_navi_targets(self):
    self.assertEqual(clu_ratio(2., 2.2), 1.0)
    self.assertAlmostEqual(clu_ratio(20., 21.), 20 / 21)
    pack = pack_with(flags.NAVI_CAMERA, NaviInput(camera_kph=50., camera_distance=10.))
    pack.apply(planner_stub(), make_sm(v_ego=20., v_cluster=21.), candidates(), v_cruise=30., reset_state=False)
    self.assertAlmostEqual(pack.last["caps"]["camera"], 52.5 * 20 / 21)

  def test_vision_straight_road_no_cap(self):
    pack = pack_with(flags.VISION_CURVE)
    c = candidates()
    self.assertEqual(pack.apply(planner_stub(), make_sm(), c, v_cruise=30., reset_state=False), c)
    self.assertEqual(pack.last["caps"]["vision"], NO_LIMIT_KPH)

  def test_no_limit_is_not_scaled_by_the_cluster_ratio(self):
    # r1: 250 (no limit) x 20/21 published 238.1, a speed limit that does not exist
    sent = []
    pack = pack_with(flags.VISION_CURVE | flags.NAVI_CAMERA, None)
    pack.pm = SimpleNamespace(send=lambda service, msg: sent.append(msg))
    sm = make_sm(v_ego=20., v_cluster=21.)
    sm.all_checks = lambda names=None: True
    c = candidates()
    self.assertEqual(pack.apply(planner_stub(), sm, c, v_cruise=30., reset_state=False), c)
    self.assertEqual(pack.last["caps"], {"vision": NO_LIMIT_KPH, "navi": NO_LIMIT_KPH})
    self.assertEqual((sent[0].oniqLongPlan.visionKph, sent[0].oniqLongPlan.naviKph), (NO_LIMIT_KPH, NO_LIMIT_KPH))

  def test_release_is_jerk_limited(self):
    """r1: a cap that disappears or rises above the cruise speed took its candidate away at once (-1.2 -> +0.3 in one
    frame). The plan now rises no faster than get_cruise_accel's own limit and the candidate goes once it is not lowest."""
    j_max_step = max(J_CRUISE_VALS) * DT_MDL + 1e-9
    for release in (None, NaviInput(camera_kph=120., camera_distance=10.)):
      navi = {"inp": NaviInput(camera_kph=30., camera_distance=10.)}
      pack = LongPack(flags.parse(flags.NAVI_CAMERA), DT_MDL, publish=False, navi=lambda sm, navi=navi: navi["inp"])
      planner, sm, v_cruise = planner_stub(), make_sm(), 100 / 3.6
      plan = []
      for i in range(160):
        if i == 60:
          navi["inp"] = release
        out = pack.apply(planner, sm, candidates(), v_cruise, reset_state=False)
        plan.append(min(a for a, _, _ in out))
      self.assertAlmostEqual(plan[59], A_CAP_MIN)
      steps = np.diff(plan[59:])
      self.assertLessEqual(steps.max(), j_max_step, release)
      self.assertEqual(plan[-1], 0.3)  # released: stock's lowest candidate again
      self.assertEqual(len(out), 3)
      self.assertIsNone(pack.last["a_cap"])
      released_at = 60 + int(np.argmax(np.array(plan[60:]) >= 0.3))
      self.assertGreater(released_at, 60 + 10)  # (0.3 + 1.2) / 0.08 per frame at most: no early drop

  def test_release_ramps_up_from_the_cap_when_cruise_is_below_the_speed(self):
    # r2: releasing toward the cruise speed held A_CAP_MIN while the car (72 km/h) was above the cruise speed (60 km/h);
    # the release must rise from the cap's last output to stock's lowest candidate (here cruise at -0.5)
    navi = {"inp": NaviInput(camera_kph=30., camera_distance=10.)}
    pack = LongPack(flags.parse(flags.NAVI_CAMERA), DT_MDL, publish=False, navi=lambda sm: navi["inp"])
    planner, v_cruise = planner_stub(a_cruise=-0.5), 60 / 3.6
    c = candidates(a_mpc=0.5, a_cruise=-0.5, a_e2e=0.2)
    for _ in range(60):
      pack.apply(planner, make_sm(), c, v_cruise, reset_state=False)
    self.assertAlmostEqual(pack.a_cap, A_CAP_MIN)
    navi["inp"] = None
    plan = []
    for _ in range(40):
      plan.append(min(a for a, _, _ in pack.apply(planner, make_sm(), c, v_cruise, reset_state=False)))
    j_step = np.interp(20., J_CRUISE_BP, J_CRUISE_VALS) * DT_MDL
    np.testing.assert_allclose(np.diff([A_CAP_MIN] + plan[:15]), j_step)  # rising at the rise limit, every frame
    self.assertEqual(plan[-1], -0.5)
    self.assertIsNone(pack.last["a_cap"])

  def test_reset_drops_a_releasing_cap(self):
    navi = {"inp": NaviInput(camera_kph=30., camera_distance=10.)}
    pack = LongPack(flags.parse(flags.NAVI_CAMERA), DT_MDL, publish=False, navi=lambda sm: navi["inp"])
    for _ in range(60):
      pack.apply(planner_stub(), make_sm(), candidates(), 100 / 3.6, reset_state=False)
    navi["inp"] = None
    pack.apply(planner_stub(), make_sm(), candidates(), 100 / 3.6, reset_state=False)
    self.assertEqual(pack.last["source"], "release")
    c = candidates()
    self.assertEqual(pack.apply(planner_stub(), make_sm(), c, 100 / 3.6, reset_state=True), c)  # stock resets the plan
    self.assertEqual(pack.apply(planner_stub(), make_sm(), c, 100 / 3.6, reset_state=False), c)

  def test_publish_fills_the_message(self):
    sent = []
    pack = pack_with(flags.NAVI_CAMERA | flags.ACCEL_PROFILE, CAMERA_50)
    pack.pm = SimpleNamespace(send=lambda service, msg: sent.append((service, msg)))
    sm = make_sm()
    sm.all_checks = lambda names=None: True
    pack.apply(planner_stub(), sm, candidates(), v_cruise=100 / 3.6, reset_state=False)
    service, msg = sent[0]
    p = msg.oniqLongPlan
    self.assertEqual(service, "oniqLongPlan")
    self.assertEqual((p.version, p.enabled, p.capActive, p.capSource), (1, True, True, "camera"))
    self.assertEqual((p.features, p.drivingMode), (flags.NAVI_CAMERA | flags.ACCEL_PROFILE, 3))
    self.assertEqual(p.naviSource, "camera")
    self.assertAlmostEqual(p.naviKph, 52.5, places=4)
    self.assertGreater(p.aMax, 0)
    self.assertEqual(p.visionKph, 0.)

  def test_stock_messages_all_bits(self):
    """Stock v1.0 carState / modelV2 (not stubs, not fork logs): every planner bit reads only fields stock has."""
    import openpilot.cereal.messaging as messaging
    cs = messaging.new_message('carState').carState
    cs.vEgo, cs.vEgoCluster, cs.aEgo, cs.vCruise = 20., 20.6, 0., 100.
    model = messaging.new_message('modelV2').modelV2
    t = [float(x) for x in ModelConstants.T_IDXS]
    model.position.x, model.position.y, model.position.z, model.position.t = [20. * x for x in t], [0.] * len(t), [0.] * len(t), t
    model.velocity.x = [20.] * len(t)
    model.orientationRate.z = [0.1] * len(t)  # a curve: the vision cap acts
    sm = make_sm()
    sm.data['carState'], sm.data['modelV2'] = cs, model
    pack = pack_with(flags.PLANNER | (4 << flags.MODE_SHIFT), CAMERA_50)
    out = pack.apply(planner_stub(), sm, candidates(), v_cruise=100 / 3.6, reset_state=False)
    self.assertEqual(len(out), 4)
    self.assertLess(pack.last["caps"]["vision"], NO_LIMIT_KPH)

  def test_live_construction_with_navi(self):
    """The real PubMaster and SubMaster(['oniqNavi']) build, and no oniqNavi publisher means no navi cap."""
    Params().put(flags.PARAM, flags.NAVI_CAMERA | flags.VISION_CURVE)
    pack = LongPack.create(CP_LONG, DT_MDL)
    self.assertIsNotNone(pack.pm)
    self.assertIsNotNone(pack.navi_sm)
    sm = make_sm()
    sm.all_checks = lambda names=None: True
    c = candidates()
    self.assertEqual(pack.apply(planner_stub(), sm, c, v_cruise=100 / 3.6, reset_state=False), c)
    self.assertEqual(pack.last["caps"]["navi"], NO_LIMIT_KPH)


class TestOniqNaviMapper(OpenpilotTestCase):
  def test_draft_fields(self):
    def spot(**kw):
      return SimpleNamespace(**({"valid": True} | kw))
    msg = SimpleNamespace(camera=spot(distance=120., kph=60), bump=spot(distance=40., kph=0), guidance=spot(state=1),
                          curve=spot(distance=300., curvature=0.01, refKph=55., roadAllowed=True))
    inp = from_oniq_navi(msg)
    self.assertEqual((inp.camera_kph, inp.camera_distance, inp.bump_distance), (60., 120., 40.))
    self.assertEqual((inp.curve.ref_kph, inp.curve.route_active, inp.curve.is_ramp), (55., True, False))
    self.assertEqual(from_oniq_navi(SimpleNamespace(camera=spot(distance=5., kph=0))).camera_kph, None)
    self.assertIsNone(from_oniq_navi(SimpleNamespace(camera=SimpleNamespace(valid=False))).camera_distance)

  def test_renamed_field_is_no_cap(self):
    msg = SimpleNamespace(camera=SimpleNamespace(valid=True, dist=120., limit=60))  # not the draft's names
    self.assertEqual(from_oniq_navi(msg), NaviInput())
