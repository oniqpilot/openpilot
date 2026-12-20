"""Lower-only Ioniq 9 camera candidate, in SI units except for posted limits."""
import time

MAX_DECEL = 1.2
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
    if speed < target:
      accel = (target - speed) * 0.8
    else:
      accel = -min(MAX_DECEL, (speed ** 2 - target ** 2) / (2 * remaining), (speed - target) * 0.9)
    cap = accel if cap is None else min(cap, accel)
  return cap


class SpeedCameraSlowdown:
  def __init__(self, navi):
    self.navi = navi
    self.cap = None

  @classmethod
  def create(cls, CP):
    if not CP.openpilotLongitudinalControl or getattr(CP, "carFingerprint", "") != "HYUNDAI_IONIQ_9":
      return None
    from openpilot.oniq.long.stop_params import stop_feature_enabled
    if not stop_feature_enabled("SpeedCameraSlowdown"):
      return None
    from openpilot.cereal import messaging
    return cls(messaging.SubMaster(["oniqNavi"]))

  def update(self, sm, speed, previous, dt, reset):
    self.navi.update(0)
    if reset or not sm.all_checks(["carControl", "carState"]) or not sm["carControl"].longActive or sm["carState"].gasPressed:
      self.cap = None
      return None
    goal = None
    if self.navi.valid["oniqNavi"] and self.navi.alive["oniqNavi"]:
      goal = desired_accel(self.navi["oniqNavi"], time.monotonic_ns(), speed)
    return self.step(goal, previous, dt)

  def step(self, goal, previous, dt):
    delta = JERK * dt
    if goal is None:
      # Release only if our candidate actually governed the last frame.
      self.cap = self.cap + delta if self.cap is not None and previous >= self.cap - 1e-5 and self.cap < 2.0 else None
    else:
      start = max(previous, 0.0) if self.cap is None else self.cap
      # When the lead brakes harder, let that controller own the recovery.
      if previous < start and goal < start:
        start = max(previous, goal)
      self.cap = max(-MAX_DECEL, start - delta, min(goal, start + delta))
    return self.cap
