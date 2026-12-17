"""Lane-centre shadow estimator: how far left or right of its lane centre the car persistently drives under openpilot.

Measures, never steers. Per model frame it decides whether the lane is unambiguous enough to measure (`Gate`), groups
eligible frames into disjoint 1 s windows (`Windows`) and folds each window's median into a slow, bounded, persistent
estimate (`Learner`), with the correction a later active mode would propose (`proposed_trim`, never applied here).

Two rulers, one decision. The model's lane lines give the offset in the frame the controller steers by. The front
camera's own lines (CAN 0x1B5, oem.py) are an independent check: a window is learned only when both see the car on the
same side within DISAGREE_MAX of each other. When they disagree learning stops; neither is picked as the winner.

Signs: offsets are metres, + right of the lane centre (the car right of centre). A trim is a path shift, + right, so it
opposes the offset. Everything starts at zero with no confidence.

Reference: the old fork's LaneKeepTrim (67bf2d17e) for the lane gates (both lines confident and narrow, plausible width
at the car and ahead, a lane centre that does not jump, holds after signals and driver torque, finite checks). Its
transient 0.30 m trigger and curvature output are not used: this measures a persistent bias instead.
"""
import math
from dataclasses import dataclass, field

import numpy as np

from openpilot.oniq.lanecenter import oem as oem_mod

VERSION = 1

# --- gate (initial shadow thresholds, .work/handoffs/oniqpilot-lane-center-report.md section 5)
V_MIN = 40 / 3.6            # m/s
V_MAX = 100 / 3.6
PROB_MIN = 0.9              # both inner lines
STD_MAX = 0.2               # m, both inner lines
WIDTH_MIN = 2.7             # m, at the car and ahead
WIDTH_MAX = 4.3
LOOKAHEAD_T = 1.5           # s; width ahead is checked this far ahead, clipped to LOOKAHEAD_MIN..MAX m
LOOKAHEAD_MIN = 12.0
LOOKAHEAD_MAX = 30.0
CURVATURE_MAX = 1e-3        # 1/m, model desired curvature and the camera's line curvature: straights only
CENTER_JUMP_MAX = 0.25      # m per frame: a larger lane-centre jump means a line was swapped
CENTER_FRAMES = 10          # 0.5 s of lane-centre history before trusting it
SIGNAL_HOLD_S = 3.0         # after a blinker, lane change or desire
STEER_HOLD_S = 1.0          # after driver torque
INPUT_FRESH_S = 0.1         # carState / carControl must be this recent at the model frame
CAL_FRESH_S = 1.0           # extrinsicsCalibration is 4 Hz
GAP_S = 0.125               # model frames are 0.05 s apart: one missed frame (0.10 s) is not a gap, two (0.15 s) are;
                            # the boundary is midway so neither float rounding nor publish jitter decides it
DISAGREE_MAX = 0.10         # m, |camera - model| offset
SIGN_DEADBAND = 0.03        # m: outside it both rulers must put the car on the same side

# --- windows
DT = 0.05                   # s, model frame period
WARMUP_FRAMES = 40          # 2 s of continuous eligibility before the first window of a run
WINDOW_FRAMES = 20          # 1 s
SOFT_MISS_FRAMES = 5        # a lane-quality lapse this short keeps the run (frames skipped, not counted)
SOFT_REASONS = ("lines", "width", "oemMissing")  # a dip in line confidence or a late camera frame, nothing more
WINDOW_SPREAD_MAX = 0.10    # m, P90 - P10 of the model offset inside a window: the car was wandering, not holding
OFFSET_MAX = 0.25           # m, bound on a window median and on the estimate

