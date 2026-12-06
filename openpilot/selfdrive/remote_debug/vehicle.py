"""Session admission only. Parked maintenance requires a separate verified-Park lease."""
import math
import time

DEVICE_STATE_MAX_AGE_NS = 2_500_000_000


def boot_time() -> float:
  return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def session_admissible(sm, ignition, car_state_fresh, now_ns: int) -> bool:
  stamp = sm.logMonoTime["deviceState"]
  if (not stamp or not sm.valid["deviceState"] or not 0 <= now_ns - stamp < DEVICE_STATE_MAX_AGE_NS
      or sm["deviceState"].started or ignition(sm) is not False):
    return False
  if car_state_fresh(sm, now_ns):
    car = sm["carState"]
    return (sm.valid["carState"] and math.isfinite(car.vEgo) and abs(car.vEgo) < 0.01
            and car.gearShifter == "park")
  # The owner confirms parked before pairing. card does not publish offroad.
  return True
