"""Fresh vehicle evidence for parked update operations: the Park verdict from carState and the ignition from pandaStates.

Ported from the 12.16 release line (common/vehicle_parked.py and selfdrive/hioniq/ignition.py). Every verdict needs a
current sample; a missing or stale one is "unknown" (None), never "parked".
"""
import math
import time
from collections.abc import Iterable
from functools import lru_cache
from typing import Protocol

import capnp
from opendbc.car.structs import car

from openpilot.cereal.services import SERVICE_LIST

CAR_STATE_MAX_AGE_NS = 250_000_000
UNRECOGNIZED_SPEED_LIMIT = 0.5  # m/s
PANDA_STATE_MAX_AGE_NS = int(10e9 / SERVICE_LIST["pandaStates"].frequency)


@lru_cache(maxsize=1)
def _is_mock(raw: bytes) -> bool:
  try:
    with car.CarParams.from_bytes(raw) as cp:
      return cp.brand == "mock"
  except (capnp.KjException, ValueError):
    return False


def car_is_unrecognized(params) -> bool:
  """card wrote a mock fingerprint: the car was not recognized (it reports no gear)."""
  return bool(params is not None and (raw := params.get("CarParams")) and _is_mock(raw))


def car_state_fresh(sm, now_ns: int) -> bool:
  stamp = sm.logMonoTime["carState"]
  return bool(stamp and 0 <= now_ns - stamp <= CAR_STATE_MAX_AGE_NS)


def unrecognized_speed_allows_access(sm, now_ns: int) -> bool:
  if not car_state_fresh(sm, now_ns) or not sm.valid["carState"]:
    return True
  speed = sm["carState"].vEgo
  return not math.isfinite(speed) or speed <= UNRECOGNIZED_SPEED_LIMIT


def unrecognized_at_standstill(sm, now_ns: int) -> bool:
  """Ignition on: only a fresh, valid carState at standstill counts. Stale, missing or invalid fails closed."""
  if not car_state_fresh(sm, now_ns) or not sm.valid["carState"]:
    return False
  speed = sm["carState"].vEgo
  return math.isfinite(speed) and speed <= UNRECOGNIZED_SPEED_LIMIT


def parked(valid, speed, gear) -> bool:
  return bool(valid) and math.isfinite(speed) and speed <= 0 and str(gear) == "park"


def car_state_park_status(sm) -> bool | None:
  """Fresh Park verdict, or None if there is no current sample."""
  if not car_state_fresh(sm, time.monotonic_ns()):
    return None
  cs = sm["carState"]
  return parked(sm.valid["carState"], cs.vEgo, cs.gearShifter)


class PandaState(Protocol):
  @property
  def pandaType(self) -> object: ...
  @property
  def ignitionLine(self) -> bool: ...
  @property
  def ignitionCan(self) -> bool: ...


def panda_ignition_status(stamp_ns: int, valid: bool, states: Iterable[PandaState], now_ns: int) -> bool | None:
  if not stamp_ns or not valid or not 0 <= now_ns - stamp_ns < PANDA_STATE_MAX_AGE_NS:
    return None
  states = tuple(states)
  if not states or any(str(ps.pandaType) == "unknown" for ps in states):
    return None
  return any(ps.ignitionLine or ps.ignitionCan for ps in states)


def ignition_status(sm) -> bool | None:
  """Panda ignition, or None if there is no reliable current report. pandad stamps events in the boot clock."""
  now_ns = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
  return panda_ignition_status(sm.logMonoTime["pandaStates"], sm.valid["pandaStates"], sm["pandaStates"], now_ns)


PARK_SPEED_EPS = 0.01
PARK_CONTROL_MAX_AGE_NS = 250_000_000


def _current(sm, name: str, now_ns: int, max_age_ns: int) -> bool:
  stamp = sm.logMonoTime[name]
  return bool(sm.seen[name] and sm.valid[name] and 0 < stamp <= now_ns and now_ns - stamp <= max_age_ns)


def parked_disengaged(sm) -> bool:
  """The car is on, in P with the wheels at 0, and openpilot is not driving. Anything unknown or stale is False."""
  now = time.monotonic_ns()
  if not all(_current(sm, name, now, ttl) for name, ttl in (("carState", CAR_STATE_MAX_AGE_NS), ("carControl", PARK_CONTROL_MAX_AGE_NS),
                                                           ("selfdriveState", PARK_CONTROL_MAX_AGE_NS), ("deviceState", 1_000_000_000),
                                                           ("carParams", 60_000_000_000))):
    return False
  cp, cs, cc, sd = (sm[s] for s in ("carParams", "carState", "carControl", "selfdriveState"))
  if not cp.brand or cp.brand == "mock" or not cp.carFingerprint:
    return False
  if not sm["deviceState"].started or str(cs.gearShifter) != "park" or not cs.standstill or not cs.canValid:
    return False
  if any(not math.isfinite(v) or abs(v) > PARK_SPEED_EPS for v in (cs.vEgo, cs.vEgoRaw)):
    return False
  return not any((cs.cruiseState.enabled, cc.enabled, cc.latActive, cc.longActive, sd.enabled, sd.active)) and str(sd.state) == "disabled"


def native_park_allowed(sm) -> bool:
  """parked_disengaged and a healthy panda that allows no controls. Update apply only."""
  panda_now = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
  if not _current(sm, "pandaStates", panda_now, 250_000_000) or not parked_disengaged(sm):
    return False
  boards = tuple(sm["pandaStates"])
  return bool(boards) and all(str(p.pandaType) != "unknown" and str(p.harnessStatus) in ("normal", "flipped")
                             and (p.ignitionLine or p.ignitionCan) and not p.controlsAllowed and not p.heartbeatLost
                             and not len(p.faults) and 12500 <= p.voltage <= 14800 for p in boards)
