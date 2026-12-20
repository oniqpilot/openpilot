"""The longitudinal pack in the stock planner: Carrot speed caps and accel ceiling as one more candidate, lower only.

Stock v1.0 `LongitudinalPlanner.update` takes the lowest of three accel candidates (MPC lead, cruise, e2e). The pack
adds a fourth, a cruise accel toward its speed cap (the same `get_cruise_accel`, its own jerk-limited state, a lower
floor so a camera can be met), and caps every candidate at the Carrot accel profile. min() over the candidates means it
lowers the plan of the frame it runs in: on that frame never more accel than stock's candidates, never a stop request
(its candidate's shouldStop is False), and the planner's own clip to [ACCEL_MIN, ACCEL_MAX] still follows. Across frames
the lowered output feeds the planner's own state (v_desired_filter, a_cruise), so a later frame can plan more than an
unpacked planner would at that moment, as after any slowdown (replay.py counts these frames: on_above_off).
The accel profile is a ceiling only: where Carrot's profile was stronger than stock, stock stays.

Carrot computes the caps into v_cruise for its own MPC (carrot_functions.py:412-450, longitudinal_planner.py:175-187);
stock's MPC has no v_cruise input, hence the extra candidate. Nothing is built when `flags.read` says off: the
planner keeps `long_pack = None` and runs stock code only.
"""
import time

from openpilot.common.constants import CV
from openpilot.oniq.long import flags
from openpilot.oniq.long.carrot import AUTO_CURVE_SPEED_FACTOR, AUTO_CURVE_SPEED_LOWER_LIMIT, NO_LIMIT_KPH, get_carrot_accel
from openpilot.oniq.long.curve_speed import VisionCurveSpeed, curve_speed
from openpilot.oniq.long.navi import NaviSources, from_oniq_navi, navi_speed

# The cap candidate's floor: AutoNaviSpeedDecelRate (1.2 m/s^2), the rate Carrot's camera / bump / navi-curve targets
# assume on the way down (calculate_current_speed); the vision envelope assumes 1.0. Stock cruise stops at -0.5, which
# cannot follow them. Carrot's own MPC may go to -2.0 (longitudinal_planner.py:39); replayed on 12.16's engaged frames
# where the cap set the plan, -2.0 gave p5 -1.99 against 12.16's own -1.28, -1.2 gives p5 -1.20 (replay.py cap_vs_1216).
A_CAP_MIN = -1.2
VERSION = 1


def _stock_cruise_accel():
  from openpilot.selfdrive.controls.lib.longitudinal_planner import get_cruise_accel
  return get_cruise_accel


def _stock_j_cruise():
  import numpy as np
  from openpilot.selfdrive.controls.lib.longitudinal_planner import J_CRUISE_BP, J_CRUISE_VALS
  return lambda v_ego: float(np.interp(v_ego, J_CRUISE_BP, J_CRUISE_VALS))


def _cruise_source():
  from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
  return LongitudinalPlanSource.cruise


def clu_ratio(v_ego: float, v_ego_cluster: float) -> float:
  """Carrot opendbc hyundai carstate.py:1040, its cluster ratio: real over cluster speed, 1.0 below 3 m/s."""
  return (v_ego / v_ego_cluster) if (v_ego_cluster > 3. and v_ego > 3.) else 1.0


def to_real(kph: float, ratio: float) -> float:
  """A cluster-speed target in real km/h. NO_LIMIT_KPH and above is "no limit", not a speed: it stays as it is."""
  return NO_LIMIT_KPH if kph >= NO_LIMIT_KPH else kph * ratio


