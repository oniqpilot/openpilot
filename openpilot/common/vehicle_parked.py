import math
import time

CAR_STATE_MAX_AGE_NS = 250_000_000


def parked(valid, speed, gear) -> bool:
  return valid and math.isfinite(speed) and speed <= 0 and gear == "park"


def preview_allowed(ignition, fresh, valid, speed, gear):
  return parked(valid, speed, gear) if fresh else not ignition


def car_state_park_status(sm) -> bool | None:
  """Fresh Park verdict, or None if there is no current sample."""
  stamp = sm.logMonoTime["carState"]
  if not stamp or not 0 <= time.monotonic_ns() - stamp <= CAR_STATE_MAX_AGE_NS:
    return None
  cs = sm["carState"]
  return parked(sm.valid["carState"], cs.vEgo, cs.gearShifter)


def car_state_parked(sm) -> bool:
  return car_state_park_status(sm) is True
