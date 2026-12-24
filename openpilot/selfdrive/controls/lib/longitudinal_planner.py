#!/usr/bin/env python3
import math

import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalMpc, LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N, get_accel_from_plan, should_stop
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.long.pack import LongPack  # oniq
from openpilot.oniq.long.stop_params import stop_feature_enabled
from openpilot.oniq.long.early_decel import EarlyLeadDecel  # oniq
from openpilot.oniq.long.road_speed_limit import RoadSpeedLimit  # oniq
from openpilot.oniq.long.speed_camera import SpeedCameraSlowdown  # oniq
from openpilot.oniq.long.model_stop import SmoothModelStop  # oniq
from openpilot.oniq.long.ramp_boost import RampBoostGate  # oniq
from openpilot.oniq.long.blinker_yield import BlinkerYield  # oniq
from openpilot.oniq.closeup.control import CloseUp  # oniq
from openpilot.oniq.start_button import Plan, StartButton  # oniq
from openpilot.oniq.garage.speed import GarageSpeed  # oniq
from openpilot.oniq.alley.speed import AlleySpeed  # oniq

J_CRUISE_VALS = [1.6, 1.2, 0.8, 0.6]
J_CRUISE_BP = [0., 10.0, 25., 40.]
A_CRUISE_MIN = -0.5
A_FORCE_DECEL_MIN = -1.2  # unresponsive driver, soft disable
CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]
QUEUE_STOP_DISTANCE = 3.25
QUEUE_SPEED = 5.0  # m/s, narrow low-speed queue scope
QUEUE_MAX_RANGE = 4.5
QUEUE_SAME_MODEL_LAG_NS = 20_000_000
QUEUE_CREEP_RANGE = 4.3
QUEUE_CREEP_SPEED = 1.0  # m/s
QUEUE_OPENING = 0.25  # m
QUEUE_TRACK_RANGE_TOLERANCE = 0.20  # m from the extrapolated range
QUEUE_TRACK_SPEED_TOLERANCE = 0.35  # m/s
QUEUE_LEAD_CONFIRM_NS = 250_000_000
QUEUE_RADAR_MAX_AGE_NS = 150_000_000
QUEUE_BRAKE_LIMIT = -1.8  # m/s²
QUEUE_BRAKE_APPLY_JERK = 1.5  # m/s³
QUEUE_BRAKE_RELEASE_JERK = 1.0
QUEUE_HEADWAY = 0.65  # seconds of room above the stopped gap
QUEUE_HEADWAY_RESPONSE = 1.5  # seconds to reduce the speed to fit that room


def stationary_queue_lead(lead):
  return abs(lead.vLead) <= 0.3 and lead.vRel <= 0.1


def queue_stop_guard(a_target, v_ego, lead, delay):
  """Add braking for short headway and adapt CarrotPilot's stop guard to a moving lead."""
  if not 0.1 < v_ego < QUEUE_SPEED or lead.dRel > QUEUE_MAX_RANGE:
    return a_target
  spare_gap = lead.dRel - QUEUE_STOP_DISTANCE
  target_speed = max(0.0, spare_gap) / QUEUE_HEADWAY
  headway_brake = 0.0
  if v_ego > target_speed and lead.vRel <= 0.3:
    headway_brake = (target_speed - v_ego) / QUEUE_HEADWAY_RESPONSE

  predicted_lead_speed = max(0.0, lead.vLead + min(0.0, lead.aLeadK) * delay)
  closing = max(0.0, v_ego - predicted_lead_speed)
  stop_room = max(spare_gap - closing * delay, 0.2)
  stop_brake = -closing ** 2 / (2.0 * stop_room)

  brake = min(headway_brake, stop_brake)
  return min(a_target, max(QUEUE_BRAKE_LIMIT, brake)) if brake < 0.0 else a_target


def get_cruise_accel(v_cruise, v_ego, a_cruise_prev, a_target_prev, dt, a_min=A_CRUISE_MIN):
  target_accel = np.clip(v_cruise - v_ego, a_min, ACCEL_MAX)
  j_cruise = np.interp(v_ego, J_CRUISE_BP, J_CRUISE_VALS)
  target_accel = float(np.clip(target_accel, min(a_cruise_prev, a_target_prev) - j_cruise * dt, a_cruise_prev + j_cruise * dt))

  return target_accel


