"""Low-priority, receive-only capture child. Emits bounded JSON progress and one result."""

import ctypes
import errno
import json
import os
from pathlib import Path
import resource
import sys
import time

import capnp

from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ioniq9_link_check.observations import ObservationAccumulator, SIGNATURES, panda_observation
from openpilot.selfdrive.ioniq9_link_check.rules import evaluate
from openpilot.selfdrive.ioniq9_link_check.ring_paths import ring_path

WINDOW = 10.0
WAIT = 30.0
PARK_CPU = .100
PREVIEW_CPU = .050
MEMORY_LIMIT = 16 * 1024 * 1024
POLL = .025
MAX_EVENT = 64 * 1024
MAX_FRAMES = 512
MAX_BATCH = 12
SERVICES = ("deviceState", "carState", "selfdriveState", "pandaStates", "can")


class CaptureLimit(Exception):
  pass


class ReadOnlyRing:
  def __init__(self, library, service):
    self.lib = library
    self.handle = library.link_check_open(os.fsencode(ring_path(service)), SERVICE_LIST[service].queue_size)
    self.buffer = ctypes.create_string_buffer(MAX_EVENT)

  def receive_size(self):
    count = self.lib.link_check_receive(self.handle, self.buffer, len(self.buffer))
    if count == -errno.ESTALE:
      raise CaptureLimit("telemetry_reconnected")
    if count < 0:
      raise CaptureLimit("capture_queue_limit")
    return count

  def receive(self):
    count = self.receive_size()
    return self.buffer[:count] if count else None

  def close(self):
    if self.handle:
      self.lib.link_check_close(self.handle)
      self.handle = None


def ring_library(path=None):
  lib = ctypes.CDLL(str(path or Path(__file__).with_name("link_check_ring.so")))
  lib.link_check_open.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
  lib.link_check_open.restype = ctypes.c_void_p
  lib.link_check_receive.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
  lib.link_check_receive.restype = ctypes.c_int
  lib.link_check_close.argtypes = [ctypes.c_void_p]
  lib.link_check_close.restype = None
  return lib


class CanDecoder:
  def __init__(self, library):
    self.decode = library.link_check_can
    self.decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint64),
                            ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint8),
                            ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t]
    self.decode.restype = ctypes.c_int
    self.signatures = (ctypes.c_uint64 * 2048)()
    for address, length in SIGNATURES:
      self.signatures[address] |= 1 << length
    self.timestamp = ctypes.c_uint64()
    self.valid = ctypes.c_uint8()
    self.frames = (ctypes.c_uint32 * MAX_FRAMES)()

  def read(self, buffer, size):
    count = self.decode(buffer, size, self.signatures, ctypes.byref(self.timestamp), ctypes.byref(self.valid), self.frames, MAX_FRAMES)
    if count < 0:
      raise CaptureLimit("capture_queue_limit" if count == -errno.EMSGSIZE else "invalid_telemetry")
    return self.timestamp.value, bool(self.valid.value), ((v >> 17, (v >> 6) & 2047, v & 63) for v in self.frames[:count])


def peak_rss():
  return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


class Budget:
  def __init__(self):
    self.rss_start = peak_rss()
    self.cpu_start = None
    self.cpu_limit = PARK_CPU

  def start(self):
    self.cpu_start = time.process_time()

  def check(self, motion):
    if motion != "parked":
      self.cpu_limit = PREVIEW_CPU
    if self.cpu_start is not None and time.process_time() - self.cpu_start >= self.cpu_limit:
      raise CaptureLimit("capture_cpu_limit")
    if peak_rss() - self.rss_start >= MEMORY_LIMIT:
      raise CaptureLimit("capture_memory_limit")

  def metrics(self):
    return {"cpuMs": round(1000 * (time.process_time() - self.cpu_start)) if self.cpu_start is not None else 0,
            "peakRssDeltaBytes": max(0, peak_rss() - self.rss_start), "cpuLimitMs": round(1000 * self.cpu_limit)}