# --- learner
TAU_WINDOWS = 600           # a running mean for the first 10 valid minutes, then an exponential one with this horizon
CORR_WINDOWS = 5            # neighbouring 1 s windows are correlated: about one independent sample per 5 s
HUBER_MIN = 0.03            # m, once there are HUBER_AFTER windows a window counts at most this far (or 3 sd) from the mean
HUBER_AFTER = 30
CONFIDENT_WINDOWS = 120     # 2 valid minutes
CONFIDENT_RUNS = 3          # from at least three separate stretches of road
CONFIDENT_SE = 0.02         # m, standard error of the mean
TRIM_DEADBAND = 0.03        # m: smaller biases are left alone
TRIM_MAX = 0.05             # m: first active trial bound (report: +-5 cm); the estimate itself is bounded by OFFSET_MAX
TRIM_RATE = 0.001           # m per accepted window (0.1 cm per valid second)
HALF_LIFE_DAYS = 30.0       # stored confidence and trim fade without fresh evidence
RPY_RESET = math.radians(0.5)  # a calibration this far (pitch or yaw) from the one the estimate was learned under

# Reasons, in the order of LaneCenterShadow.Reason in cereal/custom.capnp (a frame reports the first that applies).
REASONS = ("ok", "inactive", "steering", "signal", "speed", "calibration", "stale", "lines", "width", "curve",
           "laneJump", "oemMissing", "oemInvalid", "disagree", "warmup", "notFinite", "gap", "error")
WINDOW_RESULTS = ("none", "accepted", "unsteady", "saturated")

# calibration status, values of log.ExtrinsicsCalibration.Status
CAL_UNCALIBRATED, CAL_CALIBRATED, CAL_INVALID, CAL_RECALIBRATING = 0, 1, 2, 3


@dataclass
class Frame:
  """One model frame and the newest of everything else logged at or before it."""
  t: float                     # s
  line_x: np.ndarray           # m
  left_y: np.ndarray           # laneLines[1].y, m, + right
  right_y: np.ndarray          # laneLines[2].y
  left_prob: float
  right_prob: float
  left_std: float
  right_std: float
  model_curvature: float       # action.desiredCurvature, 1/m
  lane_change: bool            # modelV2.meta laneChangeState not off
  model_valid: bool = True     # modelV2's Event.valid
  v_ego: float = math.nan
  steering_pressed: bool = False
  blinker: bool = False
  lat_active: bool = False
  inputs_age: float = math.inf  # s, the older of carState and carControl
  cs_age: float = math.inf     # s, carState alone (inf when absent or marked invalid)
  cc_age: float = math.inf
  cal_status: int | None = None
  cal_age: float = math.inf
  rpy: tuple[float, float, float] | None = None
  oem: oem_mod.OemLanes | None = None


def model_offset(f: Frame) -> float:
  """Where the car sits in the model's lane, m, + right of centre (nan when the lines are not finite)."""
  if len(f.left_y) == 0 or len(f.right_y) == 0:
    return math.nan
  return -(float(f.left_y[0]) + float(f.right_y[0])) / 2.0


def pose(f: Frame) -> tuple[float, float, float] | None:
  """The calibrated camera pose, or None when the frame carries no pose of three finite angles: such a frame is not
  learned from (the gate) and takes no part in the reset decision (LaneCenterShadow._calibration)."""
  if f.rpy is None or len(f.rpy) != 3 or not all(map(math.isfinite, f.rpy)):
    return None
  return f.rpy


def lookahead(v_ego: float) -> float:
  return float(np.clip(v_ego * LOOKAHEAD_T, LOOKAHEAD_MIN, LOOKAHEAD_MAX))


