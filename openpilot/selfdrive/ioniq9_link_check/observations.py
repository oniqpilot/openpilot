"""Fixed-size receive-only counters. Timestamps are seconds from capture start."""
from dataclasses import dataclass, field
import math

SIGNATURES = {
  (0x1A0, 32), (0x420, 8), (0x421, 8), (0x50A, 8), (0x389, 8),
  (0xCB, 24), (0x12A, 16), (0x1E0, 16), (0x160, 16), (0x110, 32),
  (0x50, 16), (0x2A4, 24), (0x2A2, 32), (0x2A3, 32), (0x1DA, 32),
  (0x1EA, 32), (0x200, 8), (0x345, 8), (0x161, 32), (0x162, 32),
}
for first, last, size in ((0x235, 0x248, 32), (0x180, 0x184, 32), (0x3A5, 0x3C4, 24),
                          (0x210, 0x21F, 24), (0x210, 0x21F, 32), (0x400, 0x41D, 24), (0x400, 0x41D, 32), (0x430, 0x437, 32), (0x440, 0x447, 32)):
  SIGNATURES.update((address, size) for address in range(first, last + 1))
SIGNATURE_ADDRESSES = frozenset(address for address, _size in SIGNATURES)
MAX_PANDAS = 4


@dataclass
class Stream:
  counts: list = field(default_factory=lambda: [0] * 5)
  first: float | None = None
  last: float | None = None
  max_gap: float = 0.0

  def add(self, t):
    self.counts[min(int(t / 2), 4)] += 1
    if self.first is None:
      self.first = t
    if self.last is not None:
      self.max_gap = max(self.max_gap, t - self.last)
    self.last = t

  def summary(self, duration=10):
    gap = max(self.max_gap, self.first or 0, duration - self.last if self.last is not None else duration)
    return {"counts": self.counts.copy(), "maxGapMs": round(gap * 1000, 3)}


