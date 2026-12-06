"""Fresh Panda ignition evidence shared by parked operations."""
import time
from collections.abc import Iterable
from typing import Protocol

from openpilot.cereal.services import SERVICE_LIST

PANDA_STATE_MAX_AGE_NS = int(10e9 / SERVICE_LIST["pandaStates"].frequency)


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
  if not states or any(ps.pandaType == "unknown" for ps in states):
    return None
  return any(ps.ignitionLine or ps.ignitionCan for ps in states)


def ignition_status(sm) -> bool | None:
  """Return Panda ignition state, or None if there is no reliable current report."""
  # Pandad stamps cereal events in the boot clock, which includes suspended time on Linux.
  now_ns = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
  return panda_ignition_status(sm.logMonoTime["pandaStates"], sm.valid["pandaStates"], sm["pandaStates"], now_ns)
