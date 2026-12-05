import math
import time
from functools import lru_cache

import capnp

from openpilot.cereal import car

CAR_STATE_MAX_AGE_NS = 250_000_000
UNRECOGNIZED_SPEED_LIMIT = 0.5  # m/s
CAR_SELECTION_HINT = "차량 미선택 — 하이오닉 앱에서 차량을 선택하세요"


@lru_cache(maxsize=1)
def _is_mock(raw: bytes) -> bool:
  try:
    with car.CarParams.from_bytes(raw) as cp:
      return cp.brand == "mock"
  except (capnp.KjException, ValueError):
    return False


def car_is_unrecognized(params) -> bool:
  # card writes the active fingerprint after manager clears CarParams at startup.
  # An empty selection can still auto-fingerprint a supported car.
  return bool(params is not None and (raw := params.get("CarParams")) and _is_mock(raw))


def car_state_fresh(sm, now_ns: int) -> bool:
  stamp = sm.logMonoTime["carState"]
  return bool(stamp and 0 <= now_ns - stamp <= CAR_STATE_MAX_AGE_NS)


def unrecognized_speed_allows_access(sm, now_ns: int) -> bool:
  if not car_state_fresh(sm, now_ns) or not sm.valid["carState"]:
    return True
  speed = sm["carState"].vEgo
  return not math.isfinite(speed) or speed <= UNRECOGNIZED_SPEED_LIMIT


def parked(valid, speed, gear) -> bool:
  return valid and math.isfinite(speed) and speed <= 0 and gear == "park"


def preview_allowed(ignition, fresh, valid, speed, gear):
  return parked(valid, speed, gear) if fresh else not ignition


def car_state_park_status(sm) -> bool | None:
  """Fresh Park verdict, or None if there is no current sample."""
  if not car_state_fresh(sm, time.monotonic_ns()):
    return None
  cs = sm["carState"]
  return parked(sm.valid["carState"], cs.vEgo, cs.gearShifter)


def car_state_parked(sm) -> bool:
  return car_state_park_status(sm) is True
