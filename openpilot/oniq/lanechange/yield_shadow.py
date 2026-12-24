"""Observe lamp requests and log counterfactual slowing in a separate optional process."""
from math import isfinite
from typing import get_args
import time

FRESH_NS = 250_000_000
CANCEL_EDGE_NS = 500_000_000  # matches the lever veto window for 5 Hz samples
HORIZON_S = 4.0
MAX_DECEL_MPS2 = 0.5
EVENT = "oniq_lanechange_yield_shadow"
SERVICES = ("carState", "carControl", "modelV2", "oniqLever")


class YieldShadow:
  def __init__(self):
    self.last_side = None
    self.side = None
    self.request_ns = 0
    self.last_judgment = None
    self.saw_pre = False

  def step(self, now_ns, cs, control, model, lever, rear_zones, min_speed):
    # Invalid samples may close a request, but cannot supply a fresh lamp edge.
    lamp = None if cs is None or cs.leftBlinker == cs.rightBlinker else ("left" if cs.leftBlinker else "right")
    new_request = cs is not None and lamp is not None and lamp != self.last_side
    if cs is not None:
      self.last_side = lamp

    lat_active = control.latActive if control is not None else None
    state = str(model.meta.laneChangeState) if model is not None else None
    direction = str(model.meta.laneChangeDirection) if model is not None else None
    speed = cs.vEgo if cs is not None and isfinite(cs.vEgo) else None

    def lever_cancel(side):
      if lever is None:
        return None
      return lever.cancelLeftNs if side == "left" else lever.cancelRightNs

    def record(side, phase, reason):
      occupied = (cs.leftBlindspot if side == "left" else cs.rightBlindspot) if cs is not None else None
      behind = getattr(rear_zones, side) if rear_zones is not None else None
      decel = dropback = travel = None
      if speed is not None and reason == "target_bsm_occupied":
        decel = min(MAX_DECEL_MPS2, (speed - min_speed) / HORIZON_S)
        dropback = 0.5 * decel * HORIZON_S**2
        travel = speed * HORIZON_S - dropback
      return {
        "version": 1, "request_ns": self.request_ns, "sample_ns": now_ns, "side": side, "phase": phase,
        "reason": reason, "v_ego_mps": speed, "min_speed_mps": min_speed, "lat_active": lat_active,
        "lamp_side": lamp, "target_bsm": occupied, "lane_change_state": state, "lane_change_direction": direction,
        "desire_state": [v if isfinite(v) else None for v in model.meta.desireState] if model is not None else None,
        "lever_sample_ns": lever.sampleNs if lever is not None else None,
        "lever_cancel_ns": lever_cancel(side),
        "rear_zone_observed": rear_zones is not None, "rear_zone_detected": behind is not None,
        "rear_range_present": behind is not None and behind.d is not None,
        "rear_zone_d_rel_m": behind.d if behind is not None else None,
        "would_yield": decel is not None, "target_accel_mps2": -decel if decel is not None else None,
        "projection_s": HORIZON_S if decel is not None else None,
        "projected_ego_travel_m": travel, "projected_dropback_m": dropback,
      }

    if self.side is not None:
      side = self.side
      cancel_ns = lever_cancel(side)
      terminal = None
      if direction == side and state in ("laneChangeStarting", "laneChangeFinishing"):
        terminal = "lane_change_started"
      elif cs is None or control is None or model is None:
        terminal = "input_unavailable"
      elif cancel_ns is not None and self.request_ns <= cancel_ns <= now_ns:
        terminal = "lever_cancel"
      elif lamp != side:
        terminal = "lamp_cancel"
      elif self.saw_pre and state == "off":
        terminal = "left_pre_without_start"
      elif not lat_active and self.saw_pre:
        terminal = "lateral_inactive"
      if terminal is not None:
        yield record(side, "end", terminal)
        self.side = None

    if new_request:
      self.side, self.request_ns = lamp, now_ns
      self.last_judgment = None
      self.saw_pre = False
      # card can publish the veto before the CarState that exposes this lamp edge.
      cancel_ns = lever_cancel(lamp)
      if cancel_ns and 0 <= now_ns - cancel_ns <= CANCEL_EDGE_NS:
        yield record(lamp, "request", "lever_cancel")
        self.side = None

    if self.side is None:
      return
    self.saw_pre |= state == "preLaneChange" and direction == self.side
    if speed is None or control is None or model is None:
      reason = "input_unavailable"
    elif speed < min_speed:
      reason = "below_min_speed"
    elif not lat_active:
      reason = "lateral_inactive"
    elif not (cs.leftBlindspot if self.side == "left" else cs.rightBlindspot):
      reason = "target_bsm_clear"
    elif state != "preLaneChange" or direction != self.side:
      reason = "not_target_pre"
    elif speed == min_speed:
      reason = "no_speed_headroom"
    else:
      reason = "target_bsm_occupied"

    behind = getattr(rear_zones, self.side) if rear_zones is not None else None
    judgment = (reason, rear_zones is not None, behind is not None, behind is not None and behind.d is not None)
    if judgment != self.last_judgment:
      yield record(self.side, "request" if self.last_judgment is None else "update", reason)
      self.last_judgment = judgment


def main():
  import numpy as np

  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  from openpilot.oniq.blinker.monitor import now_ns as boot_now_ns
  from openpilot.oniq.can_table import CanTable
  from openpilot.oniq.lanechange.lever import DEFAULT_MIN_KPH, PARAM_MIN_KPH
  from openpilot.selfdrive.hioniq.hioniq_bridge.can import ADRV_ADDRESS, CCNC_ADDRESS, keep_latest
  from openpilot.selfdrive.hioniq.hioniq_bridge.zones import End, side_zones

  sm = messaging.SubMaster(list(SERVICES), poll="modelV2")
  can = messaging.sub_sock("can")
  table = CanTable((CCNC_ADDRESS, ADRV_ADDRESS))
  params = Params()
  shadow = YieldShadow()
  zone_samples = {}
  next_settings_ns = 0
  min_speed = DEFAULT_MIN_KPH / 3.6

  def fresh(service, now_ns):
    age = now_ns - sm.logMonoTime[service]
    limit = CANCEL_EDGE_NS if service == "oniqLever" else FRESH_NS
    return sm[service] if sm.seen[service] and sm.valid[service] and 0 <= age <= limit else None

  while True:
    sm.update(250)
    now_ns = time.monotonic_ns()
    if now_ns >= next_settings_ns:
      try:
        kph = max(DEFAULT_MIN_KPH, params.get(PARAM_MIN_KPH))
      except (ValueError, TypeError, OSError):
        kph = DEFAULT_MIN_KPH
      speed = kph / 3.6
      min_speed = min(speed, float(np.float32(speed)))
      next_settings_ns = now_ns + 5_000_000_000

    cs = fresh("carState", now_ns)
    # Retain the latest received zone frames even before a lamp edge. Bound work per poll.
    for _ in range(32):
      data = can.receive(non_blocking=True)
      if data is None:
        break
      event = table.read(data)
      if event.valid:
        zone_samples = keep_latest(event.can, event.logMonoTime, zone_samples)
    # Python envelopes use monotonic time. Raw CAN and lever payload stamps use boot time.
    boot_ns = boot_now_ns()
    behind = side_zones(zone_samples, boot_ns, get_args(End)[0])  # the zones behind us
    control, model, lever = (fresh(service, now_ns) for service in SERVICES[1:])
    for fields in shadow.step(boot_ns, cs, control, model, lever, behind, min_speed):
      cloudlog.event(EVENT, **fields)


if __name__ == "__main__":
  main()