class ObservationAccumulator:
  def __init__(self):
    self.signatures = {}
    self.can = Stream()
    self.panda = Stream()
    self.invalid = False
    self.fault = False
    self.first_fault_at = None
    self.degraded = False
    self.transport_fault = False
    self.health_codes = set()
    self.channel_flags = {key: [False] * 3 for key in ("busOff", "errorWarning", "errorPassive")}
    self.previous_health_counters = {}
    self.health_deltas = {key: [0] * 3 for key in ("rxLoss", "txLoss", "reset", "totalError")}
    self.multi_panda = False
    self.panda_count = None
    self.transport_counters = None
    self.uptime = None
    self.previous_counters = None
    self.bus_off_delta = [0, 0, 0]
    self.heartbeat_lost = False
    self.harness = None
    self.safety = None
    self.ignition = None
    self.transition = False
    self.car = Stream()
    self.all_parked = True
    self.engaged = False

  @staticmethod
  def in_window(t):
    return math.isfinite(t) and 0 <= t < 10

  def add_can(self, t, frames, valid=True):
    if not self.in_window(t):
      return
    if not valid:
      self.invalid = True
      return
    self.can.add(t)
    for src, address, size in frames:
      if 0 <= src < MAX_PANDAS * 4 and src % 4 < 3 and (address, size) in SIGNATURES:
        key = (src, address, size)
        if key not in self.signatures:
          self.signatures[key] = Stream()
        self.signatures[key].add(t)

  def add_panda(self, t, pandas, valid=True):
    if not self.in_window(t):
      return
    if not valid:
      self.invalid = True
      return
    if not pandas:
      self.degraded = True
      return
    self.panda.add(t)
    count = len(pandas)
    self.multi_panda |= count != 1
    self.transition |= self.panda_count is not None and self.panda_count != count
    self.panda_count = count
    p = pandas[0]
    self.fault |= any(any(unit.get("busOff", [])) or unit.get("heartbeatLost", False)
                      or unit.get("safetyMismatch", False) or unit.get("relayFault", False) for unit in pandas)
    for name, flags in self.channel_flags.items():
      for i, value in enumerate(p.get(name, [])[:3]):
        flags[i] |= bool(value)
        if value:
          self.health_codes.add(name)
    for name in ("heartbeatLost", "relayFault", "safetyRxChecksInvalid", "safetyMismatch"):
      if p.get(name):
        self.health_codes.add(name)
    self.fault |= bool(p.get("relayFault", False))
    for name, deltas in self.health_deltas.items():
      values = p.get(name)
      previous = self.previous_health_counters.get(name)
      if values is not None and previous is not None:
        for i, (old, new) in enumerate(zip(previous[:3], values[:3], strict=True)):
          if new < old:
            self.health_codes.add("counterReset")
            self.degraded = True
          elif new > old:
            deltas[i] += new - old
            self.health_codes.add(name)
            self.degraded = True
      if values is not None:
        self.previous_health_counters[name] = values
    transport = p.get("counters")
    if transport is not None and self.transport_counters is not None:
      self.degraded |= transport != self.transport_counters
    self.transport_counters = transport
    uptime = p.get("uptime")
    if uptime is not None and self.uptime is not None:
      self.degraded |= uptime < self.uptime
    self.uptime = uptime
    counters = list(p.get("busOffCnt", [0, 0, 0]))[:3]
    counters += [0] * (3 - len(counters))
    if self.previous_counters is not None:
      for i, (old, new) in enumerate(zip(self.previous_counters, counters, strict=True)):
        if new > old:
          self.bus_off_delta[i] += new - old
          self.health_codes.add("busOff")
          self.fault = True
        elif new < old:
          self.degraded = True
    self.previous_counters = counters
    self.heartbeat_lost |= bool(p.get("heartbeatLost", False))
    self.fault |= self.heartbeat_lost or any(p.get("busOff", [])) or bool(p.get("safetyMismatch", False))
    if self.fault and self.first_fault_at is None:
      self.first_fault_at = round(t * 1000)
    self.transport_fault |= bool(p.get("transportFault", False))
    self.degraded |= self.transport_fault
    for attr, key in (("harness", "harnessStatus"), ("safety", "safetyModel"), ("ignition", "ignition")):
      value = p.get(key)
      old = getattr(self, attr)
      self.transition |= old is not None and value != old
      setattr(self, attr, value)

  def add_car_state(self, t, valid, speed, gear, recognized=True, engaged=False):
    if not self.in_window(t):
      return
    self.car.add(t)
    self.all_parked &= bool(valid and recognized and math.isfinite(speed) and speed == 0 and str(gear) == "park")
    self.engaged |= engaged

  def finish(self, duration=10):
    # Check both edges as well as interior gaps for all host streams.
    def covered(stream, minimum, gap):
      return (all(n >= minimum for n in stream.counts) and stream.last is not None
              and max(stream.first, stream.max_gap, duration - stream.last) <= gap)
    health = "fault" if self.fault else "healthy"
    if health != "fault" and (self.invalid or self.degraded or self.transition or duration < 10
                              or not covered(self.can, 180, .25) or not covered(self.panda, 16, .5)):
      health = "incomplete"
    motion = "unknown"
    if self.car.last is not None and duration - self.car.last <= .25:
      motion = "parked" if self.all_parked and not self.engaged and self.car.max_gap <= .25 else "moving"
    return {"streams": {key: value.summary(duration) for key, value in self.signatures.items()},
            "durationMs": round(duration * 1000), "validCanEvents": sum(self.can.counts),
            "validPandaSamples": sum(self.panda.counts), "motion": motion, "ignition": self.ignition,
            "healthStatus": health, "harnessStatus": self.harness, "safetyModel": self.safety,
            "busOffDelta": self.bus_off_delta.copy(), "heartbeatLost": self.heartbeat_lost,
            "linkHealth": {"codes": sorted(self.health_codes), "channels": self.channel_flags, "deltas": self.health_deltas,
                           "firstFaultAtMs": self.first_fault_at},
            "multiplePandas": self.multi_panda, "topologyChanged": self.transition, "transportFault": self.transport_fault}


def panda_observation(panda):
  channels = [getattr(panda, f"canState{i}") for i in range(3)]
  return {"busOff": [c.busOff for c in channels], "busOffCnt": [c.busOffCnt for c in channels],
          "errorWarning": [c.errorWarning for c in channels], "errorPassive": [c.errorPassive for c in channels],
          "rxLoss": [c.totalRxLostCnt for c in channels], "txLoss": [c.totalTxLostCnt for c in channels],
          "reset": [c.canCoreResetCnt for c in channels], "totalError": [c.totalErrorCnt for c in channels],
          "relayFault": any(str(fault) == "relayMalfunction" for fault in panda.faults),
          "safetyRxChecksInvalid": panda.safetyRxChecksInvalid,
          "heartbeatLost": panda.heartbeatLost, "harnessStatus": str(panda.harnessStatus),
          "safetyModel": str(panda.safetyModel), "ignition": panda.ignitionLine or panda.ignitionCan,
          "transportFault": any(c.errorWarning or c.errorPassive for c in channels) or bool(panda.faults)
                            or panda.safetyRxChecksInvalid,
          "counters": [panda.rxBufferOverflow, panda.txBufferOverflow, panda.spiChecksumErrorCount,
                       *[v for c in channels for v in (c.totalErrorCnt, c.totalTxLostCnt, c.totalRxLostCnt, c.canCoreResetCnt)]],
          "uptime": panda.uptime}
