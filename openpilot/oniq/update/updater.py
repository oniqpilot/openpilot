"""What system/updated asks the oniq update layer: the vehicle evidence for automatic downloads and AGNOS flashes.

Ported from the 12.16 release line (system/updated/updated.py: agnos_installation_allowed, auto_fetch_block). Kept here
so the stock updated.py only gains calls.
"""
import math
import time

from openpilot.common.params import Params
from openpilot.oniq.update.parked import ignition_status, offroad_source_ready, unmetered_network, update_allowed
from openpilot.oniq.update.vehicle import car_is_unrecognized, car_state_fresh

EVIDENCE_TIMEOUT_S = 1.0
# The 12.16 line waited 1.5 h between automatic passes, longer than a parked device stays on (60 min), so a release
# published after the first pass of a parked session was never seen. A pass with nothing new is a cheap ls-remote.
AUTO_CHECK_INTERVAL_S = 30 * 60
FAILED_RETRY_S = 5 * 60
FOLLOW_UP_S = 5.0  # after a check-only pass that found a download the automatic rules allow
SLEEP_SLICE_S = 2.0  # how often a sleep looks at the screen's request (no signal needed)


def _subscriber():
  from openpilot.cereal import messaging
  return messaging.SubMaster(["deviceState", "pandaStates", "carState"])


def vehicle_allows(sm, params: Params, timeout: float = EVIDENCE_TIMEOUT_S) -> bool:
  """Parked or off, by current evidence, waiting up to `timeout` for publishers delayed behind deviceState. card runs
  only onroad: an absent carState is admissible only after the wait, with fresh ignition-off evidence."""
  from openpilot.cereal.services import SERVICE_LIST
  deadline = time.monotonic() + timeout
  while True:
    remaining = deadline - time.monotonic()
    sm.update(max(0, min(50, int(remaining * 1000))))
    expired = time.monotonic() >= deadline
    now = time.monotonic_ns()
    stamp = sm.logMonoTime["deviceState"]
    device_fresh = (sm.valid["deviceState"] and stamp
                    and 0 <= now - stamp < int(10e9 / SERVICE_LIST["deviceState"].frequency))
    if device_fresh:
      started = sm["deviceState"].started
      ignition = ignition_status(sm)
      if car_state_fresh(sm, time.monotonic_ns()) and sm.valid["carState"] and ignition is not None:
        speed = sm["carState"].vEgo
        if car_is_unrecognized(params) and (not math.isfinite(speed) or speed != 0):
          return False
        return update_allowed(sm, params)
      if (expired and not started and not sm.seen["carState"]
          and (ignition is False or (not car_is_unrecognized(params) and offroad_source_ready(sm)))):
        return update_allowed(sm, params)
    if expired:
      return False


def auto_fetch_block(sm=None, params: Params | None = None) -> str | None:
  """Why an automatic download must not start now, or None. It needs the car parked or off, and with the ignition on
  unmetered Wi-Fi or ethernet, whatever OniqNoAutoOnMetered says. A panda reporting ignition on counts as on even while
  deviceState.started lags it; a missing panda report (a NOBOARD bench) does not, so the toggle decides."""
  sm = sm if sm is not None else _subscriber()
  params = params if params is not None else Params()
  if not vehicle_allows(sm, params):
    return "car is not parked"
  ignition_on = sm["deviceState"].started or ignition_status(sm) is True
  if ignition_on and not unmetered_network(sm["deviceState"]):
    return "ignition on without unmetered Wi-Fi"
  return None


def agnos_flash_allowed(sm=None, params: Params | None = None) -> bool:
  """An AGNOS flash only while parked or off (the 12.16 rule). The flash writes the inactive slot, which stock marks
  unbootable first, so an interrupted flash only costs a retry."""
  sm = sm if sm is not None else _subscriber()
  return vehicle_allows(sm, params if params is not None else Params())
