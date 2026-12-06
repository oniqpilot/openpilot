"""Trusted, local-only result owner. Capture has no Params writer."""
import copy
import json
import math
import os
from pathlib import Path
import socket
import threading
import time
import uuid

RESULT_KEY = "Ioniq9LinkCheckResult"
MAX_JSON_BYTES = 8192
SOCKET_PATH = f"/tmp/ioniq9-link-check-{os.getuid()}/broker.sock"

# Fixed aggregate schema. Reject unknown fields so private raw data cannot reach Params.
_FIELDS = {
  "capture": {"durationMs", "validCanEvents", "validPandaSamples", "motion", "ignition", "started", "resources"},
  "context": {"platform", "recognition", "selectedConnection", "pandaOffset", "activeCameraScc", "settings"},
  "health": {"status", "harnessStatus", "safetyModel", "expectedSafetyMatches", "busOffDelta", "heartbeatLost"},
  "evidence": {"sccControlBuses", "corner235ByBus", "front3a5ByBus", "ccnc161Buses", "ccnc162Buses",
               "legacySccBuses", "corner180ByBus", "sccCadenceByBus", "details"},
}
_DETAILS = {
  "topology": {"steeringBuses", "stockSteering", "modifiedSteeringHint", "currentCp", "seenSccSources", "physicalSccSources"},
  "sccCandidates": {"0", "1", "2"},
  "inventories": {"front210Dlc24", "front210Dlc32", "front400Dlc24", "front400Dlc32", "experimental430Dlc32", "experimental440Dlc32"},
  "ccnc": {"expectedCam", "input161OnCam", "input162OnCam", "cpFresh", "activeCameraScc", "openpilotLongitudinal", "displayValidated"},
  "preset": {"selectedConnection", "values", "basis", "actionable"},
  "linkHealth": {"codes", "channels", "deltas", "firstFaultAtMs"},
}
_SETTINGS = {"HyundaiCameraSCC", "CanfdHDA2", "SpeedFromPCM", "EnableRadarTracks", "EnableCornerRadar",
             "CcncClusterDisplay", "CcncTrafficBackground", "HDPuse"}


def _bounded(value, depth=0):
  if depth > 8:
    raise ValueError("result nesting")
  if value is None or isinstance(value, bool):
    return
  if isinstance(value, (int, float)):
    if not math.isfinite(value) or abs(value) > 1e15:
      raise ValueError("result numeric range")
  elif isinstance(value, str):
    if len(value) > 96:
      raise ValueError("result string length")
  elif isinstance(value, list):
    if len(value) > 64:
      raise ValueError("result array length")
    for item in value:
      _bounded(item, depth + 1)
  elif isinstance(value, dict):
    if len(value) > 64:
      raise ValueError("result object length")
    for key, item in value.items():
      if not isinstance(key, str) or len(key) > 64:
        raise ValueError("result key")
      _bounded(item, depth + 1)
  else:
    raise ValueError("result type")


def validate_result(result):
  if not isinstance(result, dict) or result.get("schemaVersion") != 1 or result.get("rulesVersion") != 1:
    raise ValueError("result version")
  allowed = set(_FIELDS) | {"schemaVersion", "rulesVersion", "resultId", "capturedAtUnixMs", "expiresAtUnixMs", "status", "findings"}
  if set(result) - allowed or not set(_FIELDS).issubset(result):
    raise ValueError("result fields")
  for section, fields in _FIELDS.items():
    if not isinstance(result[section], dict) or set(result[section]) - fields:
      raise ValueError("result section")
  resources = result["capture"].get("resources", {})
  if not isinstance(resources, dict) or set(resources) - {"cpuMs", "peakRssDeltaBytes", "cpuLimitMs"}:
    raise ValueError("result resources")
  resources = result["capture"].get("resources", {})
  if (not isinstance(resources, dict) or set(resources) - {"cpuMs", "peakRssDeltaBytes", "cpuLimitMs"}
      or any(type(value) is not int or value < 0 for value in resources.values())):
    raise ValueError("capture resources")
  details = result["evidence"].get("details", {})
  if (not isinstance(details, dict) or set(details) - set(_DETAILS)
      or any(not isinstance(section, dict) or set(section) - _DETAILS[name] for name, section in details.items())):
    raise ValueError("result details")
  if details.get("preset", {}).get("actionable", False) is not False:
    raise ValueError("unvalidated preset action")
  settings = result["context"].get("settings", {})
  if not isinstance(settings, dict) or set(settings) - _SETTINGS:
    raise ValueError("result settings")
  for finding in result.get("findings", []):
    if not isinstance(finding, dict) or set(finding) - {"code", "severity", "confidence", "param", "current", "recommended", "action"}:
      raise ValueError("result finding")
    # Profile validation and apply live in a future guarded UI integration.
    if finding.get("recommended") is not None:
      raise ValueError("unvalidated recommendation")
  _bounded(result)
  if len(json.dumps(result, allow_nan=False).encode()) > MAX_JSON_BYTES:
    raise ValueError("result size")
  return copy.deepcopy(result)


