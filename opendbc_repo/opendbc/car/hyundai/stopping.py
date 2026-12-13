"""Hyundai CAN FD: zero aReq with StopReq, without automatic release/retry.

Thresholds below are experimental, not OEM acceptance conditions. This controller
cannot guarantee stopping; ECU response must be measured on the vehicle.

Smooth stop (Params SmoothStop, default on; 0 restores the old sequence exactly): below ENTRY_SPEED the old sequence
raises StopReq with zero aReq and lets the ESC finish the stop. The 2026-12-12
Ioniq 9 logs show the ESC then ends every stop (openpilot 25/25, stock SCC 14/14)
with 0.35-0.46 m/s^2 still applied and an IMU jerk of 7-10 m/s^3 at standstill,
whatever deceleration it was handed. The glide phase instead keeps StopReq off,
lowers the requested deceleration with speed so that only SMOOTH_END_DECEL is
left at standstill, and raises StopReq (zero aReq, then the unchanged held logic)
only after the car has settled: speed at STOP_SPEED, or SMOOTH_SETTLE_TIME after it first
fell to SMOOTH_HANDOFF_SPEED or carState.standstill (wheel speed <= 0.104 m/s). In the 12/12
human stops the IMU shows the car coming to rest 0.2-0.8 s after that point (later for
gentler stops), while the speed used here (max of vEgo, vEgoRaw and the wheels) reaches
STOP_SPEED 0.6-1.2 s after it, after the rest in every one. Handing over at 0.10 m/s would
give the ESC the last few centimetres and its end-of-stop bite. The settle timer never
resets, so StopReq stays off near standstill for at most SMOOTH_SETTLE_TIME. Any rail below falls back, for the rest of the
episode, to the unchanged StopReq sequence. The ESC response to a small aReq down
to standstill and to a StopReq raised at standstill is unverified on the car.
"""
import math
from dataclasses import dataclass
from enum import StrEnum


DT = 0.02  # SCC_CONTROL is transmitted at 50 Hz
ENTRY_SPEED = 0.7  # m/s; retain approach braking above the low-speed stop region
STOP_SPEED = 0.05
MOVING_SPEED = 0.10
STOP_CONFIRM_TIME = 0.2
APPROACH_ACCEL = -0.5
STOP_LOWER_BAND = 0.20  # fixed during active ACC, including before StopReq; never copied from stock

# Smooth stop glide. Requested acceleration a(v) = -(SMOOTH_END_DECEL + gain * v'), v' the speed previewed
# SMOOTH_RESPONSE_DELAY ahead; gain fixed at glide entry so the first target is close to the deceleration
# already being sent, and the rate limits below absorb the remainder (no step).
SMOOTH_END_DECEL = 0.10  # m/s^2 requested at standstill; smooth human stops end at 0.07-0.22, ESC stops at 0.35-0.46
SMOOTH_GAIN_MIN = 0.3  # 1/s; also used when entry braking is already below SMOOTH_END_DECEL
SMOOTH_GAIN_MAX = 0.6  # 1/s; strong entries release towards the profile at SMOOTH_RELEASE_JERK
SMOOTH_APPLY_JERK = 0.3  # m/s^3; the glide never adds braking faster than this
SMOOTH_RELEASE_JERK = 1.0  # m/s^3; the glide never releases braking faster than this (strong entries near a lead)
SMOOTH_HANDOFF_SPEED = 0.10  # m/s; below this the glide only waits for the car to settle (and never starts)
SMOOTH_SETTLE_TIME = 1.0  # s from first reaching SMOOTH_HANDOFF_SPEED; 12/12 human stops come to rest 0.2-0.8 s after it
SMOOTH_MAX_TIME = 5.0  # s; predicted glides on 12/12 last up to 3.2 s (median 1.9-2.4 s for a 0.15-0.5 s lag); then fall back
SMOOTH_STALL_SPEED = 0.20  # m/s
SMOOTH_STALL_DECEL = 0.05  # m/s^2; above SMOOTH_STALL_SPEED, weaker than this for SMOOTH_STALL_TIME => fallback
SMOOTH_STALL_TIME = 0.6  # s
SMOOTH_SPEED_RISE = 0.10  # m/s above the lowest glide speed => fallback
SMOOTH_RESPONSE_DELAY = 0.3  # s; median aEgo lag behind aReq on 12/12, added to the predicted glide distance
SMOOTH_MIN_LEAD_GAP = 2.5  # m left to the lead after the predicted glide distance, else fallback
SMOOTH_MIN_LEAD_DIST = 4.0  # m; a lead this close at entry (longcontrol's fcw_stop distance) => no glide
SMOOTH_LEAD_REVERSE = -0.3  # m/s; a lead moving back towards us => fallback
SMOOTH_MAX_GRADE = 0.6  # m/s^2 (about 3.5 deg) |IMU long accel - aEgo| at glide entry, else no glide
SMOOTH_GRADE_TAU = 0.5  # s; low-pass of the grade estimate
AREQ_RESOLUTION = 0.01  # m/s^2; SCC_CONTROL aReqValue scale, the smallest step the glide can put on the wire
AREQ_OFFSET = -10.23  # m/s^2; SCC_CONTROL aReqValue offset (hyundai_canfd_generated.dbc)