class Gate:
  """Per-frame eligibility with the holds and the lane-centre history that need memory between frames."""

  def __init__(self):
    self.since_signal = math.inf
    self.since_steer = math.inf
    self.centers: list[float] = []
    self.last_t: float | None = None

  def check(self, f: Frame, offset: float, oem_offset: float, oem_problem: str | None) -> str:
    dt = math.inf if self.last_t is None else f.t - self.last_t
    self.last_t = f.t
    gap = not (0.0 < dt < GAP_S)
    # After a gap, the first frame or an invalid model frame, nothing shows that a signal or a driver's hand did not
    # happen meanwhile, and the lane-centre history is broken. Without a fresh carState the blinker and the driver's
    # torque are unknown, so the holds start over too.
    broken = gap or not f.model_valid
    no_cs = not (f.cs_age <= INPUT_FRESH_S)
    self.since_signal = 0.0 if (broken or no_cs or f.blinker or f.lane_change) else self.since_signal + dt
    self.since_steer = 0.0 if (broken or no_cs or f.steering_pressed) else self.since_steer + dt
    if broken or not math.isfinite(offset):
      self.centers = []
    if f.model_valid and math.isfinite(offset):
      self.centers = (self.centers + [-offset])[-CENTER_FRAMES:]

    if gap:
      return "gap"
    if not f.model_valid:
      return "stale"
    if f.cal_status != CAL_CALIBRATED or f.cal_age > CAL_FRESH_S or pose(f) is None:
      return "calibration"
    if f.inputs_age > INPUT_FRESH_S:
      return "stale"
    if not f.lat_active:
      return "inactive"
    if self.since_steer < STEER_HOLD_S:
      return "steering"
    if self.since_signal < SIGNAL_HOLD_S:
      return "signal"
    if not (V_MIN <= f.v_ego <= V_MAX):
      return "speed"
    nums = (offset, f.left_prob, f.right_prob, f.left_std, f.right_std, f.model_curvature, f.v_ego)
    shapes = len(f.line_x) == len(f.left_y) == len(f.right_y) >= 2
    if not shapes or not all(math.isfinite(x) for x in nums) or not all(np.all(np.isfinite(a)) for a in (f.line_x, f.left_y, f.right_y)):
      return "notFinite"
    if min(f.left_prob, f.right_prob) < PROB_MIN or max(f.left_std, f.right_std) > STD_MAX:
      return "lines"
    ahead = lookahead(f.v_ego)
    width_near = float(f.right_y[0] - f.left_y[0])
    width_ahead = float(np.interp(ahead, f.line_x, f.right_y) - np.interp(ahead, f.line_x, f.left_y))
    if not (WIDTH_MIN < width_near < WIDTH_MAX and WIDTH_MIN < width_ahead < WIDTH_MAX):
      return "width"
    if abs(f.model_curvature) >= CURVATURE_MAX:
      return "curve"
    if len(self.centers) < CENTER_FRAMES or np.max(np.abs(np.diff(self.centers))) > CENTER_JUMP_MAX:
      return "laneJump"
    if oem_problem == "missing":
      return "oemMissing"
    if oem_problem is not None:
      return "oemInvalid"
    assert f.oem is not None
    if not (WIDTH_MIN < f.oem.width < WIDTH_MAX) or abs(f.oem.curvature) >= CURVATURE_MAX:
      return "oemInvalid"
    if abs(oem_offset - offset) > DISAGREE_MAX:
      return "disagree"
    if min(abs(oem_offset), abs(offset)) > SIGN_DEADBAND and (oem_offset > 0) != (offset > 0):
      return "disagree"
    return "ok"


@dataclass
class Window:
  model: float     # median model offset, m
  oem: float       # median camera offset, m
  spread: float    # P90 - P10 of the model offset, m


class Windows:
  """Disjoint 1 s windows of eligible frames, after WARMUP_FRAMES of unbroken eligibility.

  Once the warm-up is complete, a lapse of at most SOFT_MISS_FRAMES in a lane-quality gate (SOFT_REASONS: a line's
  confidence or width dipping, the camera missing a frame) skips those frames but keeps the run; anything else (a
  disagreement, a bad camera frame, a curve, a driver), a longer lapse, or any lapse during the warm-up discards the
  partial window and starts the warm-up again. On the logged drives (routes 9/11/13) the allowance takes the windows
  from 48/27/21 to 83/33/38, estimates -10.8/-7.4/-5.1 -> -10.7/-6.0/-4.8 cm."""

  def __init__(self):
    self.run_frames = 0
    self.misses = 0
    self.model: list[float] = []
    self.oem: list[float] = []

  def restart(self) -> None:
    self.run_frames = self.misses = 0
    self.model, self.oem = [], []

  @property
  def running(self) -> bool:
    return self.run_frames > 0

  def add(self, reason: str, offset: float, oem_offset: float) -> tuple[str, Window | None]:
    """Returns (result, window): result is "warmup" during the first WARMUP_FRAMES of a run, else a WINDOW_RESULTS name."""
    if reason != "ok":
      if reason in SOFT_REASONS and self.run_frames >= WARMUP_FRAMES and self.misses < SOFT_MISS_FRAMES:
        self.misses += 1  # the warm-up must be one unbroken eligible stretch; only a run past it may skip frames
      else:
        self.restart()
      return "none", None
    self.misses = 0
    self.run_frames += 1
    if self.run_frames <= WARMUP_FRAMES:
      return "warmup", None
    self.model.append(offset)
    self.oem.append(oem_offset)
    if len(self.model) < WINDOW_FRAMES:
      return "none", None
    m = np.asarray(self.model)
    w = Window(float(np.median(m)), float(np.median(self.oem)), float(np.percentile(m, 90) - np.percentile(m, 10)))
    self.model, self.oem = [], []
    if w.spread > WINDOW_SPREAD_MAX:
      return "unsteady", None
    if abs(w.model) > OFFSET_MAX:
      return "saturated", None
    return "accepted", w