class LongitudinalPlanner:
  close_up_plan = None  # oniq: this frame's close-up request, None while openpilot's own is published
  start_plan = None  # oniq: the same for a start by button

  def __init__(self, CP, init_v=0.0, init_a=0.0, dt=DT_MDL, live=None):
    self.CP = CP
    self.live = live  # oniq: settings followed while driving (openpilot/oniq/long/live.py); None reads them once, here
    self.settings = settings = None if live is None else live.values  # this frame's
    self.mpc = LongitudinalMpc(dt=dt)
    self.closer_stop = CP.openpilotLongitudinalControl and (stop_feature_enabled("CloserLeadStop") if settings is None else settings["CloserLeadStop"])
    # The guard only adds braking behind a close lead, so it does not depend on CloserLeadStop.
    self.queue_stop = CP.openpilotLongitudinalControl and getattr(CP, 'carFingerprint', None) == HYUNDAI.HYUNDAI_IONIQ_9
    self.queue_track = -1
    self.queue_since = 0
    self.queue_radar_time = 0
    self.queue_brake = 0.0
    self.queue_previous_lead = (0.0, 0.0, 0.0)
    self.queue_hold_range = None
    self.queue_released_range = None
    self.fcw = False
    self.dt = dt
    self.accel_boost = AccelBoost()
    self.ramp_boost = RampBoostGate.create(CP)  # oniq: None unless OniqRampBoostGate (default off) and openpilot longitudinal
    self.curve_speed = CurveSpeed(dt)
    self.long_pack = LongPack.create(CP, dt)  # oniq: None unless OniqLongPack is set and openpilot longitudinal
    self.early_decel = EarlyLeadDecel.create(CP, settings=settings)  # oniq: None unless EarlyLeadDecel (default on) and openpilot longitudinal
    self.road_speed_limit = RoadSpeedLimit.create(CP, settings=settings)  # oniq
    self.camera = SpeedCameraSlowdown.create(CP, settings=settings)  # oniq
    self.garage = GarageSpeed.create(CP, settings)  # oniq: None outside plannerd, and unless Ioniq 9 and openpilot longitudinal
    self.alley = AlleySpeed.create(CP, settings)  # oniq: the same
    self.model_stop = SmoothModelStop.create(CP, settings=settings)  # oniq: None unless SmoothModelStop (default off) and openpilot longitudinal

    self.blinker_yield = BlinkerYield.create(CP)  # oniq: None unless OniqBlinkerYield (default off) and openpilot longitudinal
    self.yield_a_target = None
    self.close_up = CloseUp.create(CP)  # oniq: None unless OniqCloseUp, Ioniq 9 and openpilot longitudinal
    self.start_button = StartButton.create(CP)  # oniq: None unless OniqStartButton (default off), Ioniq 9 and openpilot longitudinal

    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.a_cruise = init_a
    self.output_a_target = init_a
    self.output_should_stop = False

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)

  def follow_settings(self):
    """Take this frame's settings. Each feature turns itself on or off without a step in the plan."""
    if self.live is None:
      return
    settings = self.settings = self.live.values
    if self.road_speed_limit is not None:
      self.road_speed_limit.enabled = settings["FollowRoadSpeedLimit"]
      self.road_speed_limit.offset_kph = settings["SpeedLimitOffsetKph"]
    if self.model_stop is not None:
      self.model_stop.enabled = settings["SmoothModelStop"]
    if self.camera is not None:
      self.camera.enabled = settings["SpeedCameraSlowdown"]
    if self.garage is not None:
      self.garage.enabled = settings["OniqGarageSpeed"]
    if self.alley is not None:
      self.alley.enabled = settings["OniqAlleySpeed"]
    if self.early_decel is not None:
      self.early_decel.enabled = settings["EarlyLeadDecel"]

  def follow_closer_stop(self, reset_state, standstill):
    """CloserLeadStop has no release of its own, so a change waits until it is neither shaping nor holding a stop."""
    if self.settings is None or not self.CP.openpilotLongitudinalControl:
      return
    enabled = self.settings["CloserLeadStop"]
    acting = self.mpc.stop_offset > 0.0 or self.queue_brake != 0.0 or self.queue_hold_range is not None
    if enabled == self.closer_stop or (not reset_state and (standstill or acting)):
      return
    self.closer_stop = enabled  # the queue guard does not depend on it

  def update_queue_lead(self, sm, enabled):
    if not enabled:
      self.queue_track = -1
      self.queue_released_range = None
      return False

    lead = sm['radarState'].leadOne
    now, radar_time = sm.logMonoTime['modelV2'], sm.logMonoTime['radarState']
    # radard can publish a few ms after the model it consumed, before plannerd polls.
    same_cycle = sm['radarState'].mdMonoTime == now and 0 < radar_time - now <= QUEUE_SAME_MODEL_LAG_NS
    if (not sm.valid['radarState'] or not lead.present or not lead.radar or lead.radarTrackId < 0
        or not (same_cycle or 0 <= now - radar_time <= QUEUE_RADAR_MAX_AGE_NS)
        or not all(map(math.isfinite, (lead.dRel, lead.vLead, lead.aLeadK, lead.vRel)))
        or lead.dRel <= 0):
      self.queue_track = -1
      self.queue_released_range = None
      return False
    elapsed = radar_time - self.queue_radar_time
    same_lead = self.queue_track == lead.radarTrackId
    if not same_lead and self.queue_track >= 0:
      prev_range, prev_speed, prev_relative_speed = self.queue_previous_lead
      predicted_range = prev_range + prev_relative_speed * elapsed * 1e-9
      same_lead = (max(prev_range, lead.dRel) <= QUEUE_MAX_RANGE
                   and abs(lead.dRel - predicted_range) <= QUEUE_TRACK_RANGE_TOLERANCE
                   and abs(lead.vLead - prev_speed) <= QUEUE_TRACK_SPEED_TOLERANCE)
    if not same_lead or not 0 <= elapsed <= QUEUE_RADAR_MAX_AGE_NS:
      self.queue_since = radar_time
      self.queue_released_range = None
    self.queue_track = lead.radarTrackId
    self.queue_radar_time = radar_time
    self.queue_previous_lead = (lead.dRel, lead.vLead, lead.vRel)
    return radar_time - self.queue_since >= QUEUE_LEAD_CONFIRM_NS

  def queue_hold(self, confirmed, lead, v_ego, extend_stop):
    # After release, require a closing approach before adding braking for this lead again.
    if confirmed and self.queue_released_range is not None:
      self.queue_released_range = max(self.queue_released_range, lead.dRel)
      if v_ego > 0.1 and lead.vRel < -0.1 and lead.dRel <= self.queue_released_range - QUEUE_OPENING:
        self.queue_released_range = None

    # Never start a stop ramp at speed. Keep an existing ramp through a creep
    # rebound until the same radar target opens a gap beyond range jitter.
    if not confirmed or not 0.0 <= v_ego <= QUEUE_CREEP_SPEED:
      self.queue_hold_range = None
    elif self.queue_hold_range is not None:
      self.queue_hold_range = min(self.queue_hold_range, lead.dRel)
      if lead.dRel >= self.queue_hold_range + QUEUE_OPENING:
        self.queue_hold_range = None
        self.queue_released_range = lead.dRel
    elif (self.queue_released_range is None and lead.dRel <= QUEUE_CREEP_RANGE
          and extend_stop and v_ego > 0.0 and lead.vRel < 0.0 and stationary_queue_lead(lead)):
      self.queue_hold_range = lead.dRel
    return self.queue_hold_range is not None

  def update(self, sm):
    self.follow_settings()  # oniq
    v_ego = sm['carState'].vEgo
    personality = sm['selfdriveState'].personality
    v_cruise_kph = min(sm['carState'].vCruise, V_CRUISE_MAX)
    if self.road_speed_limit is not None:
      capped_kph = self.road_speed_limit.cap(v_cruise_kph)
      if sm['carState'].vCruise != V_CRUISE_UNSET:
        v_cruise_kph = capped_kph
    v_cruise = v_cruise_kph * CV.KPH_TO_MS
    a_cruise_min = A_CRUISE_MIN
    if sm['controlsState'].forceDecel:
      v_cruise = 0.0
      a_cruise_min = A_FORCE_DECEL_MIN

    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['selfdriveState'].enabled
    # PCM cruise speed may be updated a few cycles later, check if initialized
    v_cruise_initialized = sm['carState'].vCruise != V_CRUISE_UNSET
    reset_state = reset_state or not v_cruise_initialized

    if reset_state:
      self.v_desired_filter.x = v_ego
      self.output_a_target = np.clip(sm['carState'].aEgo, ACCEL_MIN, ACCEL_MAX)
      self.a_cruise = self.output_a_target
      self.accel_boost.reset()
      self.curve_speed.reset()

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    self.follow_closer_stop(reset_state, sm['carState'].standstill)  # oniq
    self.mpc.closer_stop = self.closer_stop and prev_accel_constraint
    cs = sm['carState']
    queue_enabled = (self.queue_stop and not reset_state and not cs.gasPressed and not cs.brakePressed
                     and not sm['controlsState'].forceDecel and personality == log.LongitudinalPersonality.aggressive)
    # Keep observing radar during a gas override, but clear the hold and cap until control resumes.
    queue_lead = self.update_queue_lead(sm, queue_enabled or cs.gasPressed) if self.queue_stop else False
    lead = sm['radarState'].leadOne
    self.mpc.set_weights(prev_accel_constraint, personality=personality)
    if self.CP.openpilotLongitudinalControl:
      self.mpc.set_cur_state(self.v_desired_filter.x, self.output_a_target)
      self.mpc.update(sm['modelV2'], sm['radarState'], personality=personality, v_measured=v_ego)
    else:
      self.mpc.set_cur_state(v_ego, sm['carState'].aEgo)
      self.mpc.update(None, sm['radarState'], personality=personality)

    self.v_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.a_solution)
    self.j_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Save starting point for next iteration
    a_prev = self.output_a_target

    action_t =  self.CP.longitudinalActuatorDelay + DT_MDL
    output_a_target_mpc = get_accel_from_plan(self.v_desired_trajectory, self.a_desired_trajectory, CONTROL_N_T_IDX,
                                              action_t=action_t)
    output_should_stop_mpc = should_stop(v_ego, output_a_target_mpc)
    curve_offset = self.curve_speed.update(sm['modelV2'], sm['vehicleParameters'].roll)
    output_a_target_e2e = sm['modelV2'].action.desiredAcceleration + curve_offset
    output_should_stop_e2e = sm['modelV2'].action.shouldStop

    self.a_cruise = get_cruise_accel(v_cruise, self.v_desired_filter.x, self.a_cruise, self.output_a_target, self.dt, a_cruise_min)
    cruise_should_stop = should_stop(v_ego, self.a_cruise)

    a_model = output_a_target_e2e
    output_a_target_e2e = self.accel_boost.update(sm, output_a_target_e2e, curve_offset)
    if self.ramp_boost is not None:  # oniq: less of our boost on steep uphill ramps (openpilot/oniq/long/ramp_boost.py)
      output_a_target_e2e = self.ramp_boost.apply(sm, a_model, output_a_target_e2e, reset_state)

    candidates = [(output_a_target_mpc, self.mpc.source, output_should_stop_mpc),
                  (self.a_cruise, LongitudinalPlanSource.cruise, cruise_should_stop),
                  (output_a_target_e2e, LongitudinalPlanSource.e2e, output_should_stop_e2e)]
    if self.long_pack is not None:  # oniq: lower-only speed caps and accel ceiling (openpilot/oniq/long/pack.py)
      candidates = self.long_pack.apply(self, sm, candidates, v_cruise, reset_state)
    if self.early_decel is not None:  # oniq: lower-only early light braking for a radar lead (openpilot/oniq/long/early_decel.py)
      candidates = self.early_decel.apply(self, sm, candidates, reset_state)
    if self.model_stop is not None:  # oniq: even, tapered braking for a model-planned stop with no lead (openpilot/oniq/long/model_stop.py)
      candidates = self.model_stop.apply(self, sm, candidates, reset_state)

    if self.camera is not None:  # oniq: never relax another candidate or request a stop
      cap = self.camera.update(sm, v_ego, a_prev, self.dt, reset_state)
      if cap is not None:
        candidates.append((cap, LongitudinalPlanSource.cruise, False))

    if self.garage is not None:  # oniq: lower-only speed limit in a car park (openpilot/oniq/garage/speed.py)
      cap = self.garage.update(sm, v_ego, a_prev, self.dt, reset_state)
      if cap is not None:
        candidates.append((cap, LongitudinalPlanSource.cruise, False))

    if self.alley is not None:  # oniq: lower-only speed limit in an alley (openpilot/oniq/alley/speed.py)
      cap = self.alley.update(sm, v_ego, a_prev, self.dt, reset_state)
      if cap is not None:
        candidates.append((cap, LongitudinalPlanSource.cruise, False))

    output_a_target, self.mpc.source, _ = min(candidates, key=lambda c: c[0])
    self.output_should_stop = any(should_stop for _, _, should_stop in candidates)
    self.output_a_target = np.clip(output_a_target, ACCEL_MIN, ACCEL_MAX)

    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0

    # The acceleration guard is an output cap only. Feeding it back into the MPC or cruise
    # state can make later requests weaker than the unmodified planner.
    confirmed = queue_enabled and queue_lead and self.mpc.solution_status == 0 and not self.fcw
    # Extend an existing stop when the base plan clears while ego is still closing.
    extend_stop = not self.output_should_stop and sm['controlsState'].longControlState == LongCtrlState.stopping
    if self.queue_stop and self.queue_hold(confirmed, lead, v_ego, extend_stop):
      self.output_should_stop = True
    if queue_enabled and not self.output_should_stop:
      guard_target = self.output_a_target
      if confirmed:
        guard_target = queue_stop_guard(self.output_a_target, v_ego, lead, action_t)
      # Hand the last part of the stop back to the stock request before
      # LongControl enters its existing stop ramp.
      taper = float(np.interp(v_ego, [0.3, 1.4], [0.0, 1.0]))
      self.queue_brake = float(np.clip(taper * (guard_target - self.output_a_target),
                                       self.queue_brake - QUEUE_BRAKE_APPLY_JERK * self.dt,
                                       self.queue_brake + QUEUE_BRAKE_RELEASE_JERK * self.dt))
    else:
      self.queue_brake = 0.0

    # oniq: the three below read what is published. Last frame's start must not pass for openpilot's own request there
    self.start_plan = None

    if self.blinker_yield is not None:  # oniq: final lower-only output cap (openpilot/oniq/long/blinker_yield.py)
      self.yield_a_target = None
      self.yield_a_target = self.blinker_yield.update(sm, self.published_a_target, self.dt, reset_state)

    if self.close_up is not None:  # oniq: behind a standing car; replaces what is published, not the plan (openpilot/oniq/closeup/control.py)
      self.close_up_plan = None
      self.close_up_plan = self.close_up.update(sm, self.dt, reset_state, self.fcw, self.published_a_target,
                                                self.start_button is not None and self.start_button.active)

    if self.start_button is not None:  # oniq: RES at a standstill; also replaces only what is published (openpilot/oniq/start_button.py)
      self.start_plan = self.start_button.update(sm, self.dt, reset_state, self.fcw, Plan(self.published_a_target, self.published_should_stop),
                                                 self.close_up_plan is not None)

  @property
  def published_a_target(self):
    if self.start_plan is not None:
      return self.start_plan.accel
    if self.close_up_plan is not None:
      return self.close_up_plan.accel
    base = max(ACCEL_MIN, self.output_a_target + self.queue_brake)
    return base if self.yield_a_target is None else min(base, self.yield_a_target)

  @property
  def published_should_stop(self):
    if self.start_plan is not None:
      return self.start_plan.should_stop
    return self.output_should_stop if self.close_up_plan is None else self.close_up_plan.should_stop

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks()

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime - sm.logMonoTime['modelV2']) / 1e9
    longitudinalPlan.solverExecutionTime = self.mpc.solve_time

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.present or sm['radarState'].leadTwo.present
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    longitudinalPlan.aTarget = float(self.published_a_target)
    longitudinalPlan.shouldStop = bool(self.published_should_stop)
    longitudinalPlan.allowBrake = True

    pm.send('longitudinalPlan', plan_send)