class Capture:
  def __init__(self, context, progress, library):
    self.context = context
    self.progress = progress
    self.library = library
    self.can_decoder = CanDecoder(library) if library is not None else None
    self.observations = ObservationAccumulator()
    self.budget = Budget()
    self.ignition = self.harness = None
    self.panda_stamp = self.can_stamp = self.car_stamp = self.drive_stamp = self.device_stamp = 0
    self.started_stamp = None
    self.safety_match = None
    self.safety_misses = 0
    self.car_parked = self.engaged = None
    self.recent_can = 0
    self.window_motion = "parked"
    self.start = None
    self.rings = {}

  def motion(self, now):
    if self.window_motion == "moving":
      return "moving"
    if now - self.drive_stamp > .25 or now - self.car_stamp > .25 or self.context["recognition"] != "recognized":
      return "unknown"
    if self.car_parked is False or self.engaged:
      return "moving"
    return "parked" if self.car_parked is True and self.engaged is False else "unknown"

  def read(self, service, message, now):
    if message.which() != service:
      raise CaptureLimit("invalid_telemetry")
    stamp = self.timestamp(message.logMonoTime, now, 1.5 if service == "deviceState" else .5)
    t = stamp - self.start if self.start is not None else -1
    data = getattr(message, service)
    if service == "deviceState" and message.valid:
      self.device_stamp = stamp
      if data.memoryUsagePercent >= 90 or str(data.thermalStatus) == "danger":
        raise CaptureLimit("capture_resource_pressure")
      new_started = data.startedMonoTime * 1e-9 if data.started else None
      if self.start is not None and new_started != self.started_stamp:
        self.observations.transition = True
        self.safety_match = None
      self.started_stamp = new_started
    elif service == "carState":
      self.car_stamp = stamp
      fresh = message.valid and data.canValid and not data.canTimeout
      gear = str(data.gearShifter)
      self.car_parked = (data.vEgo == 0 and gear == "park") if fresh else None
      self.observations.add_car_state(t, fresh, data.vEgo, gear, self.context["recognition"] == "recognized",
                                      self.engaged is not False)
    elif service == "selfdriveState":
      self.drive_stamp = stamp
      self.engaged = (data.enabled or data.active) if message.valid else None
    elif service == "pandaStates":
      if len(data) > 4:
        raise CaptureLimit("panda_topology_ambiguous")
      if message.valid and len(data):
        self.panda_stamp = stamp
        self.ignition = any(p.ignitionLine or p.ignitionCan for p in data)
        if self.start is None and len(data) == 1:
          self.harness = str(data[0].harnessStatus)
      if 0 <= t < WINDOW:
        samples = [panda_observation(p) for p in data] if message.valid else []
        expected = self.context["safety"]
        if samples and self.started_stamp is not None and now - self.device_stamp <= 1.5 and stamp - self.started_stamp >= 10 and expected:
          actual = [[str(p.safetyModel), p.safetyParam, p.alternativeExperience] for p in data]
          matches = (actual[:len(expected)] == expected and
                     all(config[0] in ("silent", "noOutput") for config in actual[len(expected):]))
          self.safety_misses = 0 if matches else self.safety_misses + 1
          self.safety_match = True if matches else False if self.safety_misses >= 2 else None
          if self.safety_misses >= 2:
            samples[0]["safetyMismatch"] = True
        self.observations.add_panda(t, samples, message.valid)
  @staticmethod
  def timestamp(raw, now, max_age):
    stamp = raw * 1e-9
    if stamp > now + .05 or stamp < now - max_age:
      raise CaptureLimit("stale_telemetry")
    return stamp

  def read_can(self, ring, size, now):
    raw_stamp, valid, frames = self.can_decoder.read(ring.buffer, size)
    stamp = self.timestamp(raw_stamp, now, .5)
    if valid:
      self.recent_can = self.recent_can + 1 if 0 < stamp - self.can_stamp <= .05 else 1
      self.can_stamp = stamp
    if self.start is not None:
      self.observations.add_can(stamp - self.start, frames, valid)


  def batch(self, now):
    for service in SERVICES:
      if self.window_motion == "moving" and service in ("carState", "selfdriveState"):
        continue
      if service not in self.rings:
        ring = ReadOnlyRing(self.library, service)
        if not ring.handle:
          continue
        self.rings[service] = ring
      ring = self.rings[service]
      for index in range(MAX_BATCH + 1):
        if service == "can":
          size = ring.receive_size()
          if not size:
            break
          if index == MAX_BATCH:
            raise CaptureLimit("capture_queue_limit")
          self.read_can(ring, size, now)
          continue
        raw = ring.receive()
        if raw is None:
          break
        if index == MAX_BATCH:
          raise CaptureLimit("capture_queue_limit")
        try:
          with log.Event.from_bytes(raw, traversal_limit_in_words=MAX_EVENT // 4) as message:
            self.read(service, message, now)
        except capnp.KjException as exc:
          raise CaptureLimit("invalid_telemetry") from exc
      if self.start is not None:
        self.budget.check(self.motion(now))

  def run(self, parent_pid=None):
    deadline = time.monotonic() + WAIT
    next_progress = 0.0
    abort = None
    try:
      while (now := time.monotonic()) < deadline:
        if parent_pid is not None and os.getppid() != parent_pid:
          raise CaptureLimit("capture_cancelled")
        self.batch(now)
        motion = self.motion(now)
        if self.start is None:
          if (self.ignition and now - self.panda_stamp <= .5 and now - self.device_stamp <= 1.5
              and now - self.can_stamp <= .25 and self.recent_can >= 3):
            self.start = time.monotonic()
            deadline = self.start + WINDOW
            self.budget.start()
            next_progress = 0
        if self.start is not None:
          if motion == "moving" or (motion == "unknown" and self.window_motion == "parked"):
            self.window_motion = motion
          self.budget.check(self.window_motion)
        if now >= next_progress:
          reason = self.wait_reason(now)
          self.progress({"state": "waiting" if self.start is None else "capturing",
                         "reason": reason if self.start is None else None,
                         "elapsedMs": 0 if self.start is None else max(0, round((now - self.start) * 1000)),
                         "validCanEvents": sum(self.observations.can.counts),
                         "validPandaSamples": sum(self.observations.panda.counts)})
          next_progress = now + .5
        time.sleep(POLL)
      if self.start is None:
        abort = self.wait_reason(now)
      end = now
    except CaptureLimit as exc:
      abort = str(exc)
      end = time.monotonic()
    finally:
      for ring in self.rings.values():
        ring.close()
    return self.result(end, abort)

  def wait_reason(self, now):
    if now - self.panda_stamp > .5:
      return "panda_unavailable"
    if not self.ignition:
      return "ignition_off"
    if self.harness == "notConnected" and now - self.can_stamp > .25:
      return "harness_connection_suspected"
    return "waiting_for_can"

  def result(self, end, abort):
    obs = self.observations.finish(0 if self.start is None else max(0, min(WINDOW, end - self.start)))
    if self.start is None:
      if end - self.panda_stamp <= .5:
        obs["ignition"] = self.ignition
        obs["harnessStatus"] = self.harness
      obs["motion"] = "unknown"
    elif self.window_motion != "parked":
      obs["motion"] = self.window_motion
    if abort:
      obs["abortReason"] = abort
    context = {k: self.context[k] for k in ("platform", "recognition", "selectedConnection", "pandaOffset", "activeCameraScc", "settings")}
    if obs["multiplePandas"]:
      context["pandaOffset"] = None
    rule_context = {**context, "started": self.started_stamp is not None, "expectedSafetyMatches": self.safety_match,
                    "cpFresh": self.context["recognition"] == "recognized",
                    "cpTopology": self.context.get("cpTopology"), "openpilotLongitudinal": self.context.get("openpilotLongitudinal")}
    result = evaluate(obs, rule_context, 0, "")
    result["context"] = context
    result["capture"]["resources"] = self.budget.metrics()
    return result


def main():
  os.nice(10)
  context = json.loads(sys.stdin.buffer.readline(8192))

  def emit(body):
    print(json.dumps(body, allow_nan=False, separators=(",", ":")), flush=True)

  capture = Capture(context, lambda progress: emit({"progress": progress}), ring_library())
  emit({"result": capture.run(int(sys.argv[1]))})


if __name__ == "__main__":
  main()
