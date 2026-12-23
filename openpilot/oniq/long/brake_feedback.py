"""Brake feedback (oniq): when the car brakes less than openpilot asked, ask for the missing part.

The Ioniq 9 normally delivers its request (60 archive segments, 12-19 to 12-22: median shortfall 0.02 m/s^2 up to 2 m/s^2), but
now and then it does not, and nothing announces it: behind a bus on 2026-12-23 it gave about 80% of the request about 0.6 s late
for 6 s, and the driver had to brake.

The measured deceleration is compared with the weakest plan request of the last WINDOW seconds. A brake that is only late has
reached that request by then, so a delay up to WINDOW does not wind the correction up; a brake that stays weak does. The plan's
request is the target, not the request with the correction in it, so braking harder than the plan gives the correction back.
The correction only adds braking, up to CAP and never more than the plan itself asks for, and fades out in the last walking-speed
metres.

The measurement is wheel speed only. When the speed jumps (the speed filter was reset) or the car brakes far harder than asked
(its own emergency braking), the correction is cleared and a new one needs a full WINDOW of requests. A raw speed that stands
still while braking is asked is either frozen or a steady speed within one wheel speed step (a weak brake that just balances a
downhill), so nothing more is learned; if it lasts, the correction is released without a step.

Param `OniqBrakeFeedback` (BOOL, default 1) is a debug switch without a menu entry, read once when controlsd starts. Only a stored
"0" turns it off.

Each time it acts, one `oniq_brake_feedback` event goes to the log when it ends: how long, how much, what was asked and measured,
and how it ended.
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
EASED = 0.1  # m/s^2; the plan has eased when it asks for less than the firmest recent request by more than this
FADE_SPEED = (0.0, 1.5)  # m/s; none below, full above
APPLY_JERK = 0.8  # m/s^3
RELEASE_JERK = 1.5  # m/s^3
FROZEN_TIME = 0.3  # s of exactly the same raw speed while braking is asked: learn nothing more
FROZEN_RELEASE = 1.0  # s; and give the correction back
FROZEN_LEAK = 0.5  # m/s^3; slowly, because a balanced car speeds up again as soon as it is given back
FROZEN_SPEED = 0.5  # m/s; below this the car may really be standing
SPEED_JUMP = 0.5  # m/s in one frame; no car does that, the speed filter was reset
CAR_BRAKES = 1.0  # m/s^2 harder than every request in the window: the car brakes by itself
LOG_FROM = 0.05  # m/s^2; smaller corrections are not logged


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
    self.episode: dict | None = None  # the running correction, for the log
    self.reset()

  @classmethod
  def create(cls, CP) -> 'BrakeFeedback | None':
    if not CP.openpilotLongitudinalControl or CP.carFingerprint != HYUNDAI.HYUNDAI_IONIQ_9:
      return None
    return cls() if feedback_enabled() else None

  def reset(self, why: str = "off"):
    episode, self.episode = self.episode, None
    self.asked.clear()
    self.v_last: float | None = None
    self.v_raw: float | None = None
    self.same_raw = 0  # frames with the same raw speed
    self.accel: float | None = None  # low-passed measured acceleration
    self.shortfall = 0.0  # learned missing deceleration, positive
    self.before_easing = 0.0  # the shortfall when the plan last began to ease
    self.added = 0.0  # added to the request, never positive
    self._log_end(episode, why)

  def _fault(self, request: float, v_ego: float, v_raw: float, a_ego: float) -> str | None:
    if not all(map(math.isfinite, (request, v_ego, v_raw, a_ego))):
      return "bad input"
    self.same_raw = self.same_raw + 1 if v_raw == self.v_raw and v_ego > FROZEN_SPEED and request < END_REQUEST else 0
    jump = self.v_last is not None and abs(v_ego - self.v_last) > SPEED_JUMP
    self.v_last, self.v_raw = v_ego, v_raw
    if jump:
      return "speed jump"
    return None

  def update(self, request: float, v_ego: float, v_raw: float, a_ego: float, limit: float) -> float:
    """The plan's request plus the correction. Call every frame while openpilot controls the speed, reset() otherwise."""
    fault = self._fault(request, v_ego, v_raw, a_ego)
    if fault is not None:
      self.reset(fault)
      return request
    self.accel = a_ego if self.accel is None else self.accel + (a_ego - self.accel) * self.dt / DECEL_TAU

    frozen = self.same_raw * self.dt
    if request > END_REQUEST or frozen >= FROZEN_RELEASE:
      self.shortfall = max(0.0, self.shortfall - (LEAK if request > END_REQUEST else FROZEN_LEAK) * self.dt)
    elif len(self.asked) == self.asked.maxlen:
      answered = list(self.asked)[:-self.settle]
      short = self.accel - max(*answered, request) - DEAD_BAND
      over = min(answered) - self.accel
      if min(*self.asked, request) - self.accel > CAR_BRAKES:
        self.reset("car brakes itself")
        return request
      if short > 0.0 and request < START_REQUEST:
        if frozen < FROZEN_TIME:
          self.shortfall = min(CAP, self.shortfall + GAIN_UP * min(short, MAX_ERROR) * self.dt)
      elif over > 0.0:
        self.shortfall = max(0.0, self.shortfall - GAIN_DOWN * over * self.dt)

      firmest = min(self.asked)
      if request <= firmest + EASED:
        self.before_easing = self.shortfall
      elif self.accel < request:
        # The brake still answers the firmer request. Give back the part that went with it, and keep the rest until it has answered.
        keep = self.before_easing * request / firmest
        self.shortfall = min(self.shortfall, max(keep, self.shortfall - GAIN_DOWN * (request - self.accel) * self.dt))

    if request >= 0.0:  # the plan has stopped braking
      self.shortfall = self.added = 0.0
    headroom = max(0.0, request - limit)  # nothing is learned that could not be sent
    self.shortfall = min(self.shortfall, headroom)
    fade = min(1.0, max(0.0, (v_ego - FADE_SPEED[0]) / (FADE_SPEED[1] - FADE_SPEED[0])))
    target = -fade * self.shortfall
    self.added = min(0.0, max(self.added - APPLY_JERK * self.dt, min(self.added + RELEASE_JERK * self.dt, target)))
    self.added = max(self.added, -headroom, min(0.0, request))  # never more than the plan itself asks for
    self.asked.append(request)
    self._log(request, v_ego, a_ego)
    return request + self.added

  def _log(self, request: float, v_ego: float, a_ego: float):
    if self.episode is None:
      if self.added > -LOG_FROM:
        return
      self.episode = {'frames': 0, 'peak': 0.0, 'v_start': v_ego, 'request_sum': 0.0, 'accel_sum': 0.0}
    ep = self.episode
    ep['frames'] += 1
    ep['request_sum'] += request
    ep['accel_sum'] += a_ego
    ep['v_end'], ep['accel_end'] = v_ego, a_ego
    if self.added < ep['peak']:
      ep['peak'], ep['request_at_peak'], ep['accel_at_peak'] = self.added, request, self.accel
    if self.added == 0.0:
      self.episode = None
      self._log_end(ep, "released")

  def _log_end(self, ep: dict | None, why: str):
    if ep is None:
      return
    n = ep['frames']
    fields = {'added_peak': ep['peak'], 'request_at_peak': ep['request_at_peak'], 'accel_at_peak': ep['accel_at_peak'],
              'request_mean': ep['request_sum'] / n, 'accel_mean': ep['accel_sum'] / n, 'v_start': ep['v_start'], 'v_end': ep['v_end'],
              'accel_end': ep['accel_end'], 'seconds': n * self.dt}
    try:
      cloudlog.event("oniq_brake_feedback", end=why, **{k: round(float(v), 2) for k, v in fields.items()})
    except Exception:  # a log line never stops the control loop
      pass
