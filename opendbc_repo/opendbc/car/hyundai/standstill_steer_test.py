"""Standstill steering ramp test (experimental, test branch only, default off).

Drives a slow angle ladder on the existing LFA_ALT (0x0CB) path while the car is
stopped in D with the brake held, to find out whether the EPS follows 0x0CB at
standstill. Panda does not check 0x0CB angle commands, so every limit below is
the only limit: angle cap, rate cap, torque cap, time budget and the abort checks.

Arm: param StandstillSteerTest=1 (cleared on boot and on ignition off).
Trigger: a fresh blinker-on edge (left = +angle / wheel to the left, right = -angle)
while every start condition holds. One direction per run and one run per arming:
when a run ends for any reason the param is written back to 0 and the test stays
latched until the param has been seen at 0 again.

Nothing here blocks the 100 Hz loop: rows are kept in memory and written to the
CSV off-thread when the run ends.
"""
import csv
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from collections.abc import Callable

from opendbc.car import DT_CTRL, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai.hyundaicanfd import is_stock_emergency_steering

GearShifter = structs.CarState.GearShifter

PARAM_ARM = "StandstillSteerTest"
PARAM_CAP = "StandstillSteerTestCap"
PARAM_TORQUE = "StandstillSteerTestTorque"

STEP_DEG = 10.0
HOLD_S = 2.0
RATE_DEG_S = 30.0
MAX_RATE_DEG_PER_FRAME = RATE_DEG_S * DT_CTRL  # 0.3 deg per 10 ms frame
DEFAULT_CAP_DEG = 90.0
HARD_CAP_DEG = 175.0  # same as the host STEER_ANGLE_MAX on this platform
MIN_CAP_DEG = STEP_DEG
DEFAULT_TORQUE = 150
HARD_MAX_TORQUE = 250  # the live angle_max_torque used in normal driving
MIN_TORQUE = 10
TORQUE_RAMP_S = 0.5
FINAL_HOLD_S = 0.5
TIMEOUT_S = 30.0
RETURN_MARGIN_S = 1.5  # head back to 0 while at least this much time is left after the return
MAX_SPEED_MS = 3.0 * CV.KPH_TO_MS
START_MAX_SPEED_MS = 0.1
START_MAX_ANGLE_DEG = 10.0
ANGLE_ERROR_ABORT_DEG = 20.0  # instant abort
TRACK_ERROR_DEG = 8.0  # abort when the EPS stays this far off the command ...
TRACK_ERROR_S = 1.0  # ... for this long (EPS not following)
PARAM_READ_FRAMES = 10
# Card skips the controller when carControl is not alive; panda then falls back to the stock frame. A run never
# resumes across such a gap, and the timeout is wall time, not controller calls.
MAX_UPDATE_GAP_NS = 50_000_000
MAX_ROWS = int((TIMEOUT_S + 5.0) / DT_CTRL)
LOG_DIR = "/data/media/0/steer_test"

CSV_FIELDS = ("frame", "t_s", "phase", "target_deg", "cmd_deg", "meas_deg", "err_deg", "rate_deg_s",
              "max_torque_cmd", "driver_torque", "eps_torque", "steering_pressed", "lka_active", "lfa2_active",
              "lka_fault", "lfa2_fault", "fault_temp", "fault_perm", "v_ego_raw", "standstill", "brake",
              "gear", "door_open", "belt_unlatched", "event")


@dataclass(frozen=True)
class SteerCommand:
  angle_deg: float
  max_torque: float


def _clip(x: float, lo: float, hi: float) -> float:
  return lo if x < lo else hi if x > hi else x


def clamp_cap(value) -> float:
  try:
    cap = float(value)
  except (TypeError, ValueError):
    return DEFAULT_CAP_DEG
  if not cap > 0:  # 0 / unset / NaN
    return DEFAULT_CAP_DEG
  return _clip(cap, MIN_CAP_DEG, HARD_CAP_DEG)


def clamp_torque(value) -> float:
  try:
    torque = float(value)
  except (TypeError, ValueError):
    return float(DEFAULT_TORQUE)
  if not torque > 0:
    return float(DEFAULT_TORQUE)
  return _clip(torque, MIN_TORQUE, HARD_MAX_TORQUE)