class LongPack:
  def __init__(self, pack: flags.Pack, dt: float, publish: bool = True, navi=None):
    """navi: a callable(sm) -> NaviInput | None. None: the oniqNavi message when a navi bit is set (live)."""
    self.pack = pack
    self.dt = dt
    self.get_cruise_accel = _stock_cruise_accel()
    self.j_cruise = _stock_j_cruise()
    self.source = _cruise_source()
    self.vision = VisionCurveSpeed() if pack.has(flags.VISION_CURVE) else None
    self.navi_sources = NaviSources(camera=pack.has(flags.NAVI_CAMERA), section=pack.has(flags.NAVI_CAMERA),
                                    bump=pack.has(flags.NAVI_BUMP_SCHOOL), school=pack.has(flags.NAVI_BUMP_SCHOOL),
                                    ramp_curve=pack.has(flags.NAVI_RAMP_CURVE), curve=pack.has(flags.NAVI_CURVE))
    self.navi_sm = None
    if navi is None and pack.bits & flags.NAVI:
      import openpilot.cereal.messaging as messaging
      self.navi_sm = messaging.SubMaster(['oniqNavi'])
      navi = self._live_navi
    self.navi = navi if pack.bits & flags.NAVI else None
    self.pm = None
    if publish:
      import openpilot.cereal.messaging as messaging
      self.pm = messaging.PubMaster(['oniqLongPlan'])
    self.a_cap = 0.0
    self.holding = False  # the cap candidate is in the plan (acting, or releasing after it let go)
    self.last = {}

  @classmethod
  def create(cls, CP, dt: float, params=None, publish: bool = True, navi=None) -> 'LongPack | None':
    pack = flags.read(CP, params)
    if pack and getattr(CP, "carFingerprint", "") == "HYUNDAI_IONIQ_9":
      # SpeedCameraSlowdown owns camera control, including the off switch.
      pack = flags.Pack(pack.bits & ~flags.NAVI_CAMERA, pack.mode)
    return None if pack is None or not pack.bits & flags.PLANNER else cls(pack, dt, publish, navi)

  def _live_navi(self, sm):
    self.navi_sm.update(0)
    if not (self.navi_sm.alive['oniqNavi'] and self.navi_sm.valid['oniqNavi']):
      return None
    return from_oniq_navi(self.navi_sm['oniqNavi'])

  def caps(self, sm) -> dict[str, float]:
    """Every enabled cap this frame in real km/h, as vCruise (NO_LIMIT_KPH and above: none). Filters update every
    frame, engaged or not.

    Carrot's speed targets are cluster speeds; its planner turns them into real ones with its cluster ratio (vEgo /
    cluster speed, opendbc hyundai carstate.py:1040; longitudinal_planner.py:179-182). Stock carState has the cluster speed
    (vEgoCluster), so the same ratio is formed here and the vision and navi targets are scaled by it (to_real)."""
    cs = sm['carState']
    model_ok = sm.valid['modelV2'] and sm.alive['modelV2']
    now = sm.logMonoTime['carState'] * 1e-9
    ratio = clu_ratio(cs.vEgo, cs.vEgoCluster)
    out = {}
    if self.vision is not None:
      # carrot_man.py:1231-1241 (vturn_speed), carrot_serv.py:2116-2117 (the floor).
      cs_ok = sm.valid['carState'] and sm.alive['carState']
      result = curve_speed(sm['modelV2'], cs.vEgo, AUTO_CURVE_SPEED_FACTOR, AUTO_CURVE_SPEED_LOWER_LIMIT,
                           speed_ratio=ratio, a_ego=cs.aEgo) if model_ok and cs_ok else None
      kph = abs(self.vision.update(result, now, model_time=sm.logMonoTime['modelV2']))
      out['vision'] = to_real(max(kph, AUTO_CURVE_SPEED_LOWER_LIMIT), ratio)
    if self.navi is not None:
      inp = self.navi(sm)
      kph, source = navi_speed(inp, self.navi_sources) if inp is not None else (NO_LIMIT_KPH, "")
      out[source or 'navi'] = to_real(kph, ratio)
    return out

  def apply(self, planner, sm, candidates, v_cruise: float, reset_state: bool):
    """The planner's candidates with the cap candidate added and the accel ceiling applied. Call after the stock
    candidates are built (planner.a_cruise is this frame's)."""
    caps = self.caps(sm)
    source, kph = min(caps.items(), key=lambda kv: kv[1]) if caps else ("", NO_LIMIT_KPH)
    v_cap = kph * CV.KPH_TO_MS
    cap_active = not reset_state and kph < NO_LIMIT_KPH and v_cap < v_cruise
    # A cap that lets go (gone, or now above the cruise speed) does not drop its candidate at once: that would step the
    # plan from the cap's accel to the next candidate's in one frame. From its last output it rises at get_cruise_accel's
    # rise limit (j_cruise * dt) and is dropped once it is no longer below every other candidate.
    releasing = self.holding and not cap_active and not reset_state
    if cap_active:
      self.a_cap = self.get_cruise_accel(v_cap, planner.v_desired_filter.x, self.a_cap, planner.output_a_target,
                                         planner.dt, A_CAP_MIN)
    elif releasing:
      self.a_cap += self.j_cruise(planner.v_desired_filter.x) * planner.dt
      releasing = self.a_cap < min(a for a, _, _ in candidates)  # once not below, dropping it changes nothing
    if cap_active or releasing:
      candidates = candidates + [(self.a_cap, self.source, False)]
    self.holding = cap_active or releasing
    if not self.holding:
      self.a_cap = planner.a_cruise  # on activation, start from where stock's cruise accel is
    a_max = None
    if self.pack.has(flags.ACCEL_PROFILE):
      a_max = get_carrot_accel(sm['carState'].vEgo, self.pack.mode)
      if not reset_state:
        candidates = [(min(a, a_max), src, stop) for a, src, stop in candidates]
    self.last = {'caps': caps, 'source': source if cap_active else "release" if releasing else "",
                 'v_cap': v_cap if cap_active else None, 'a_cap': self.a_cap if self.holding else None,
                 'a_max': a_max, 'v_cruise': v_cruise}
    if self.pm is not None:
      self._publish(sm)
    return candidates

  def _publish(self, sm):
    import openpilot.cereal.messaging as messaging
    msg = messaging.new_message('oniqLongPlan')
    msg.valid = sm.all_checks(['carState', 'modelV2'])
    p = msg.oniqLongPlan
    p.version = VERSION
    p.enabled = True
    p.ts = time.monotonic_ns()
    p.features = self.pack.bits
    p.drivingMode = self.pack.mode.value
    last = self.last
    p.capActive = last['v_cap'] is not None
    p.capSource = last['source']
    p.vCap = float(last['v_cap'] or 0.)
    p.aCap = float(last['a_cap'] or 0.)
    p.vCruise = float(last['v_cruise'])
    p.aMax = float(last['a_max'] if last['a_max'] is not None else 0.)
    caps = last['caps']
    p.visionKph = float(caps.get('vision', 0.))
    navi = [(k, v) for k, v in caps.items() if k != 'vision']
    p.naviKph = float(navi[0][1]) if navi else 0.
    p.naviSource = navi[0][0] if navi and navi[0][0] != 'navi' else ""
    self.pm.send('oniqLongPlan', msg)
