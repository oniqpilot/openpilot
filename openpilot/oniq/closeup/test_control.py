"""Closing up behind a standing car, driven the way the planner drives it: one call per frame, the car follows the request."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from openpilot.oniq.closeup import control
from openpilot.oniq.closeup.control import CloseUp, View

DT = 0.05


class Drive:
  """Our car behind a lead, with a camera result every 0.4 s."""
  def __init__(self, gap=6.0, approach=3.0):
    self.t, self.v, self.a, self.x = 0.0, 0.0, 0.0, 0.0
    self.lead_x, self.lead_v, self.radar_error, self.camera_error = gap, 0.0, 0.0, -0.3
    self.empty, self.camera_on, self.view = True, True, None
    self.gas = self.brake = self.force_decel = self.reset = self.fcw = False
    self.radar, self.prob, self.model_accel = True, 0.99, -0.3
    self.close_up = CloseUp(lambda: self.view and View(self.t - self.view[0], *self.view[1:]))
    self.plans = []
    if approach:
      self.v = 1.0
      for _ in range(round(approach / DT)):
        self.lead_x += DT
        self.step(accel=0.0)
      self.v = 0.0

  @property
  def gap(self):
    return self.lead_x - self.x

  def step(self, accel=None):
    if self.camera_on and (self.view is None or self.t - self.view[0] >= 0.4):
      self.view = (self.t, 0 if self.view is None else self.view[1] + 1, self.empty)
    lead = NS(present=self.radar, radar=self.radar, dRel=self.gap + self.radar_error, vLead=self.lead_v)
    model = NS(action=NS(desiredAcceleration=self.model_accel),
               leadsV3=[NS(prob=self.prob, x=[self.gap + self.camera_error + control.RADAR_TO_CAMERA], v=[self.lead_v])])

    class SM(dict):
      valid = {'radarState': True}
    sm = SM(carState=NS(vEgo=self.v, gasPressed=self.gas, brakePressed=self.brake), controlsState=NS(forceDecel=self.force_decel),
            radarState=NS(leadOne=lead), modelV2=model)
    plan = self.close_up.update(sm, DT, self.reset, self.fcw)
    self.plans.append(plan)
    a = accel if accel is not None else 0.0 if plan is None else plan.accel
    self.v = max(0.0, self.v + a * DT) if plan is not None or accel is not None else 0.0
    self.x += self.v * DT
    self.lead_x += self.lead_v * DT
    self.t += DT
    return plan

  def run(self, seconds):
    return [self.step() for _ in range(round(seconds / DT))]

  def crawling(self):
    self.run(3.0)
    assert self.v > 0.3
    return self


class TestCloseUp(unittest.TestCase):
  def setUp(self):
    self.events = []
    patcher = patch.object(control.cloudlog, 'event', side_effect=lambda name, **k: self.events.append(k))
    patcher.start()
    self.addCleanup(patcher.stop)

  def why(self):
    return [e['why'] for e in self.events if e['state'] == 'end']

  def test_closes_up_to_three_metres_at_a_crawl(self):
    for gap in (4.5, 6.0, 10.0, 13.0):
      self.events.clear()
      d = Drive(gap)
      speeds = []
      for _ in range(round(32 / DT)):
        d.step()
        speeds.append(d.v)
      self.assertTrue(2.9 < d.gap < 3.4, (gap, d.gap))
      self.assertLess(max(speeds), 0.45)
      self.assertEqual(self.why(), ['arrived'])
      self.assertIsNone(d.plans[-1])

  def test_does_not_start(self):
    cases = {
      'someone in between': {'empty': False},
      'radar only sees it far away': {'lead_x': 20.0},
      'already close': {'lead_x': 3.6},
      'the car ahead rolls': {'lead_v': 0.3},
      'no radar': {'radar': False},
      'model does not see it': {'prob': 0.5},
      'model sees something 2 m nearer': {'camera_error': -2.0},
      'driver brakes': {'brake': True},
      'not engaged': {'reset': True},
      'driver does not respond': {'force_decel': True},
    }
    for name, change in cases.items():
      with self.subTest(name):
        d = Drive()
        for k, v in change.items():
          setattr(d, k, d.x + v if k == 'lead_x' else v)
        self.assertEqual(set(d.run(5.0)), {None})

  def test_does_not_start_without_a_camera_result(self):
    d = Drive()
    d.camera_on, d.view = False, None
    self.assertEqual(set(d.run(5.0)), {None})

  def test_one_old_result_is_not_three(self):
    d = Drive()
    d.close_up.read_view = lambda: View(0.1, 7, True)
    self.assertEqual(set(d.run(5.0)), {None})

  def test_engaging_at_rest_does_not_start_it(self):
    self.assertEqual(set(Drive(approach=0).run(8.0)), {None})

  def test_dangers_brake_firmly_and_stay_stopped(self):
    cases = {
      'camera sees something': {'empty': False},
      'radar nearer': {'radar_error': -0.6},
      'model nearer': {'camera_error': -2.0},
      'model brakes': {'model_accel': -2.0},
      'fcw': {'fcw': True},
    }
    for why, change in cases.items():
      with self.subTest(why):
        self.events.clear()
        d = Drive(8.0).crawling()
        for k, v in change.items():
          setattr(d, k, v)
        x = d.x
        plans = d.run(1.2)
        self.assertEqual(self.why(), [why])
        self.assertEqual(min(p.accel for p in plans if p), control.FIRM)
        self.assertEqual(d.v, 0.0)
        self.assertLess(d.x - x, 0.45)
        d.empty, d.radar_error, d.camera_error, d.model_accel, d.fcw = True, 0.0, -0.3, -0.3, False
        self.assertEqual(set(d.run(8.0)), {None})

  def test_a_lost_camera_result_or_lead_stops_it(self):
    for why, change in {'camera result missing': {'camera_on': False}, 'radar lost the car': {'radar': False}}.items():
      with self.subTest(why):
        self.events.clear()
        d = Drive(8.0).crawling()
        for k, v in change.items():
          setattr(d, k, v)
        d.run(3.0)
        self.assertEqual(self.why(), [why])
        self.assertEqual(d.v, 0.0)

  def test_pedals_and_disengaging_hand_back_on_the_same_frame(self):
    for change in ('gas', 'brake', 'reset', 'force_decel'):
      with self.subTest(change):
        d = Drive(8.0).crawling()
        setattr(d, change, True)
        self.assertIsNone(d.step())
        setattr(d, change, False)
        d.v = 0.0
        self.assertEqual(set(d.run(8.0)), {None})

  def test_openpilot_follows_a_car_that_leaves(self):
    d = Drive(8.0).crawling()
    d.lead_v = 0.6
    self.assertIsNone(d.step())
    self.assertEqual(self.why(), ['car ahead leaves'])

  def test_closes_up_again_when_the_car_ahead_rolled_on(self):
    d = Drive(6.0)
    d.run(15.0)
    d.lead_v = 1.0
    d.run(3.0)
    d.lead_v = 0.0
    d.run(20.0)
    self.assertEqual(self.why(), ['arrived', 'arrived'])
    self.assertTrue(2.9 < d.gap < 3.4, d.gap)

  def test_gives_up_when_the_car_does_not_move(self):
    d = Drive(6.0)
    for _ in range(round(8 / DT)):
      d.step(accel=0.0)
    self.assertEqual(self.why(), ['no progress'])