def ladder(direction: int, cap_deg: float) -> list[float]:
  """Absolute targets: 10, 20 ... cap on one side, then back to 0."""
  n = int(cap_deg // STEP_DEG)
  targets = [direction * STEP_DEG * (i + 1) for i in range(n)]
  if cap_deg - STEP_DEG * n > 1e-6:
    targets.append(direction * cap_deg)
  return targets + [0.0]


NAMED_RETRIES = 100


def _open_new(path: str):
  """Open a file that did not exist before: [path], then [path]-1 .. -99, then a random unique name in the same
  directory. Never truncates an earlier run and never gives up while the directory accepts new files."""
  base, ext = os.path.splitext(path)
  for n in range(NAMED_RETRIES):
    candidate = path if n == 0 else f"{base}-{n}{ext}"
    try:
      return open(candidate, "x", newline=""), candidate
    except FileExistsError:
      continue
  # Short fixed prefix: the fallback name never gets longer than the names tried above.
  fd, candidate = tempfile.mkstemp(prefix="steer_test_", suffix=".csv", dir=os.path.dirname(path))
  return os.fdopen(fd, "w", newline=""), candidate


def write_csv(path: str, rows: list) -> str:
  """Write the run to a new file and return the path actually used."""
  os.makedirs(os.path.dirname(path), exist_ok=True)
  f, actual = _open_new(path)
  with f:
    w = csv.writer(f)
    w.writerow(CSV_FIELDS)
    w.writerows(rows)
  return actual


def write_csv_in_background(path: str, rows: list, log: Callable[[str], None] | None = None) -> None:
  log = log or (lambda msg: None)

  def run():
    try:
      log(f"StandstillSteerTest: csv saved {write_csv(path, rows)}")
    except Exception as e:
      log(f"StandstillSteerTest: csv save failed {path}: {type(e).__name__}: {e}")
  threading.Thread(target=run, name="steer_test_csv", daemon=True).start()


def _mdps(CS, name):
  mdps = getattr(CS, "mdps", None)
  if not mdps:
    return ""
  return mdps.get(name, "")


class StandstillSteerTest:
  """Host-side state machine. update() returns a SteerCommand while a run is active, else None."""

  IDLE, TORQUE_RAMP, LADDER, FINAL_HOLD = "idle", "torque_ramp", "ladder", "final_hold"

  def __init__(self, read_params: Callable[[], tuple[bool, object, object]],
               clear_arm: Callable[[], None], steer_threshold: float, log: Callable[[str], None] | None = None,
               log_dir: str = LOG_DIR, save_rows: Callable[[str, list], None] | None = None):
    self._read_params = read_params
    self._clear_arm = clear_arm
    self.steer_threshold = float(steer_threshold)
    self._log = log or (lambda msg: None)
    self._log_dir = log_dir
    # default: write off-thread and log the path actually used (it differs from csv_path after a name clash)
    self._save_rows = save_rows if save_rows is not None else (lambda path, rows: write_csv_in_background(path, rows, self._log))

    self.frame = 0
    self.param_armed = False
    self.cap_deg = DEFAULT_CAP_DEG
    self.max_torque = float(DEFAULT_TORQUE)
    self.latched = False  # a run ended; wait for the param to read 0 before arming again
    self.prev_left = self.prev_right = True  # a blinker already on at start is not an edge
    self.now_nanos = 0
    self.last_end = ""
    self.csv_path = ""
    self._reset_run()

  @property
  def armed(self) -> bool:
    return self.param_armed and not self.latched

  @property
  def active(self) -> bool:
    return self.phase != self.IDLE

  def _reset_run(self):
    self.phase = self.IDLE
    self.start_frame = 0
    self.start_nanos = 0
    self.last_nanos = 0
    self.phase_frame = 0
    self.targets: list[float] = []
    self.target_idx = 0
    self.cmd = 0.0
    self.torque = 0.0
    self.track_error_frames = 0
    self.rows: list = []

  def _poll_params(self):
    armed, cap, torque = self._read_params()
    self.param_armed = bool(armed)
    if not self.param_armed:
      self.latched = False
    if not self.active:
      # cap and torque stay fixed for the duration of a run
      self.cap_deg = clamp_cap(cap)
      self.max_torque = clamp_torque(torque)

  def start_problems(self, CS, enabled: bool, normal_lat_active: bool, inhibited: bool) -> list[str]:
    out = CS.out
    problems = []
    if inhibited:
      problems.append("output_inhibited")
    if is_stock_emergency_steering(CS):
      problems.append("stock_emergency_steering")
    if out.gearShifter != GearShifter.drive:
      problems.append("gear")
    if not out.standstill or abs(out.vEgoRaw) > START_MAX_SPEED_MS:
      problems.append("moving")
    if not out.brakePressed:
      problems.append("brake")
    if getattr(CS, "doors_seatbelts", None) is None:
      problems.append("no_door_belt_signal")
    if out.doorOpen:
      problems.append("door")
    if out.seatbeltUnlatched:
      problems.append("seatbelt")
    if out.steeringPressed or abs(out.steeringTorque) > self.steer_threshold:
      problems.append("driver_torque")
    if out.steerFaultTemporary or out.steerFaultPermanent:
      problems.append("steer_fault")
    if not out.canValid:
      problems.append("can_invalid")
    if abs(out.steeringAngleDeg) > START_MAX_ANGLE_DEG:
      problems.append("not_centered")
    if enabled or normal_lat_active:
      problems.append("openpilot_engaged")
    if getattr(CS, "lfa_alt", None) is None:
      problems.append("no_lfa_alt_template")
    return problems

  def abort_reason(self, CS, enabled: bool, normal_lat_active: bool, inhibited: bool) -> str:
    out = CS.out
    if not 0 <= self.now_nanos - self.last_nanos <= MAX_UPDATE_GAP_NS:
      return "update_gap"
    if self.now_nanos - self.start_nanos >= TIMEOUT_S * 1e9:
      return "timeout"
    if inhibited:
      return "output_inhibited"
    if is_stock_emergency_steering(CS):
      return "stock_emergency_steering"
    if not self.param_armed:
      return "param_off"
    if out.steeringPressed or abs(out.steeringTorque) > self.steer_threshold:
      return "driver_override"
    error = abs(self.cmd - out.steeringAngleDeg)
    if error > ANGLE_ERROR_ABORT_DEG:
      return "angle_error"
    self.track_error_frames = self.track_error_frames + 1 if error > TRACK_ERROR_DEG else 0
    if self.track_error_frames * DT_CTRL >= TRACK_ERROR_S:
      return "not_tracking"
    if abs(out.vEgoRaw) > MAX_SPEED_MS:
      return "speed"
    if out.doorOpen:
      return "door"
    if out.seatbeltUnlatched:
      return "seatbelt"
    if not out.brakePressed:
      return "brake_released"
    if out.gearShifter != GearShifter.drive:
      return "gear"
    if out.steerFaultTemporary or out.steerFaultPermanent:
      return "steer_fault"
    if not out.canValid:
      return "can_invalid"
    if enabled or normal_lat_active:
      return "openpilot_engaged"
    if getattr(CS, "doors_seatbelts", None) is None:
      return "no_door_belt_signal"
    if getattr(CS, "lfa_alt", None) is None:
      return "no_lfa_alt_template"
    return ""

  def update(self, CS, enabled: bool, normal_lat_active: bool, now_nanos: int, inhibited: bool = False) -> SteerCommand | None:
    """[inhibited]: card blanked this frame's controls (ImpactDashcamReboot); the test must stop with them."""
    self.frame += 1
    self.now_nanos = int(now_nanos)
    try:
      return self._update(CS, enabled, normal_lat_active, bool(inhibited))
    except Exception as e:  # any failure ends the run and hands the wheel back
      self._log(f"StandstillSteerTest: exception {type(e).__name__}: {e}")
      self.end(f"exception:{type(e).__name__}", CS)
      return None

  def _update(self, CS, enabled: bool, normal_lat_active: bool, inhibited: bool) -> SteerCommand | None:
    if self.frame % PARAM_READ_FRAMES == 1:
      self._poll_params()

    left, right = bool(CS.out.leftBlinker), bool(CS.out.rightBlinker)
    left_edge, right_edge = left and not self.prev_left, right and not self.prev_right
    self.prev_left, self.prev_right = left, right

    if not self.active:
      # Exactly one blinker output on, and it just came on (hazards or the other side already on: no trigger).
      direction = 1 if left_edge and not right else -1 if right_edge and not left else 0
      if not self.armed or direction == 0:
        return None
      problems = self.start_problems(CS, enabled, normal_lat_active, inhibited)
      if problems:
        self._log(f"StandstillSteerTest: trigger ignored ({','.join(problems)})")
        return None
      self._start(CS, direction)
      self.last_nanos = self.now_nanos
      return self._emit(CS, "start")

    reason = self.abort_reason(CS, enabled, normal_lat_active, inhibited)
    self.last_nanos = self.now_nanos
    if reason:
      self.end(reason, CS)
      return None
    return self._step(CS)

  def _start(self, CS, direction: int):
    self._reset_run()
    self.phase = self.TORQUE_RAMP
    self.start_frame = self.phase_frame = self.frame
    self.start_nanos = self.now_nanos
    self.targets = ladder(direction, self.cap_deg)
    self.cmd = _clip(float(CS.out.steeringAngleDeg), -self.cap_deg, self.cap_deg)
    self.torque = 0.0
    self.last_end = ""
    # Frame suffix: two runs in the same second never share a file.
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    self.csv_path = os.path.join(self._log_dir, f"steer_test_{stamp}_{self.frame}.csv")
    self._log(f"StandstillSteerTest: start dir={direction} cap={self.cap_deg:.0f} torque={self.max_torque:.0f} " +
              f"targets={self.targets} csv={self.csv_path}")

  def _time_left(self) -> float:
    return TIMEOUT_S - (self.now_nanos - self.start_nanos) * 1e-9

  def _step(self, CS) -> SteerCommand | None:
    event = ""
    elapsed = (self.frame - self.phase_frame) * DT_CTRL
    if self.phase == self.TORQUE_RAMP:
      self.torque = min(self.max_torque, self.torque + self.max_torque * DT_CTRL / TORQUE_RAMP_S)
      if self.torque >= self.max_torque:
        self.phase, self.phase_frame = self.LADDER, self.frame
        event = "ladder"
    elif self.phase == self.LADDER:
      last = len(self.targets) - 1
      return_needed = abs(self.cmd) / RATE_DEG_S + FINAL_HOLD_S + RETURN_MARGIN_S
      if self.target_idx != last and self._time_left() <= return_needed:
        # Time budget: never let the hard timeout drop torque with the wheel far off center.
        self.target_idx, self.phase_frame = last, self.frame
        event = "early_return"
        self._log(f"StandstillSteerTest: early return from {self.cmd:.0f}")
      target = self.targets[self.target_idx]
      if self.cmd != target:
        self.cmd += _clip(target - self.cmd, -MAX_RATE_DEG_PER_FRAME, MAX_RATE_DEG_PER_FRAME)
        if abs(self.cmd - target) < 1e-9:
          self.cmd = target
          self.phase_frame = self.frame
          event = f"reached:{target:.0f}"
          self._log(f"StandstillSteerTest: reached {target:.0f} meas={CS.out.steeringAngleDeg:.1f}")
      elif self.target_idx == last:
        self.phase, self.phase_frame = self.FINAL_HOLD, self.frame
        event = "final_hold"
      elif elapsed >= HOLD_S:
        self.target_idx += 1
        self.phase_frame = self.frame
        event = f"next:{self.targets[self.target_idx]:.0f}"
    elif self.phase == self.FINAL_HOLD:
      if elapsed >= FINAL_HOLD_S:
        self.end("done", CS)
        return None
    return self._emit(CS, event)

  def _emit(self, CS, event: str) -> SteerCommand:
    # Final guard: the command never exceeds the cap, the host hard cap or the torque cap.
    limit = min(self.cap_deg, HARD_CAP_DEG)
    self.cmd = _clip(self.cmd, -limit, limit)
    self.torque = _clip(self.torque, 0.0, min(self.max_torque, HARD_MAX_TORQUE))
    self._record(CS, event)
    return SteerCommand(self.cmd, self.torque)

  def _record(self, CS, event: str):
    if len(self.rows) >= MAX_ROWS:
      return
    out = CS.out
    target = self.targets[self.target_idx] if self.targets else 0.0
    self.rows.append((
      self.frame, f"{(self.now_nanos - self.start_nanos) * 1e-9:.3f}", self.phase, f"{target:.1f}", f"{self.cmd:.2f}",
      f"{out.steeringAngleDeg:.2f}", f"{self.cmd - out.steeringAngleDeg:.2f}", f"{out.steeringRateDeg:.1f}",
      f"{self.torque:.0f}", f"{out.steeringTorque:.0f}", f"{out.steeringTorqueEps:.1f}", int(out.steeringPressed),
      _mdps(CS, "LKA_ACTIVE"), _mdps(CS, "LFA2_ACTIVE"), _mdps(CS, "LKA_FAULT"), _mdps(CS, "LFA2_FAULT"),
      int(out.steerFaultTemporary), int(out.steerFaultPermanent), f"{out.vEgoRaw:.3f}", int(out.standstill),
      int(out.brakePressed), str(out.gearShifter), int(out.doorOpen), int(out.seatbeltUnlatched), event,
    ))

  def end(self, reason: str, CS=None):
    """End the run (done or abort): hand the wheel back, latch, clear the arming param, save the CSV."""
    if not self.active:
      return
    self.last_end = reason
    rows, path = self.rows, self.csv_path
    try:
      if CS is not None:
        self.phase = f"end:{reason}"
        self.torque = 0.0
        self._record(CS, f"end:{reason}")
    except Exception:
      pass
    self._reset_run()
    self.latched = True
    self._log(f"StandstillSteerTest: end reason={reason} rows={len(rows)} csv_target={path}")
    try:
      self._clear_arm()
    except Exception as e:
      self._log(f"StandstillSteerTest: could not clear arm param: {e}")
    try:
      self._save_rows(path, rows)
    except Exception as e:
      self._log(f"StandstillSteerTest: could not save csv: {e}")
