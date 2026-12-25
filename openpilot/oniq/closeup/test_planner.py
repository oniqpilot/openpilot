"""The real planner with and without OniqCloseUp: off is None, on changes only what is published, and only while it creeps."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from opendbc.car.hyundai.values import CAR
from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.params import Params
from openpilot.oniq import start_button
from openpilot.oniq.closeup import control
from openpilot.oniq.closeup.control import CloseUp, Motion, View
from openpilot.selfdrive.controls.lib import longitudinal_planner
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.system.manager import process_config

DT = 0.05
CP = NS(openpilotLongitudinalControl=True, carFingerprint=CAR.HYUNDAI_IONIQ_9, longitudinalActuatorDelay=0.5, radarUnavailable=False)


def frame(k, v, gap, asked=0.0):
  """Rolling toward a standing car, or standing behind it; the driving model wants to stop here."""
  now = 10**9 + int(k * DT * 1e9)
  lead = NS(present=True, status=True, radar=True, radarTrackId=5, dRel=gap, yRel=0.0, vLead=0.0, vLeadK=0.0, vRel=-v, aLeadK=0.0, aLeadTau=1.5, modelProb=1.0)
  away = NS(present=False, status=False, radar=False, radarTrackId=-1, dRel=0.0, yRel=0.0,
            vLead=0.0, vLeadK=0.0, vRel=0.0, aLeadK=0.0, aLeadTau=1.5, modelProb=0.0)
  n = len(ModelConstants.LEAD_T_IDXS)
  model = NS(action=NS(desiredAcceleration=-0.3, shouldStop=v < 0.3), position=NS(x=[0.0]*33, y=[0.0]*33, t=ModelConstants.T_IDXS), velocity=NS(x=[v]*33),
             orientationRate=NS(z=[]), leadsV3=[NS(prob=0.99, x=[gap + 1.5]*n, v=[0.0]*n, a=[0.0]*n), NS(prob=0.0, x=[0.0]*n, v=[0.0]*n, a=[0.0]*n)])

  class SM(dict):
    valid = dict.fromkeys(control.INPUTS, True)
    logMonoTime = dict.fromkeys(control.INPUTS, now)

    def all_checks(self, services=None):
      return True
  cs = NS(vEgo=v, vEgoRaw=v, aEgo=0.0, vEgoCluster=v, vCruise=60.0, standstill=v < 0.01, gasPressed=False, brakePressed=False, steeringAngleDeg=0.0)
  state = LongCtrlState.pid if v > 0.3 else LongCtrlState.stopping
  return SM(carState=cs, carControl=NS(orientationNED=[], currentCurvature=0.0, actuators=NS(accel=asked)), modelV2=model,
            radarState=NS(leadOne=lead, leadTwo=away, mdMonoTime=now), vehicleParameters=NS(roll=0.0),
            controlsState=NS(forceDecel=False, longControlState=state), selfdriveState=NS(personality=log.LongitudinalPersonality.aggressive, enabled=True))


class TestPlanner(unittest.TestCase):
  def setUp(self):
    self.params = Params()
    self.params.put_bool(control.PARAM, False, block=True)
    self.addCleanup(self.params.remove, control.PARAM)

  def test_the_default_is_off(self):
    self.assertEqual(self.params.get_default_value(control.PARAM), False)

  def test_off_builds_nothing(self):
    self.assertIsNone(LongitudinalPlanner(CP).close_up)

  def test_on_without_a_camera_result_publishes_the_plan_unchanged(self):
    self.params.put_bool(control.PARAM, True, block=True)
    for view in (None, View(1.0, 1, True)):  # no watcher at all, and one whose newest result is too old
      with self.subTest(view=view), patch.object(control, 'view_reader', return_value=lambda view=view: view), \
           patch.object(control, 'motion_reader', return_value=lambda: None):
        off, on = LongitudinalPlanner(CP, init_v=1.0), LongitudinalPlanner(CP, init_v=1.0)
        off.close_up, gap = None, 8.0
        self.assertIsNotNone(on.close_up)
        for k in range(160):
          v = 1.0 if k < 40 else 0.0
          gap -= v * DT
          for planner in (off, on):
            planner.update(frame(k, v, gap))
          self.assertIsNone(on.close_up_plan)
          self.assertEqual((off.published_a_target, off.published_should_stop), (on.published_a_target, on.published_should_stop))

  def test_on_only_for_this_car_with_openpilot_longitudinal(self):
    self.params.put_bool(control.PARAM, True, block=True)
    with patch.object(control, 'view_reader', return_value=lambda: None), patch.object(control, 'motion_reader', return_value=lambda: None):
      self.assertIsNotNone(LongitudinalPlanner(CP).close_up)
      self.assertIsNone(CloseUp.create(NS(**{**vars(CP), 'openpilotLongitudinalControl': False})))
      self.assertIsNone(CloseUp.create(NS(**{**vars(CP), 'carFingerprint': CAR.HYUNDAI_IONIQ_5})))

  def test_only_the_published_request_changes_and_only_while_creeping(self):
    clock = [0]
    off, on = LongitudinalPlanner(CP, init_v=1.0), LongitudinalPlanner(CP, init_v=1.0)
    on.close_up = CloseUp(lambda: View(1 + clock[0] * DT - 0.3, clock[0] // 8, True), lambda: Motion(0.0, 1 + clock[0] * DT), clock=lambda: 1 + clock[0] * DT)
    crept, gap = 0, 8.0
    for k in range(160):
      clock[0] = k
      v = 1.0 if k < 40 else 0.0
      gap -= v * DT
      sm = frame(k, v, gap)
      off.update(sm)
      on.update(sm)
      self.assertEqual((off.output_a_target, off.output_should_stop, off.mpc.source), (on.output_a_target, on.output_should_stop, on.mpc.source))
      if on.close_up_plan is None:
        self.assertEqual((off.published_a_target, off.published_should_stop), (on.published_a_target, on.published_should_stop))
      else:
        crept += 1
        self.assertFalse(on.published_should_stop)
        self.assertGreater(on.published_a_target, off.published_a_target)
    self.assertGreater(crept, 10)

  def test_a_start_by_button_does_not_use_it_up(self):
    clock = [0]
    planner = LongitudinalPlanner(CP, init_v=1.0)
    planner.close_up = CloseUp(lambda: View(1 + clock[0]*DT - 0.3, clock[0]//8, True), lambda: Motion(0.0, 1 + clock[0]*DT), clock=lambda: 1 + clock[0]*DT)
    planner.start_button = NS(active=True, update=lambda *a: None)
    gap = 8.0
    for k in range(203):
      clock[0] = k
      v = 1.0 if k < 40 else 0.0
      gap -= v * DT
      planner.start_button.active = k < 200
      planner.update(frame(k, v, gap))
      if k < 200:
        self.assertIsNone(planner.close_up_plan)
    self.assertIsNotNone(planner.close_up_plan)

  def test_under_a_start_by_button_it_still_hears_openpilots_own_request(self):
    off, on = LongitudinalPlanner(CP, init_v=0.0), LongitudinalPlanner(CP, init_v=0.0)
    off.close_up, heard = None, []
    on.close_up = NS(update=lambda sm, dt, reset, fcw, own, busy: heard.append((own, busy)))
    on.start_button = NS(active=True, update=lambda *a: start_button.Plan(0.37, False))
    for k in range(3):
      sm = frame(k, 0.0, 5.0)
      off.update(sm)
      on.update(sm)
      self.assertEqual(heard[-1], (off.published_a_target, True))
      self.assertEqual(on.published_a_target, 0.37)

  def test_it_takes_over_while_openpilot_rolls_to_its_stop(self):
    clock = [0]
    off, on = LongitudinalPlanner(CP, init_v=1.0), LongitudinalPlanner(CP, init_v=1.0)
    on.close_up = CloseUp(lambda: View(1 + clock[0] * DT - 0.3, clock[0] // 8, True), lambda: Motion(0.0, 1 + clock[0] * DT), clock=lambda: 1 + clock[0] * DT)
    gap = 7.0
    for k in range(60):
      clock[0] = k
      v = 1.0 - 0.5*k*DT/3.0
      gap -= v * DT
      sm = frame(k, v, gap, asked=-0.7)  # what BrakeFeedback made of it
      off.update(sm)
      on.update(sm)
      self.assertEqual((off.output_a_target, off.output_should_stop), (on.output_a_target, on.output_should_stop))
      if on.close_up_plan is not None:
        break
    self.assertIsNotNone(on.close_up_plan)
    self.assertGreater(v, 0.5)
    self.assertFalse(on.published_should_stop)
    self.assertAlmostEqual(on.published_a_target, off.published_a_target, delta=control.JERK*DT + 1e-6)

  def test_it_takes_over_the_queue_brake_too(self):
    clock = [0]
    off, on = LongitudinalPlanner(CP, init_v=0.9), LongitudinalPlanner(CP, init_v=0.9)
    on.close_up = CloseUp(lambda: View(1 + clock[0] * DT - 0.3, clock[0] // 8, True), lambda: Motion(0.0, 1 + clock[0] * DT), clock=lambda: 1 + clock[0] * DT)
    gap = 5.2
    # At these speeds the real guard adds .02 at most, too little to tell; the rest of its way into the request is the planner's own.
    with patch.object(longitudinal_planner, 'queue_stop_guard', side_effect=lambda a_target, *_: a_target - 0.4):
      for k in range(60):
        clock[0] = k
        v = 0.9 - 0.3*k*DT
        gap -= v * DT
        sm = frame(k, v, gap)
        off.update(sm)
        on.update(sm)
        if on.close_up_plan is not None:
          break
    self.assertIsNotNone(on.close_up_plan)
    self.assertLess(off.queue_brake, -0.05)
    self.assertAlmostEqual(on.published_a_target, off.output_a_target + off.queue_brake, delta=control.JERK*DT + 1e-6)

  def commands(self, speed, own):
    """What LongControl sends from the frame on which openpilot, while closing up at that speed, wants own m/s^2. A cap on its request stands
    for whatever makes it brake; the model, the lead and the camera report nothing."""
    clock, cap, v, gap = [0], 0.0, 1.0, 7.0
    planner = LongitudinalPlanner(CP, init_v=1.0)
    planner.close_up = CloseUp(lambda: View(1 + clock[0]*DT - 0.3, clock[0]//8, True), lambda: Motion(0.0, 1 + clock[0]*DT),
                               clock=lambda: 1 + clock[0]*DT)
    planner.blinker_yield = NS(update=lambda sm, a_target, *_: min(a_target, cap))
    lc = LongControl(NS(openpilotLongitudinalControl=False, carFingerprint='', stopAccel=-2.0, longitudinalTuning=NS(kiBP=[0.0], kiV=[0.0])))

    def step():
      planner.update(frame(clock[0], v, gap))
      clock[0] += 1
      cs = NS(vEgo=v, vEgoRaw=v, aEgo=0.0, brakePressed=False, gasPressed=False, cruiseState=NS(standstill=False))
      return [lc.update(True, cs, planner.published_a_target, planner.published_should_stop, (-3.5, 2.0)) for _ in range(5)][-1]

    while planner.close_up_plan is None or v > speed:
      self.assertLess(clock[0], 100)
      before = step()
      v = max(speed, v - 0.17*DT)
      gap -= v * DT
    self.assertGreater(before, -0.6)
    sent, back = [], 0
    while back < 20:  # and until a second after the car, standing again, went back to openpilot
      cap = own if len(sent) < 3 else 0.0
      sent.append(step())
      v = max(0.0, v + own*DT)
      gap -= v * DT
      back += planner.close_up_plan is None
    self.assertTrue(planner.published_should_stop)
    return sent

  def test_openpilots_own_hard_brake_reaches_the_car_at_once_and_is_never_eased(self):
    for speed in (0.4, 0.28):  # above and below the speed at which openpilot asks for a stop
      for own in (-1.0, -2.0, -3.5):
        with self.subTest(speed=speed, own=own):
          sent = self.commands(speed, own)
          self.assertLessEqual(sent[0], own + 1e-6)
          self.assertEqual(sent, sorted(sent, reverse=True))

  def test_the_watcher_runs_only_with_the_setting(self):
    self.assertEqual(process_config.OBSERVERS['gapviewd'][1], control.PARAM)
    self.assertIn(control.SERVICE, SERVICE_LIST)
    self.assertIn(control.MOTION, SERVICE_LIST)