class Broker:
  def __init__(self, params, capture, context, clock=time.monotonic, wall_clock=time.time):  # noqa: TID251 - canonical Unix timestamps for display only
    self.params, self.capture, self.context = params, capture, context
    self.clock, self.wall_clock = clock, wall_clock
    self.lock = threading.RLock()
    self.state, self.progress, self.result = "idle", {}, None
    self.last_start, self.expires = -math.inf, 0
    self.snapshot = self.result_context = None
    # Never restore a result across process/session lifetimes.
    self.params.remove(RESULT_KEY)

  def _invalidate(self):
    if self.result is not None and (self.clock() >= self.expires or self.context() != self.result_context):
      self.params.remove(RESULT_KEY)
      self.result = self.result_context = None
      if self.state == "complete":
        self.state = "stale"

  def status(self):
    with self.lock:
      self._invalidate()
      return copy.deepcopy({"state": self.state, "progress": self.progress, "result": self.result,
                            "retryAfterMs": int(max(0, self.last_start + 30 - self.clock()) * 1000)})

  def start(self):
    with self.lock:
      if self.state in ("waiting", "capturing") or self.clock() - self.last_start < 30:
        return self.status()
      self.snapshot = copy.deepcopy(self.context())
      self.progress = {}
      self.state, self.last_start = "waiting", self.clock()
      threading.Thread(target=self._run, daemon=True).start()
      return self.status()

  def _progress(self, progress):
    # Keep progress counters in memory and discard arbitrary producer fields.
    with self.lock:
      self.progress = {k: v for k, v in progress.items() if k in {"elapsedMs", "validCanEvents", "validPandaSamples", "reason"}}
      _bounded(self.progress)
      if self.state == "waiting" and progress.get("state") == "capturing":
        current = self.context()
        before = {key: value for key, value in self.snapshot.items() if key != "session"}
        after = {key: value for key, value in current.items() if key != "session"}
        # The child uses its launch context for the full window. Adopt the ignition
        # epoch only for unchanged raw observations without recognized CarParams.
        if before == after and current.get("recognition") != "recognized":
          self.snapshot = copy.deepcopy(current)
      if progress.get("state") in ("waiting", "capturing"):
        self.state = progress["state"]

  def _run(self):
    try:
      result = self.capture(copy.deepcopy(self.snapshot), self._progress)
      with self.lock:
        if self.context() != self.snapshot:
          self.state = "stale"
          return
        result = validate_result(result)
        now = int(self.wall_clock() * 1000)
        result.update(resultId=uuid.uuid4().hex[:16], capturedAtUnixMs=now, expiresAtUnixMs=now + 300000)
        validate_result(result)
        self.params.put(RESULT_KEY, result)
        self.result, self.expires, self.state = result, self.clock() + 300, "complete"
        self.result_context = copy.deepcopy(self.snapshot)
    except Exception:
      with self.lock:
        self.state, self.progress = "error", {"reason": "capture_failed"}

  def clear(self):
    with self.lock:
      if self.state in ("waiting", "capturing"):
        return self.status()
      self.params.remove(RESULT_KEY)
      self.result, self.result_context, self.state = None, None, "idle"
      return self.status()


def serve(broker, stop_event, socket_path=SOCKET_PATH):
  path = Path(socket_path)
  path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  info = path.parent.stat()
  if info.st_uid != os.getuid() or info.st_mode & 0o077:
    raise PermissionError("insecure broker directory")
  path.unlink(missing_ok=True)
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
    server.bind(str(path))
    os.chmod(path, 0o600)
    server.listen(4)
    server.settimeout(0.2)
    try:
      while not stop_event.is_set():
        # Also expire cached Params when no UI polls the service.
        broker.status()
        try:
          connection, _ = server.accept()
        except TimeoutError:
          continue
        with connection:
          connection.settimeout(0.2)
          try:
            raw = bytearray()
            while b"\n" not in raw:
              chunk = connection.recv(128)
              if not chunk or len(raw) + len(chunk) > 128:
                raise ValueError("request size")
              raw.extend(chunk)
            operation = json.loads(raw).get("operation")
            if operation not in ("start", "status", "clear"):
              raise ValueError("operation")
            response = getattr(broker, operation)()
          except (ValueError, AttributeError, OSError):
            response = {"error": "invalid_request"}
          try:
            connection.sendall(json.dumps(response, allow_nan=False).encode() + b"\n")
          except OSError:
            pass
    finally:
      path.unlink(missing_ok=True)
