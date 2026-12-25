"""Frame log: every scene frame the bridge sends the app, kept beside the comma's own logs so a drive can be played back
into the app later exactly as it was drawn (openpilot-lab tools/replay/frame_replay.py).

Where: /data/media/0/realdata/<route>--<seg>/hioniq_frames.jsonl.zst, in the segment loggerd is writing (route from the
CurrentRoute param, segment = the newest <route>--<n> folder). The recorder never creates a segment folder: frames that
come before loggerd's folder exists are held (PENDING_MAX) and go into the first one. NAS backup (autosync) and device
prune treat it like every other file of the segment. Segments are about 60 s but often shorter; the player goes by the
time stamps in the frames, never by the segment.

Format: a sequence of independent zstd frames, one per flush (about a second). Each decompresses to JSON lines:
  {"k":"header", "schema":1, "route", "segment", "wallStart", "monoStart", "bootId", ...}   first line of every open
  {"k":"frame", "seq", "mono", "wall", "drop", "frame":{the v2 wire body}, "in":{the inputs}}
  {"k":"footer", "wallEnd", "monoEnd", "frames", "dropped", "reason"}                      on a clean close
A bridge restart in the same segment appends a second header; if the file ends in a torn batch (power cut, SIGKILL) the
restart first truncates it back to the last complete zstd frame, so the whole file stays one decodable stream (a file that
cannot be read back at all, EIO, is left untouched and that segment is not recorded). A power cut
loses at most the batch being written: every earlier zstd frame is complete and fsynced. Each frame is stamped at offer time with
the route CurrentRoute held then, and the writer puts it in that route's folder only (the segment number is a hint; the
route is never reassigned by a cache or a later lookup). A frame whose route has no folder yet, or whose folder is gone, is
held up to PENDING_MAX and then dropped and counted ("drop"); it is never written under another route. "frame" is the v2 body (v1 is the same body without
plannerSignal / cameraCalibration / intent and with version 1; see Fidelity). "in" says what that frame was built from: each new input
message's age at the tick ("src", microseconds: logMonoTime = mono - 1000 * age, the rlog join key), stale optional
inputs, and the raw values the frame rounds or filters away (model lines' y, z and std, the x grid when it changes, every
radar track, calibration, nav messages, the signal display packet, Params). Fidelity: when a v2 websocket client is connected, "frame" is the
payload the bridge actually sent it for that tick (its first sender's: diagnostics aged and dropped at the real send time, carStateAgeMs with the send lag),
taken from the sender with no extra serialization (Broadcaster.on_sent -> FrameRecorder.sent). With no v2 client (nothing was
shown) it is built by the writer from the frame at the reader tick, ages as of that tick; a payload is recorded only once its
send_str has completed (the first completed send wins; a failed send neither writes nor erases anything), so a payload that
completes after the frame's flush, e.g. a backpressured peer still draining, is not used (the tick-time body stands)."

Privacy: frames carry GPS position and navigation text (maneuver text, destination names) unredacted, because the app draws
them and a replay needs them. They stay on the device and on the NAS like rlog, which already holds GPS; the file is marked
uploaded so loggerd's uploader skips it. The header's "privacy" field says the same.

Load: the bridge's event loop only appends a reference to a deque (offer); a low-priority writer thread does the JSON,
the zstd and the disk. When the writer is behind, offer drops the frame and counts it (the next line's "drop") rather
than block. The writer stops for the drive on low disk (MIN_FREE_BYTES) or its own CPU over CPU_LIMIT; the bridge's
CPU guard does not count the writer's time (cpu_s). Nothing here raises into the bridge.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

log = logging.getLogger("hioniq_bridge")

SCHEMA = 1
FILENAME = "hioniq_frames.jsonl.zst"
REALDATA = Path("/data/media/0/realdata")
ENABLE_KEY = "HioniqFrameLog"
RECORD_HZ = 10  # the app gets 20; half of it is enough to replay what was drawn
FLUSH_S = 1.0  # one zstd frame + fdatasync per flush
QUEUE_MAX = 50  # frames waiting for the writer (5 s at 10 Hz); more are dropped and counted
PENDING_MAX = 300  # frames held while loggerd's segment folder is not there yet (30 s)
IDLE_S = 5.0  # no frame for this long (stall, parked): the file is closed with a footer
FILE_CAP_BYTES = 24 * 1024 * 1024  # per segment file; the rest of that segment is skipped
MIN_FREE_BYTES = 2 * 1024 ** 3  # below loggerd's deleter floor (5 GB): only reached if the deleter is failing
DISK_CHECK_S = 10.0
CPU_LIMIT = 0.10  # of one core, the writer thread alone, over CPU_WINDOW_S
CPU_WINDOW_S = 30.0
ZSTD_LEVEL = 3
NAV_MIN_GAP_NS = 1_000_000_000  # nav messages are recorded at most once a second, and only when new
ROUTE = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}")
UPLOAD_ATTR = ("user.upload", b"1")  # loggerd's uploader skips files marked uploaded: this file never leaves the device
PRIVACY = " ".join(("frames carry GPS and navigation text unredacted (the app draws them, a replay needs them); they stay on the",
                    "device and the NAS like rlog, and the file is marked uploaded so loggerd's uploader skips it"))
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
HERE = Path(__file__).resolve().parent

# How old an optional input may be and still be drawn (hioniq_bridge/live.py LIMITS_NS): copied so the recorder needs no
# cereal import in tests; test_frame_log checks they match.
LIMITS_NS = {"radarState": 500_000_000, "liveTracks": 500_000_000, "selfdriveState": 1_000_000_000,
             "carrotNavi": 1_500_000_000, "navInstruction": 3_000_000_000}


def enabled(params_dir: Path) -> bool:
  """HioniqFrameLog, read from its Params file: on only when it says 1 (oniq: off by default; 12.16 was on unless 0)."""
  try:
    return (params_dir / ENABLE_KEY).read_text().strip() == "1"
  except OSError:
    return False


class SegmentLocator:
  """The segment folder loggerd is writing now: <root>/<CurrentRoute>--<n> for the largest n that exists. Re-checked at
  most every check_s; between checks one stat of the next folder."""

  def __init__(self, root: Path = REALDATA, params_dir: Path = Path("/data/params/d"), check_s: float = 1.0,
               clock: Callable[[], float] = time.monotonic) -> None:
    self.root, self.params_dir, self.check_s, self.clock = root, params_dir, check_s, clock
    self._route: str | None = None
    self._n = -1
    self._checked: float | None = None
    self._current: tuple[str, int, Path] | None = None

  def param_route(self) -> str:
    """CurrentRoute as it reads right now ("" when unset or malformed); never cached."""
    try:
      route = (self.params_dir / "CurrentRoute").read_text().strip()
    except OSError:
      return ""
    return route if ROUTE.fullmatch(route) else ""

  @staticmethod
  def newest_segment(root: Path, route: str) -> int | None:
    """The largest n with a <root>/<route>--<n> folder, from the disk (no cache); None when the route has no folder."""
    prefix = route + "--"
    try:
      names = [e.name for e in os.scandir(root) if e.name.startswith(prefix) and e.is_dir(follow_symlinks=False)]
    except OSError:
      return None
    return max((int(n) for n in (name[len(prefix):] for name in names) if n.isdecimal()), default=None)

  def current(self) -> tuple[str, int, Path] | None:
    now = self.clock()
    if self._checked is not None and now - self._checked < self.check_s:
      return self._current
    self._checked = now
    route = self.param_route()
    if not route:
      self._route, self._n, self._current = None, -1, None
      return None
    if route != self._route:
      self._route = route
      newest = self.newest_segment(self.root, route)
      self._n = -1 if newest is None else newest
    while (self.root / f"{route}--{self._n + 1}").is_dir():
      self._n += 1
    path = self.root / f"{route}--{self._n}"
    self._current = (route, self._n, path) if self._n >= 0 and path.is_dir() else None
    return self._current


def _num(value: Any, digits: int = 2) -> float | None:
  value = float(value)
  return round(value, digits) if math.isfinite(value) else None


def _nums(values: Any, digits: int = 2) -> list[float | None]:
  isfinite = math.isfinite
  return [round(v, digits) if isfinite(v) else None for v in values]


def _plain(value: Any) -> Any:
  if value is None or isinstance(value, (bool, int, str)):
    return value
  if isinstance(value, float):
    return _num(value, 3)
  return str(value)  # capnp enums


def _clean(value: Any) -> Any:
  """A capnp to_dict() made JSON-safe: no NaN, bytes as hex."""
  if isinstance(value, dict):
    return {k: _clean(v) for k, v in value.items()}
  if isinstance(value, (list, tuple)):
    return [_clean(v) for v in value]
  if isinstance(value, bytes):
    return value.hex()
  return _plain(value)


def _pick(struct: Any, names: tuple[str, ...]) -> dict[str, Any]:
  out = {}
  for name in names:
    value = getattr(struct, name, None)
    if value is not None:
      out[name] = _plain(value)
  return out


LEAD_FIELDS = ("dRel", "yRel", "vRel", "aRel", "vLead", "aLeadK", "status", "modelProb", "radar", "radarTrackId")
CAR_FIELDS = ("vEgo", "vEgoRaw", "aEgo", "steeringAngleDeg", "leftBlinker", "rightBlinker", "leftBlindspot",
              "rightBlindspot", "leftLaneLine", "rightLaneLine", "laneLineInfoMonoTime", "standstill", "gearShifter",
              "vCruiseCluster", "speedLimit", "brakePressed", "gasPressed", "steeringPressed")
SELFDRIVE_FIELDS = ("state", "enabled", "active", "engageable", "alertType", "alertStatus", "alertSize", "alertText1",
                    "alertText2", "experimentalMode")
PLAN_FIELDS = ("xState", "trafficState", "hasLead", "signalObservationColor", "signalDetectionSuspended")
CONTROL_FIELDS = ("enabled", "latActive", "longActive")
CALIB_FIELDS = ("calStatus", "calPerc", "validBlocks", "height")
NAV_SERVICES = ("carrotNavi", "navInstruction", "carrotMan")


class InputRecorder:
  """Turns a frame's inputs (diagnostics.Diagnostics.inputs) into the line's "in" block. Blocks that seldom change
  (calibration, selfdrive state, nav, display packet, Params) are written when they change and again at the start of
  every file, so each file stands alone."""

  def __init__(self) -> None:
    self.reset()

  def reset(self) -> None:
    self._last: dict[str, Any] = {}
    self._nav_at: dict[str, int] = {}

  def _changed(self, key: str, value: Any) -> bool:
    if self._last.get(key, ...) == value:
      return False
    self._last[key] = value
    return True

  def record(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
    events: Mapping[str, Any] = inputs.get("events") or {}
    tick_ns = int(inputs.get("tick_ns") or 0)
    # Each input message's age at the tick in microseconds (its logMonoTime is mono - 1000 * age, to the microsecond: the
    # rlog join key; messages of one service are milliseconds apart), written for the
    # messages that are new since the last line of this file; an absent service is the one written before.
    src = {}
    for service, event in sorted(events.items()):
      stamp = int(event.logMonoTime)
      if self._last.get("src:" + service) != stamp:
        self._last["src:" + service] = stamp
        src[service] = (tick_ns - stamp) // 1000
    out: dict[str, Any] = {"src": src}
    stale = sorted(s for s, limit in LIMITS_NS.items() if s in events and tick_ns - events[s].logMonoTime > limit)
    if stale:
      out["stale"] = stale
    for key, block in (("model", self._model), ("radar", self._radar), ("tracks", self._tracks), ("car", self._car),
                       ("selfdrive", self._selfdrive), ("plan", self._plan), ("control", self._control),
                       ("calib", self._calib)):
      try:
        value = block(events)
      except Exception as e:
        value = {"error": type(e).__name__}
      if value is not None:
        out[key] = value
    for service in NAV_SERVICES:
      event = events.get(service)
      if event is None or tick_ns - self._nav_at.get(service, -NAV_MIN_GAP_NS) < NAV_MIN_GAP_NS:
        continue
      if not self._changed("stamp:" + service, int(event.logMonoTime)):
        continue
      self._nav_at[service] = tick_ns
      try:
        out[service] = _clean(getattr(event, service).to_dict())
      except Exception as e:
        out[service] = {"error": type(e).__name__}
    display = inputs.get("display")
    if self._changed("display", display):
      try:
        out["display"] = None if display is None else json.loads(display)
      except ValueError:
        out["display"] = {"error": "unreadable"}
    params = inputs.get("params")
    if params is not None and self._changed("params", params):
      out["params"] = {k: _plain(v) for k, v in params.items()}
    return out

  def _new(self, events: Mapping[str, Any], service: str) -> Any:
    """The service's message if it is not the one already written in this file, else None."""
    event = events.get(service)
    if event is None or not self._changed("stamp:" + service, int(event.logMonoTime)):
      return None
    return getattr(event, service)

  def _model(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    model = self._new(events, "modelV2")
    if model is None:
      return None
    # modelV2's own frame: x forward, y right, z down; the frame's lines are (x, -y) of these, rounded, non-finite dropped.
    # x is the model's fixed distance grid (the same in every message of a 2026-12-12 drive): written when it changes.
    out: dict[str, Any] = {
      "frameId": int(model.frameId),
      "lanes": [[_nums(line.y), _nums(line.z)] for line in model.laneLines],
      "laneProbs": _nums(model.laneLineProbs, 3),
      "laneStds": _nums(model.laneLineStds, 3),
      "edges": [[_nums(edge.y), _nums(edge.z)] for edge in model.roadEdges],
      "edgeStds": _nums(model.roadEdgeStds, 3),
    }
    for key, lines in (("laneX", model.laneLines), ("edgeX", model.roadEdges)):
      grid = [_nums(line.x) for line in lines]
      if self._changed(key, grid):
        out[key] = grid
    meta = getattr(model, "meta", None)
    if meta is not None:
      out["meta"] = {"laneChangeState": str(meta.laneChangeState), "laneChangeDirection": str(meta.laneChangeDirection),
                     "desireState": _nums(meta.desireState, 3), "laneChangeProb": _num(getattr(meta, "laneChangeProb", math.nan), 3)}
    return out

  def _radar(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    radar = self._new(events, "radarState")
    if radar is None:
      return None
    return {"leadOne": _pick(radar.leadOne, LEAD_FIELDS), "leadTwo": _pick(radar.leadTwo, LEAD_FIELDS)}

  def _tracks(self, events: Mapping[str, Any]) -> list[list[Any]] | None:
    tracks = self._new(events, "liveTracks")
    if tracks is None:
      return None
    # Every point, also those the frame leaves out (slow, out of range): [trackId, dRel, yRel, vRel, aRel, radarSource]
    return [[int(p.trackId), _num(p.dRel), _num(p.yRel), _num(p.vRel), _num(p.aRel), str(getattr(p, "radarSource", ""))]
            for p in tracks.points]

  def _car(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    event = events.get("carState")
    return None if event is None else _pick(event.carState, CAR_FIELDS)

  def _selfdrive(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    event = events.get("selfdriveState")
    if event is None:
      return None
    value = _pick(event.selfdriveState, SELFDRIVE_FIELDS)
    return value if self._changed("selfdrive", value) else None

  def _plan(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    event = events.get("longitudinalPlan")
    return None if event is None else _pick(event.longitudinalPlan, PLAN_FIELDS)

  def _control(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    event = events.get("carControl")
    return None if event is None else _pick(event.carControl, CONTROL_FIELDS)

  def _calib(self, events: Mapping[str, Any]) -> dict[str, Any] | None:
    event = events.get("liveCalibration")
    if event is None:
      return None
    calib = event.liveCalibration
    value = {**_pick(calib, CALIB_FIELDS), "rpyCalib": _nums(calib.rpyCalib, 4)}
    return value if self._changed("calib", value) else None


V1_PREFIX = '{"version":1,'
DIAGNOSTIC_KEYS = (("plannerSignal", "planner_signal"), ("cameraCalibration", "camera_calibration"), ("intent", "intent"))


def wire_json(frame: Any, now_ns: int) -> str:
  """The v2 wire body when the frame carries diagnostics (diagnostics.DiagnosticFrame), else its own (v1) body.

  The same text DiagnosticFrame.to_json(now_ns) makes for a v2 client (test_frame_log checks), without its parse and
  re-dump of the whole body: the v1 body with version 2 and the diagnostics appended. The voice relay's state is left out."""
  if not hasattr(frame, "planner_signal"):
    return frame.to_json()
  base = replace(frame, protocol=1).to_json()
  if not base.startswith(V1_PREFIX):
    return replace(frame, protocol=2).to_json(now_ns=now_ns)
  parts = {}
  for key, name in DIAGNOSTIC_KEYS:
    diagnostic = getattr(frame, name)
    if diagnostic is not None and (value := diagnostic.to_wire(now_ns)) is not None:
      parts[key] = value
  parts |= frame.navi_wire(now_ns)
  extra = [f',"{key}":' + json.dumps(value, allow_nan=False, separators=(",", ":")) for key, value in parts.items()]
  return '{"version":2,' + base[len(V1_PREFIX):-1] + "".join(extra) + "}"


def static_meta(params_dir: Path, here: Path = HERE, boot_id: Path = BOOT_ID) -> dict[str, Any]:
  """What the header says about the software and the car, read once per file from files only."""
  def text(path: Path) -> str | None:
    try:
      return path.read_text().strip() or None
    except OSError:
      return None
  source = text(here / "BRIDGE_SOURCE")
  release = None
  try:
    raw = json.loads((here / "RELEASE.json").read_text())
    release = {k: raw.get(k) for k in ("version", "channel", "carrot")}
  except (OSError, ValueError, AttributeError):
    pass
  car = None
  try:
    from openpilot.selfdrive.hioniq.hioniq_bridge.live import read_car_params
    cp = read_car_params(params_dir)
    if cp is not None:
      car = {k: _plain(getattr(cp, k, None)) for k in ("brand", "carFingerprint", "flags", "extFlags", "enableBsm",
                                                       "openpilotLongitudinalControl", "radarUnavailable")}
  except Exception:
    pass
  from openpilot.selfdrive.hioniq.diagnostics import CAPABILITIES
  return {
    "bridgeSource": source.splitlines()[0] if source else None,
    "gitCommit": text(params_dir / "GitCommit"),
    "release": release,
    "bootId": text(boot_id),
    "protocol": {"min": 1, "max": 2, "recorded": 2},
    "capabilities": CAPABILITIES,
    "carParams": car,
  }


def disk_free(path: Path) -> int:
  stat = os.statvfs(path)
  return stat.f_bavail * stat.f_frsize


Segment = tuple[str, int, Path]  # route, segment number, folder
Stamp = tuple[str, "int | None"]  # CurrentRoute at offer time, and the segment number if its folder was known then
Item = tuple[Any, int, int, int, "Stamp | None"]  # frame, tick_ns, wall_ns, frames dropped just before, stamp (None: no route set)


class _WirePayloads:
  """tick -> the v2 payload a client was sent, for the ticks of frames still waiting to be written. This is the only place
  that knows which ticks want one: a tick is wanted from offer() until take() or release() removes it, in one step, so a
  payload arriving after that is ignored and nothing stays behind. Called from the event loop and the writer thread."""

  def __init__(self) -> None:
    self._lock = threading.Lock()
    self._by_tick: dict[int, str | None] = {}

  def want(self, tick: int) -> None:
    with self._lock:
      self._by_tick[tick] = None

  def put(self, tick: Any, text: str) -> None:
    with self._lock:
      if self._by_tick.get(tick, "") is None:  # wanted and still empty: the first payload sent wins
        self._by_tick[tick] = text

  def take(self, tick: int) -> str | None:
    with self._lock:
      return self._by_tick.pop(tick, None)

  def release(self, tick: int) -> None:
    self.take(tick)

  def __len__(self) -> int:
    return len(self._by_tick)


class Unreadable(OSError):
  """An existing log could not be read back to check its tail: its content is unknown, so it is left exactly as it is."""


class Unmarked(OSError):
  """The log could not be marked uploaded (e.g. ENOTSUP): stock's uploader would send it, GPS and all. Not recorded."""


def _mark(path: Path) -> None:
  from openpilot.system.loggerd.xattr_cache import _setxattr  # uncached: stock's, macOS included
  _setxattr(str(path), *UPLOAD_ATTR)


def _is_marked(path: Path) -> bool:
  from openpilot.system.loggerd.xattr_cache import _getxattr
  try:
    return _getxattr(str(path), UPLOAD_ATTR[0]) == UPLOAD_ATTR[1]
  except OSError:
    return False


def _create_marked(path: Path) -> None:
  """A new log appears under its name already marked. It is made as <name>.lock: the uploader skips a whole folder
  holding a *.lock (and caches what it reads, so it must never see the file unmarked), marked, then renamed."""
  tmp = path.with_name(path.name + ".lock")
  tmp.unlink(missing_ok=True)  # left by a kill between create and rename
  os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
  try:
    _mark(tmp)
  except OSError as e:
    _discard(tmp)
    raise Unmarked(f"{path}: cannot set {UPLOAD_ATTR[0]}: {e}") from e
  try:
    os.rename(tmp, path)
  except OSError as e:
    _discard(tmp)  # a staging *.lock left behind would hide the whole segment (qlog too) from the uploader
    raise Unmarked(f"{path}: cannot rename the marked file into place: {e}") from e


def _discard(tmp: Path) -> None:
  try:
    tmp.unlink(missing_ok=True)
  except OSError:
    log.exception("frame log: cannot remove %s; the uploader skips its segment until it is gone", tmp)


class _File:
  def __init__(self, path: Path, key: tuple[str, int]) -> None:
    self.path, self.key = path, key
    if not path.exists():
      _create_marked(path)
    elif not _is_marked(path):  # an older file left unmarked: mark it before a byte more goes in
      try:
        _mark(path)
      except OSError as e:
        raise Unmarked(f"{path}: cannot set {UPLOAD_ATTR[0]}: {e}") from e
    self.fd = os.open(path, os.O_WRONLY | os.O_APPEND)  # no O_CREAT: a file deleted meanwhile is not remade unmarked
    try:
      self.bytes = os.fstat(self.fd).st_size
      if self.bytes:
        self.bytes = self._repair()
    except BaseException:
      os.close(self.fd)
      raise
    self.frames = 0
    self.dropped = 0
    self.last_mono: int | None = None

  def _repair(self) -> int:
    """A file that ends in a torn zstd frame (power cut or kill mid-write) gets cut back to its last complete frame, so
    what is appended next is reachable by a decoder reading the file front to back. Returns the new size. Only content
    that is not a whole zstd frame is cut; a read that fails (EIO) says nothing about the content, so it raises Unreadable
    and the file is not touched."""
    import zstandard
    good, size = 0, self.bytes
    try:
      with open(self.path, "rb") as f:
        while good < size:
          d = zstandard.ZstdDecompressor().decompressobj()
          while not d.eof:
            chunk = f.read(1 << 16)
            if not chunk:
              break
            d.decompress(chunk)
          if not d.eof:
            break
          good = f.tell() - len(d.unused_data)
          f.seek(good)
    except zstandard.ZstdError:
      pass  # garbage from `good` on: it is cut like a torn frame
    except OSError as e:
      raise Unreadable(f"{self.path}: {e}") from e
    if good < size:
      log.warning("frame log: %s ends in a torn batch; cut from %d to %d bytes", self.path, size, good)
      os.ftruncate(self.fd, good)
    return good

  def write(self, data: bytes) -> None:
    view = memoryview(data)
    while view:
      n = os.write(self.fd, view)
      view = view[n:]
    self.bytes += len(data)
    try:
      os.fdatasync(self.fd)
    except AttributeError:  # macOS (tests)
      os.fsync(self.fd)

  def close(self) -> None:
    os.close(self.fd)


class FrameRecorder:
  """offer() from the bridge's event loop; everything else on the writer thread (step() in tests)."""

  def __init__(self, params_dir: Path, *, root: Path = REALDATA, hz: int = RECORD_HZ,
               meta: Callable[[], dict[str, Any]] | None = None, locator: SegmentLocator | None = None,
               clock: Callable[[], float] = time.monotonic, wall_ns: Callable[[], int] = time.time_ns,
               mono_ns: Callable[[], int] = time.monotonic_ns, stamp_locator: SegmentLocator | None = None,
               thread_cpu: Callable[[], float] = time.thread_time, free_bytes: Callable[[Path], int] | None = None,
               flush_s: float = FLUSH_S, queue_max: int = QUEUE_MAX, pending_max: int = PENDING_MAX, idle_s: float = IDLE_S,
               file_cap: int = FILE_CAP_BYTES, min_free: int = MIN_FREE_BYTES, cpu_limit: float = CPU_LIMIT,
               cpu_window_s: float = CPU_WINDOW_S, encode: Callable[[Any, int], str] = wire_json) -> None:
    import zstandard  # a device without it records nothing; the caller catches this and runs the bridge without a recorder
    self._compressor = zstandard.ZstdCompressor(level=ZSTD_LEVEL)
    self.params_dir, self.root, self.hz = params_dir, root, hz
    self.meta = meta or (lambda: static_meta(params_dir))
    self.locator = locator or SegmentLocator(root, params_dir, clock=clock)
    # offer() stamps each frame with the segment current when it was offered; its own locator, because the writer's runs on
    # another thread and keeps its own cache.
    self.stamp_locator = stamp_locator or SegmentLocator(root, params_dir, clock=clock)
    self.clock, self.wall_ns, self.mono_ns, self.thread_cpu = clock, wall_ns, mono_ns, thread_cpu
    self.free_bytes = free_bytes or disk_free
    self.flush_s, self.queue_max, self.pending_max, self.idle_s = flush_s, queue_max, pending_max, idle_s
    self.file_cap, self.min_free, self.cpu_limit, self.cpu_window_s = file_cap, min_free, cpu_limit, cpu_window_s
    self.encode = encode
    self.min_gap_ns = int(0.75e9 / hz)  # 20 Hz ticks jitter; every second one is taken at 10 Hz
    # waiting (no segment yet) | recording | idle | full (segment over the cap) | unreadable (its old log cannot be read) |
    # unmarked (cannot be kept from the uploader) | disk | cpu | error | stopped
    self.state = "waiting"
    self.cpu_s = 0.0  # the writer thread's CPU seconds, taken out of the bridge's own CPU guard
    self.seq = 0
    self.dropped_total = 0
    self._queue: deque[Item] = deque()
    self._wire = _WirePayloads()  # sole owner of the ticks awaiting a websocket payload, and the payloads kept for them
    self._drop_pending = 0
    self._last_tick: int | None = None
    self._pending: deque[Item] = deque()
    self._file: _File | None = None
    self._full_key: tuple[str, int] | None = None
    self._full_state = "full"  # why _full_key is skipped: over the cap, or its existing log cannot be read
    self._inputs = InputRecorder()
    self._last_frame_at: float | None = None
    self._disk_checked: float | None = None
    self._cpu_mark: tuple[float, float] | None = None
    self._wake = threading.Event()
    self._closing = threading.Event()
    self._done = False
    self._thread: threading.Thread | None = None

  # -- the bridge's side ---------------------------------------------------------------------------------------------

  def offer(self, frame: Any) -> None:
    """Never blocks, never raises: a frame the writer has no room for is counted and dropped."""
    try:
      if self._done:
        return
      tick = getattr(frame, "tick_ns", None)
      if tick is None or (self._last_tick is not None and 0 <= tick - self._last_tick < self.min_gap_ns):
        return
      self._last_tick = tick
      if len(self._queue) >= self.queue_max:
        self._drop_pending += 1
        self.dropped_total += 1
        return
      self._queue.append((frame, tick, self.wall_ns(), self._drop_pending, self._stamp()))
      self._wire.want(tick)
      self._drop_pending = 0
    except Exception:
      self._done = True

  def sent(self, frame: Any, text: str) -> None:
    """The bridge's tap: the payload a v2 client was just sent for this frame (its diagnostics aged at the real send time,
    carStateAgeMs with the send lag). The log keeps the first one, so a replay shows what the client was shown. Never raises."""
    try:
      self._wire.put(getattr(frame, "tick_ns", None), text)
    except Exception:
      pass

  def _stamp(self) -> Stamp | None:
    """The route this frame is offered in, fixed here for good: no cache or later lookup can move the frame to another
    route. The segment number is only a hint (the cache may lag by up to check_s); None when the route's folder did not
    exist yet. A frame offered while no route is set carries no stamp."""
    try:
      route = self.stamp_locator.param_route()
      if not route:
        return None
      segment = self.stamp_locator.current()
      return (route, segment[1] if segment is not None and segment[0] == route else None)
    except Exception:
      return None  # offered with no route: it follows the open file, or waits
  def start(self) -> None:
    self._thread = threading.Thread(target=self._run, name="hioniq-frame-log", daemon=True)
    self._thread.start()

  def close(self, timeout_s: float = 0.5) -> None:
    """Write what is queued and a footer, within timeout_s; safe from a signal handler (no lock is taken)."""
    self._closing.set()
    self._wake.set()
    thread = self._thread
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
      thread.join(timeout_s)
    elif thread is None:
      self._finish("stop")

  # -- the writer's side ---------------------------------------------------------------------------------------------

  def _run(self) -> None:
    try:
      os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)  # Linux: this thread only
    except (AttributeError, OSError):
      pass
    while not self._closing.is_set():
      self._wake.wait(self.flush_s)
      if self._closing.is_set():
        break
      self.step()
      if self._done:
        return
    self._finish("stop")

  def _finish(self, reason: str) -> None:
    if not self._done:
      self.step()
    self._close_file(reason)
    self._done = True
    if self.state not in ("disk", "cpu", "error", "unmarked"):
      self.state = "stopped"

  def step(self) -> None:
    """One writer pass: drain the queue into the current segment's file, close it when idle, check disk and CPU."""
    if self._done:
      return
    cpu0 = self.thread_cpu()
    try:
      self._step()
    except Exception:
      log.exception("frame log: writer failed; recording stopped for this drive")
      self._close_file("error")
      self.state, self._done = "error", True
    self.cpu_s += self.thread_cpu() - cpu0
    self._check_cpu()

  def _step(self) -> None:
    now = self.clock()
    fresh = len(self._queue) > 0
    items: list[Item] = [*self._pending]
    self._pending.clear()
    while self._queue:
      items.append(self._queue.popleft())
    if fresh:
      self._last_frame_at = now
    if self._file is None and not items:
      self._disk_ok(now)
      return  # nothing to write: a file is opened by the first frame, never while idle
    groups, held = self._groups(items)
    self._hold(held)
    for key, group in groups:
      if self._done:  # a guard (disk, cpu) stopped recording earlier in this pass: nothing opens or writes again
        self._release(group)
        continue
      if self._file is not None and self._file.key != key[:2]:
        self._close_file("segment")
      if self._file is None:
        if self._full_key == key[:2]:
          self.state = self._full_state
          self._release(group)
          continue
        if not self._disk_ok(now, force=True):
          self._release(group)
          continue  # recording is stopped: the rest of the groups are released the same way
        self._open(key)
        if self._file is None:
          if not self._done:  # unreadable: this segment only; unmarked stopped the drive and keeps its state
            self.state = self._full_state
          self._release(group)
          continue
      self._write_frames(group)
      if self._file is not None and self._file.bytes >= self.file_cap:
        self._full_key, self._full_state = self._file.key, "full"
        self._close_file("cap")
        self.state = "full"
    if self._file is None and held and not groups:
      self.state = "waiting"
    segment = self.locator.current()
    if self._file is not None and segment is not None and segment[0] == self._file.key[0] and segment[1] > self._file.key[1]:
      self._close_file("segment")  # loggerd moved on within the route and nothing is left to write to the old file
    if self._file is not None and self._last_frame_at is not None and now - self._last_frame_at >= self.idle_s:
      self._close_file("idle")
      self.state = "idle"
    self._disk_ok(now)

  def _release(self, items: list[Item]) -> None:
    """Frames that leave the writer without being written: nothing is kept for their ticks."""
    for item in items:
      self._wire.release(item[1])

  def _groups(self, items: list[Item]) -> tuple[list[tuple[Segment, list[Item]]], list[Item]]:
    """Consecutive frames of one segment, in order, and the frames that cannot be placed yet. A frame goes to the folder of
    the route it was stamped with, never to another route's: a frame whose route has no folder yet (or whose stamped folder
    is gone) is held, and dropped and counted if the hold overflows. A frame offered before any route was set (no stamp,
    claims no route) follows the open file, or else joins the next frame that finds its folder: the first segment of the drive."""
    groups: list[tuple[Segment, list[Item]]] = []
    held: list[Item] = []
    floating: list[Item] = []
    newest: dict[str, int | None] = {}
    for item in items:
      stamp = item[4]
      if stamp is None:
        if self._file is None:
          floating.append(item)
          continue
        key: Segment | None = (*self._file.key, self._file.path.parent)
      else:
        route, n = stamp
        if n is None:
          if route not in newest:
            newest[route] = SegmentLocator.newest_segment(self.root, route)
          n = newest[route]
        path = self.root / f"{route}--{n}"
        key = (route, n, path) if n is not None and path.is_dir() else None
      if key is None:
        held.extend([*floating, item])
        floating = []
      elif groups and groups[-1][0][:2] == key[:2]:
        groups[-1][1].extend([*floating, item])
        floating = []
      else:
        groups.append((key, [*floating, item]))
        floating = []
    held.extend(floating)
    return groups, held

  def _hold(self, items: list[Item]) -> None:
    """Keeps the newest pending_max frames; an older one is dropped and counted on the frame after it."""
    for item in items:
      self._pending.append(item)
      if len(self._pending) > self.pending_max:
        _, lost_tick, _, lost, _ = self._pending.popleft()
        self._wire.release(lost_tick)
        frame, tick, wall, drop, key = self._pending[0]
        self._pending[0] = (frame, tick, wall, drop + lost + 1, key)
        self.dropped_total += 1

  def _disk_ok(self, now: float, force: bool = False) -> bool:
    if not force and self._disk_checked is not None and now - self._disk_checked < DISK_CHECK_S:
      return True
    self._disk_checked = now
    if self.free_bytes(self.root) >= self.min_free:
      return True
    log.warning("frame log: less than %d MB free; recording stopped for this drive", self.min_free // 2**20)
    self._close_file("disk")
    self.state, self._done = "disk", True
    return False

  def _check_cpu(self) -> None:
    now = self.clock()
    if self._cpu_mark is None:
      self._cpu_mark = (now, self.cpu_s)
      return
    t0, c0 = self._cpu_mark
    if now - t0 < self.cpu_window_s:
      return
    used = (self.cpu_s - c0) / (now - t0)
    self._cpu_mark = (now, self.cpu_s)
    if used > self.cpu_limit and not self._done:
      log.warning("frame log: writer used %.0f%% of a core; recording stopped for this drive", used * 100)
      self._close_file("cpu")
      self.state, self._done = "cpu", True

  def _open(self, segment: Segment) -> None:
    route, n, folder = segment
    try:
      self._file = _File(folder / FILENAME, (route, n))
    except Unreadable:
      log.exception("frame log: cannot read back %s; not recording this segment, the file is left untouched", folder / FILENAME)
      self._full_key, self._full_state = (route, n), "unreadable"
      return
    except Unmarked:
      log.exception("frame log: cannot keep the log from the uploader; recording stopped for this drive")
      self.state, self._done = "unmarked", True
      return
    self._inputs.reset()
    try:
      meta = self.meta()
    except Exception as e:
      meta = {"metaError": type(e).__name__}
    header = {"k": "header", "schema": SCHEMA, "route": route, "segment": n, "wallStart": self.wall_ns(),
              "monoStart": self.mono_ns(),
              "recordHz": self.hz, "frameHz": 20, "resumed": self._file.bytes > 0, "privacy": PRIVACY, **meta}
    self._file.write(self._compressor.compress((json.dumps(header, separators=(",", ":")) + "\n").encode()))
    self.state = "recording"

  def _write_frames(self, items: list[Item]) -> None:
    assert self._file is not None
    lines = []
    for frame, tick, wall, drop, _ in items:
      body = self._wire.take(tick) or self.encode(frame, tick)  # a client's actual payload when one was sent
      inputs = getattr(frame, "inputs", None)
      extra = json.dumps(self._inputs.record(inputs), separators=(",", ":"), allow_nan=False) if inputs else "{}"
      lines.append(f'{{"k":"frame","seq":{self.seq},"mono":{tick},"wall":{wall},"drop":{drop},"frame":{body},"in":{extra}}}')
      self.seq += 1
      self._file.frames += 1
      self._file.dropped += drop
      self._file.last_mono = tick
    self._file.write(self._compressor.compress(("\n".join(lines) + "\n").encode()))

  def _close_file(self, reason: str) -> None:
    file, self._file = self._file, None
    if file is None:
      return
    try:
      footer = {"k": "footer", "wallEnd": self.wall_ns(), "monoEnd": file.last_mono, "frames": file.frames,
                "dropped": file.dropped, "droppedTotal": self.dropped_total, "reason": reason}
      file.write(self._compressor.compress((json.dumps(footer, separators=(",", ":")) + "\n").encode()))
    except OSError:
      log.exception("frame log: could not write the footer of %s", file.path)
    finally:
      file.close()


def make_recorder(params_dir: Path) -> FrameRecorder | None:
  """The bridge's recorder, or None when HioniqFrameLog is 0 or it cannot be built. Never raises."""
  try:
    if not enabled(params_dir):
      return None
    recorder = FrameRecorder(params_dir)
    recorder.start()
    return recorder
  except Exception:
    log.exception("frame log: not recording")
    return None
