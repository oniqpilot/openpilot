"""Lower-only Ioniq 9 camera candidate, in SI units except for posted limits.

With a destination set the navigation reports a camera from 2 km away. There is no limit until the slowdown has to begin:
the speed allowed at a distance is the one from which COMFORT_DECEL still reaches the target BUFFER_M before the camera.
Nearer than NEAR_M the speed no longer rises above the target."""
import math
import time

PARAM = "SpeedCameraSlowdown"

MAX_DECEL = 1.2
COMFORT_DECEL = 0.5
EASE_GAIN = 0.25
NEAR_M = 400.0  # without a destination cameras are reported only from here on
JERK = 1.0
BUFFER_M = 85.0


def desired_accel(nav, now, speed):
  if not (nav.enabled and nav.version == 1 and not nav.error and 0 <= now - nav.ts <= 350_000_000 and
          nav.controlStamp > 0 and 0 <= now - nav.controlStamp <= 1_000_000_000):
    return None

  targets = []
  if 30 < nav.sectionKph <= 130:
    targets.append((nav.sectionKph, 0.0))
  cam = nav.controlCamera
  if cam.valid and cam.kind in (0, 1, 2) and 30 <= cam.kph <= 130 and 0 < cam.distance <= 2500:
    targets.append((cam.kph, cam.distance))

  cap = None
  for limit, distance in targets:
    target = (limit - 1) / 3.6
    # Reserve space for the jerk ramps. Taper the last m/s of excess speed.
    remaining = max(1.0, distance - BUFFER_M - speed * MAX_DECEL / JERK)
    taper = (speed - target) * 0.9
    allowed = math.sqrt(target ** 2 + 2 * COMFORT_DECEL * remaining)
    if speed > allowed:
      accel = -min(MAX_DECEL, (speed ** 2 - target ** 2) / (2 * remaining), taper)
    else:
      # The allowed speed falls at COMFORT_DECEL on the way there. Ease off toward it rather than speed up only to brake.
      accel = (allowed - speed) * EASE_GAIN - max(0.0, min(COMFORT_DECEL * speed / allowed, taper))
      if distance < NEAR_M:
        accel = min(accel, 0.0)  # near: no speeding up only to brake
      if speed < target:
        accel = max(accel, (target - speed) * 0.8)
    cap = accel if cap is None else min(cap, accel)
  return cap


class SpeedCameraSlowdown:
  def __init__(self, navi, enabled: bool = True):
    self.navi = navi
    self.enabled = enabled  # may change while driving; off releases like a camera that was passed
    self.cap = None

  @classmethod
  def create(cls, CP, settings=None):
    """settings: the values plannerd follows while driving; then built even when off, so it can be turned on."""
    if not CP.openpilotLongitudinalControl or getattr(CP, "carFingerprint", "") != "HYUNDAI_IONIQ_9":
      return None
    from openpilot.oniq.long.stop_params import stop_feature_enabled
    enabled = stop_feature_enabled(PARAM) if settings is None else settings[PARAM]
    if settings is None and not enabled:
      return None
    from openpilot.cereal import messaging
    return cls(messaging.SubMaster(["oniqNavi"]), enabled)

  def update(self, sm, speed, previous, dt, reset):
    if not self.enabled and self.cap is None:
      return None
    self.navi.update(0)
    if reset or not sm.all_checks(["carControl", "carState"]) or not sm["carControl"].longActive or sm["carState"].gasPressed:
      self.cap = None
      return None
    goal = None
    if self.enabled and self.navi.valid["oniqNavi"] and self.navi.alive["oniqNavi"]:
      goal = desired_accel(self.navi["oniqNavi"], time.monotonic_ns(), speed)
    return self.step(goal, previous, dt)

  def step(self, goal, previous, dt):
    delta = JERK * dt
    if goal is None:
      # Release only if our candidate actually governed the last frame.
      self.cap = self.cap + delta if self.cap is not None and previous >= self.cap - 1e-5 and self.cap < 2.0 else None
    else:
      start = max(previous, goal) if self.cap is None else self.cap  # a limit above the plan does not hold it back
      # When the lead brakes harder, let that controller own the recovery.
      if previous < start and goal < start:
        start = max(previous, goal)
      self.cap = max(-MAX_DECEL, start - delta, min(goal, start + delta))
    return self.cap