@dataclass
class Learner:
  """The persistent estimate. `n` is the (decayed) number of accepted windows behind it."""
  mean: float = 0.0           # model offset, m, + right
  var: float = 0.0            # of window medians, m^2
  mean_oem: float = 0.0       # camera offset over the same windows, m
  n: float = 0.0
  runs: int = 0
  valid_seconds: float = 0.0
  trim: float = 0.0           # proposed path shift, m, + right; shadow: never applied
  rpy: tuple[float, float, float] | None = None
  resets: int = 0
  _run_open: bool = field(default=False, repr=False)

  @property
  def sd(self) -> float:
    return math.sqrt(max(self.var, 0.0))

  @property
  def se(self) -> float:
    if self.n <= 0:
      return math.inf
    return self.sd / math.sqrt(max(self.n / CORR_WINDOWS, 1.0))

  @property
  def confident(self) -> bool:
    return self.n >= CONFIDENT_WINDOWS and self.runs >= CONFIDENT_RUNS and self.se <= CONFIDENT_SE

  def reset(self) -> None:
    resets = self.resets + 1
    self.__init__()  # type: ignore[misc]
    self.resets = resets

  def end_run(self) -> None:
    self._run_open = False

  def add(self, w: Window, rpy: tuple[float, float, float] | None) -> None:
    if not self._run_open:
      self.runs += 1
      self._run_open = True
    x = w.model
    if self.n >= HUBER_AFTER:
      limit = max(3.0 * self.sd, HUBER_MIN)
      x = self.mean + float(np.clip(x - self.mean, -limit, limit))
    self.n += 1.0
    k = min(self.n, TAU_WINDOWS)
    delta = x - self.mean
    self.mean = float(np.clip(self.mean + delta / k, -OFFSET_MAX, OFFSET_MAX))
    self.var = self.var + (delta * (x - self.mean) - self.var) / k if self.n > 1 else 0.0
    self.mean_oem += (w.oem - self.mean_oem) / k
    self.valid_seconds += WINDOW_FRAMES * DT
    self.rpy = rpy
    target = 0.0
    if self.confident and abs(self.mean) >= TRIM_DEADBAND:
      target = float(np.clip(-self.mean, -TRIM_MAX, TRIM_MAX))
    self.trim = float(np.clip(target, self.trim - TRIM_RATE, self.trim + TRIM_RATE))

  # --- persistence (Params LaneCenterShadowState, JSON)
  def to_dict(self, now_wall: float) -> dict:
    return {"version": VERSION, "mean": self.mean, "var": self.var, "mean_oem": self.mean_oem, "n": self.n,
            "runs": self.runs, "valid_seconds": self.valid_seconds, "trim": self.trim,
            "rpy": list(self.rpy) if self.rpy is not None else None, "resets": self.resets, "saved_at": now_wall}

  @classmethod
  def from_dict(cls, d, now_wall: float) -> "Learner":
    """A stored record, decayed for its age; a malformed, incompatible or out-of-range one gives a fresh learner."""
    try:
      if not isinstance(d, dict) or d.get("version") != VERSION:
        return cls()
      nums = {k: float(d[k]) for k in ("mean", "var", "mean_oem", "n", "valid_seconds", "trim", "saved_at")}
      runs, resets = int(d["runs"]), int(d.get("resets", 0))
      rpy = None if d.get("rpy") is None else tuple(float(x) for x in d["rpy"])
      if not all(math.isfinite(v) for v in nums.values()) or (rpy is not None and (len(rpy) != 3 or not all(map(math.isfinite, rpy)))):
        return cls()
      if abs(nums["mean"]) > OFFSET_MAX or abs(nums["trim"]) > TRIM_MAX or nums["n"] < 0 or nums["var"] < 0 or runs < 0:
        return cls()
    except (KeyError, TypeError, ValueError):
      return cls()
    days = max(now_wall - nums["saved_at"], 0.0) / 86400.0  # a clock that went backwards does not add confidence
    fade = 0.5 ** (days / HALF_LIFE_DAYS)
    return cls(mean=nums["mean"], var=nums["var"], mean_oem=nums["mean_oem"], n=nums["n"] * fade, runs=runs,
               valid_seconds=nums["valid_seconds"], trim=nums["trim"] * fade, rpy=rpy, resets=resets)  # type: ignore[arg-type]