def preview_speed(speed: float, decel: float) -> float:
  """Speed SMOOTH_RESPONSE_DELAY ahead: the vehicle follows aReq about that much later."""
  return max(0.0, speed - decel * SMOOTH_RESPONSE_DELAY)


def smooth_gain(speed: float, accel: float) -> float:
  """Slope of the glide target, chosen so the target at entry roughly equals the deceleration being sent."""
  excess = -accel - SMOOTH_END_DECEL
  if excess <= 0.0:
    return SMOOTH_GAIN_MIN
  return min(SMOOTH_GAIN_MAX, max(SMOOTH_GAIN_MIN, excess / max(preview_speed(speed, -accel), 0.05)))


def packed(value: float) -> float:
  """aReqValue as the CAN packer puts it on the wire: the packer's raw = floor((value - offset) / scale + 0.5),
  decoded back as raw * scale + offset. The offset matters: -0.585 packs to -0.59, not -0.58."""
  raw = math.floor((value - AREQ_OFFSET) / AREQ_RESOLUTION + 0.5)
  return round(raw * AREQ_RESOLUTION + AREQ_OFFSET, 2)


def toward_wire(target: float, last_wire: float) -> float:
  """The aReqValue grid point nearest target that is not past it as seen from last_wire, so the packed value never runs
  ahead of the jerk-limited glide; it trails it by less than AREQ_RESOLUTION."""
  steps = target / AREQ_RESOLUTION
  n = math.ceil(steps - 1e-6) if target < last_wire else math.floor(steps + 1e-6)
  return round(n * AREQ_RESOLUTION, 2)


def smooth_target(speed: float, gain: float) -> float:
  """Glide request at the previewed speed, so SMOOTH_END_DECEL is what is applied when the car stops."""
  v = max(speed, 0.0)
  return -(SMOOTH_END_DECEL + gain * preview_speed(v, SMOOTH_END_DECEL + gain * v))


def smooth_distance(speed: float, gain: float) -> float:
  """Distance to standstill following smooth_target exactly, plus the response delay at the current speed."""
  v = max(speed, 0.0)
  a = SMOOTH_END_DECEL
  # dv/dt = -(a + k v)  =>  d = (v - (a/k) ln(1 + k v / a)) / k
  return v * SMOOTH_RESPONSE_DELAY + (v - (a / gain) * math.log1p(gain * v / a)) / gain


def glide_distance(speed: float, decel: float, gain: float) -> float:
  """Conservative distance to standstill from now: the profile distance plus the extra travel while braking
  below the profile is raised at SMOOTH_APPLY_JERK."""
  shortfall = max(0.0, -smooth_target(speed, gain) - max(decel, 0.0))
  return smooth_distance(speed, gain) + max(speed, 0.0) * shortfall / SMOOTH_APPLY_JERK / 2.0


@dataclass(frozen=True)
class SmoothInputs:
  a_ego: float
  standstill: bool
  soft_hold: bool
  fcw: bool
  lead_status: bool
  lead_distance: float
  lead_speed: float


class StopPhase(StrEnum):
  idle = "idle"
  approach = "approach"
  glide = "glide"
  request = "request"
  held = "held"


