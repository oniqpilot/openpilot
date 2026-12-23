"""Brake feedback (oniq): when the car brakes less than openpilot asked, ask for the missing part.

The Ioniq 9 normally delivers its request (60 archive segments, 12-19 to 12-22: median shortfall 0.02 m/s^2 up to 2 m/s^2), but
now and then it does not, and nothing announces it: behind a bus on 2026-12-23 it gave about 80% of the request about 0.6 s late
for 6 s, and the driver had to brake.

The measured deceleration is compared with the weakest plan request of the last WINDOW seconds. A brake that is only late has
reached that request by then, so a delay up to WINDOW does not wind the correction up; a brake that stays weak does. The plan's
request is the target, not the request with the correction in it, so braking harder than the plan gives the correction back.
The correction only adds braking, up to CAP, and fades out in the last walking-speed metres.

Param `OniqBrakeFeedback` (BOOL, default 1) is a debug switch without a menu entry, read once when controlsd starts. Only a stored
"0" turns it off.
"""
import math
from collections import deque

from opendbc.car.hyundai.values import CAR as HYUNDAI
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog

PARAM = "OniqBrakeFeedback"

WINDOW = 0.8  # s; a brake this late is not counted as weak
SETTLE = 0.1  # s; the newest requests, which no brake can have answered yet
DECEL_TAU = 0.2  # s; low-pass of the measured deceleration (bumps)
DEAD_BAND = 0.1  # m/s^2
GAIN_UP = 1.8  # 1/s
GAIN_DOWN = 2.5  # 1/s; giving braking back is quicker than adding it
MAX_ERROR = 0.4  # m/s^2; a larger difference is more likely a bump than a weak brake, so it counts as this much
CAP = 0.7  # m/s^2; most braking added
START_REQUEST = -0.35  # m/s^2; the correction grows only for requests firmer than this
END_REQUEST = -0.15  # m/s^2; and leaks away for requests lighter than this
LEAK = 2.0  # m/s^3
FADE_SPEED = (0.0, 1.5)  # m/s; none below, full above
APPLY_JERK = 0.8  # m/s^3
RELEASE_JERK = 1.5  # m/s^3


def feedback_enabled() -> bool:
  try:
    return Params().get(PARAM) is not False
  except Exception as exc:
    cloudlog.warning(f"{PARAM} stays on, Params read failed ({type(exc).__name__}): {exc}")
    return True


class BrakeFeedback:
  def __init__(self, dt: float = DT_CTRL):
    self.dt = dt
    self.settle = int(round(SETTLE / dt))
    self.asked: deque[float] = deque(maxlen=int(round(WINDOW / dt)))
    self.reset()

  @classmethod
  def create(cls, CP) -> 'BrakeFeedback | None':
    if not CP.openpilotLongitudinalControl or CP.carFingerprint != HYUNDAI.HYUNDAI_IONIQ_9:
      return None
    return cls() if feedback_enabled() else None

  def reset(self):
    self.asked.clear()
    self.accel: float | None = None  # low-passed measured acceleration
    self.shortfall = 0.0  # learned missing deceleration, positive
    self.added = 0.0  # added to the request, never positive

  def update(self, request: float, v_ego: float, a_ego: float) -> float:
    """The plan's request plus the correction. Call every frame while openpilot controls the speed, reset() otherwise."""
    if not all(map(math.isfinite, (request, v_ego, a_ego))):
      self.reset()
      return request
    self.accel = a_ego if self.accel is None else self.accel + (a_ego - self.accel) * self.dt / DECEL_TAU

    if request > END_REQUEST:
      self.shortfall = max(0.0, self.shortfall - LEAK * self.dt)
    elif len(self.asked) == self.asked.maxlen:
      answered = list(self.asked)[:-self.settle]
      short = self.accel - max(answered) - DEAD_BAND
      over = min(answered) - self.accel
      if short > 0.0 and request < START_REQUEST:
        self.shortfall = min(CAP, self.shortfall + GAIN_UP * min(short, MAX_ERROR) * self.dt)
      elif over > 0.0:
        self.shortfall = max(0.0, self.shortfall - GAIN_DOWN * over * self.dt)

    fade = min(1.0, max(0.0, (v_ego - FADE_SPEED[0]) / (FADE_SPEED[1] - FADE_SPEED[0])))
    target = -fade * self.shortfall
    self.added = min(0.0, max(self.added - APPLY_JERK * self.dt, min(self.added + RELEASE_JERK * self.dt, target)))
    self.asked.append(request)
    return request + self.added