@dataclass
class Output:
  model_offset: float = math.nan
  oem_offset: float = math.nan
  reason: str = "gap"
  window: str = "none"
  estimate: float = 0.0
  estimate_oem: float = 0.0
  estimate_se: float = math.inf
  estimate_valid: bool = False
  windows: float = 0.0
  runs: int = 0
  valid_seconds: float = 0.0
  proposed_trim: float = 0.0
  applied_trim: float = 0.0   # always 0: nothing here steers
  resets: int = 0

  @property
  def eligible(self) -> bool:
    return self.reason == "ok"


class LaneCenterShadow:
  """Frame in, Output out. The daemon and the replay tool both drive this, so they cannot disagree."""

  def __init__(self, learner: Learner | None = None):
    self.gate = Gate()
    self.windows = Windows()
    self.learner = learner if learner is not None else Learner()
    self.generation = 0  # bumped on every change to the learner; the daemon saves when it is ahead of the last save

  def changed(self) -> None:
    self.generation += 1

  def _calibration(self, f: Frame) -> None:
    """A restarted calibration (uncalibrated, recalibrating) or a different one than the estimate was learned under
    wipes the estimate, and the frames waiting in the current window with it: they were all under the old pose."""
    if f.cal_status is None or f.cal_age > CAL_FRESH_S:
      return
    restarted = f.cal_status in (CAL_UNCALIBRATED, CAL_RECALIBRATING)
    rpy, learned = pose(f), self.learner.rpy
    moved = (f.cal_status == CAL_CALIBRATED and rpy is not None and learned is not None and
             max(abs(rpy[1] - learned[1]), abs(rpy[2] - learned[2])) > RPY_RESET)
    if (restarted and (self.learner.n > 0 or self.learner.rpy is not None)) or moved:
      self.learner.reset()
      self.windows.restart()
      self.changed()

  def step(self, f: Frame) -> Output:
    self._calibration(f)
    offset = model_offset(f)
    oem_problem = oem_mod.problem(f.oem, f.t)
    oem_offset = f.oem.offset if f.oem is not None and oem_problem != "missing" else math.nan
    reason = self.gate.check(f, offset, oem_offset, oem_problem)
    result, w = self.windows.add(reason, offset, oem_offset)
    if result == "warmup":
      reason, result = "warmup", "none"
    if not self.windows.running:
      self.learner.end_run()
    if w is not None:
      self.learner.add(w, f.rpy)
      self.changed()
    L = self.learner
    return Output(model_offset=offset, oem_offset=oem_offset, reason=reason, window=result, estimate=L.mean,
                  estimate_oem=L.mean_oem, estimate_se=L.se, estimate_valid=L.confident, windows=L.n, runs=L.runs,
                  valid_seconds=L.valid_seconds, proposed_trim=L.trim, applied_trim=0.0, resets=L.resets)