@dataclass(frozen=True)
class StopCommand:
  stop_req: int
  raw: float
  value: float
  lower: float


class CanfdStopping:
  def __init__(self):
    # Packet history survives episode resets; it follows the final StopReq,
    # including approach and interlock overrides.
    self.last_scc_stop_req = 0
    self.last_scc_jerk_upper = 1.0
    self.smooth_enabled = False  # Params SmoothStop, refreshed by the car controller
    self.grade = None  # filtered |IMU long accel - aEgo|; None until a fresh IMU value arrives
    self.reset()

  def observe_grade(self, imu_long_accel, a_ego: float) -> None:
    """Track the road grade from the vehicle IMU every frame; a stale or missing IMU disables the glide."""
    if imu_long_accel is None or not (math.isfinite(imu_long_accel) and math.isfinite(a_ego)):
      self.grade = None
      return
    sample = abs(imu_long_accel - a_ego)
    alpha = DT / (SMOOTH_GRADE_TAU + DT)
    self.grade = sample if self.grade is None else self.grade + alpha * (sample - self.grade)

  def limit_scc_jerk_upper(self, stop_req: int, jerk_upper: float) -> float:
    """Separate an Upper increase from the first StopReq frame, not its onset."""
    if stop_req == 1 and self.last_scc_stop_req != 1:
      jerk_upper = min(jerk_upper, self.last_scc_jerk_upper)
    self.last_scc_stop_req = stop_req
    self.last_scc_jerk_upper = jerk_upper
    return jerk_upper

  def reset(self):
    self.stop_object_active = False
    self.phase = StopPhase.idle
    self.reason = "inactive"
    self.stopped_time = 0.0
    self.smooth_episode = False  # SmoothStop latched when the episode starts
    self.glide_gain = 0.0
    self.glide_time = 0.0
    self.glide_min_speed = 0.0
    self.stall_time = 0.0
    self.settle_time = 0.0
    self.glide_value = 0.0  # jerk-limited glide request before quantisation to AREQ_RESOLUTION

  def enter(self, phase: StopPhase, reason: str):
    self.phase = phase
    self.reason = reason

  def glide_block_reason(self, speed: float, decel: float, smooth: SmoothInputs | None, gain: float) -> str | None:
    """Why the glide may not start or continue; None when every rail passes."""
    if smooth is None:
      return "no_inputs"
    if smooth.soft_hold:
      return "soft_hold"
    if smooth.fcw:
      return "fcw"
    if not math.isfinite(smooth.a_ego):
      return "bad_input"
    if smooth.lead_status:
      if not (math.isfinite(smooth.lead_distance) and math.isfinite(smooth.lead_speed)):
        return "bad_input"
      if smooth.lead_speed < SMOOTH_LEAD_REVERSE:
        return "lead_reversing"
      if smooth.lead_distance - glide_distance(speed, decel, gain) < SMOOTH_MIN_LEAD_GAP:
        return "lead_close"
      if self.phase != StopPhase.glide and smooth.lead_distance < SMOOTH_MIN_LEAD_DIST:
        return "lead_close"
    if self.grade is None:  # IMU 0x4A missing or stale: no grade estimate, so no glide (also ends one in progress)
      return "no_imu"
    # The magnitude gate is checked at entry only: during the glide pitch from the braking itself shifts |IMU - aEgo|.
    if self.phase != StopPhase.glide and self.grade > SMOOTH_MAX_GRADE:
      return "grade"
    return None

  def update_glide(self, speed: float, previous_value: float, smooth: SmoothInputs | None) -> StopCommand | None:
    """One glide frame; None after handing over to the unchanged StopReq sequence."""
    self.glide_time += DT
    self.glide_min_speed = min(self.glide_min_speed, speed)
    stalled = speed > SMOOTH_STALL_SPEED and smooth is not None and smooth.a_ego > -SMOOTH_STALL_DECEL
    self.stall_time = self.stall_time + DT if stalled else 0.0

    reason = self.glide_block_reason(speed, -previous_value, smooth, self.glide_gain)
    if reason is None and speed > self.glide_min_speed + SMOOTH_SPEED_RISE:
      reason = "speed_rising"
    if reason is None and self.stall_time >= SMOOTH_STALL_TIME:
      reason = "not_slowing"
    if reason is None and self.glide_time >= SMOOTH_MAX_TIME:
      reason = "glide_timeout"
    if reason is not None:
      self.enter(StopPhase.request, f"smooth_fallback_{reason}")
      return None
    if self.settle_time > 0.0 or smooth.standstill or speed <= SMOOTH_HANDOFF_SPEED:
      self.settle_time += DT  # one-way: creeping back above the band does not extend the glide
    if speed <= STOP_SPEED or self.settle_time >= SMOOTH_SETTLE_TIME:
      self.enter(StopPhase.request, "smooth_handoff")
      return None

    raw = smooth_target(speed, self.glide_gain)
    g = self.glide_value
    self.glide_value = min(0.0, max(g - SMOOTH_APPLY_JERK * DT, min(raw, g + SMOOTH_RELEASE_JERK * DT)))
    # Quantise toward the last packed value so the wire never leads the limited path.
    value = toward_wire(self.glide_value, packed(previous_value))
    return StopCommand(0, raw, value, STOP_LOWER_BAND)

  def update(self, *, active: bool, requested: bool, speed: float, held: bool,
             accel: float, previous_value: float, jerk_u: float, jerk_l: float,
             smooth: SmoothInputs | None = None) -> StopCommand | None:
    # Caller validates sensor values and applies pedal/CAN/hold interlocks.
    if not active or not requested:
      self.reset()
      return None

    if self.phase == StopPhase.idle:
      self.smooth_episode = self.smooth_enabled
      self.enter(StopPhase.approach if speed > ENTRY_SPEED else StopPhase.request, "stop_requested")
      if self.phase == StopPhase.request:
        self.try_glide(speed, previous_value, smooth)
    if self.phase == StopPhase.approach and speed <= ENTRY_SPEED:
      self.enter(StopPhase.request, "entry_speed")
      self.try_glide(speed, previous_value, smooth)

    if self.phase == StopPhase.glide:
      command = self.update_glide(speed, previous_value, smooth)
      if command is not None:
        return command

    self.stopped_time = self.stopped_time + DT if speed <= STOP_SPEED else 0.0
    stopped = (held and speed <= MOVING_SPEED) or self.stopped_time >= STOP_CONFIRM_TIME
    if stopped:
      if self.phase != StopPhase.held:
        self.enter(StopPhase.held, "stop_observed")
    elif self.phase == StopPhase.held:
      # Motion changes diagnostics only. Never release StopReq to retry, even
      # when speed rises above the initial entry threshold after a request.
      self.enter(StopPhase.request, "motion_after_hold")

    if self.phase in (StopPhase.request, StopPhase.held):
      # Match the observed Ioniq stock entry: both aReq fields become zero in
      # the FIRST StopReq frame, bypassing the ordinary aReqValue jerk ramp.
      return StopCommand(1, 0.0, 0.0, STOP_LOWER_BAND)

    # Preserve the existing approach deceleration until initial low-speed entry.
    raw = min(accel, APPROACH_ACCEL)
    value = min(0.0, max(previous_value - jerk_l * DT, min(raw, previous_value + jerk_u * DT)))
    return StopCommand(0, raw, value, STOP_LOWER_BAND)

  def try_glide(self, speed: float, previous_value: float, smooth: SmoothInputs | None) -> None:
    """At the moment the old sequence would raise StopReq, start the glide instead when every rail passes."""
    if not self.smooth_episode or speed <= SMOOTH_HANDOFF_SPEED or (smooth is not None and smooth.standstill):
      return
    if previous_value > 0.0:  # a stop requested while still asking for acceleration: the glide can only brake
      self.reason = "smooth_blocked_positive_request"
      return
    gain = smooth_gain(speed, previous_value)
    reason = self.glide_block_reason(speed, -previous_value, smooth, gain)
    if reason is not None:
      self.reason = f"smooth_blocked_{reason}"
      return
    self.glide_gain = gain
    self.glide_time = self.stall_time = self.settle_time = 0.0
    self.glide_min_speed = speed
    self.glide_value = packed(previous_value)  # the ramp starts from what the car last received
    self.enter(StopPhase.glide, "smooth_glide")
