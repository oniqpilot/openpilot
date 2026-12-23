#!/usr/bin/env python3
"""hioniq bridge daemon: streams the car's scene to the Hioniq phone app over WebSocket on the device's Wi-Fi.

Display-only; it reads openpilot and never publishes (the bookmark request goes to the UI, below). It composes the
vendored hioniq_bridge package (never edited here, see sync_bridge.sh):
LiveSource reads the cereal bus, Broadcaster serves every client that sends ?token=. The daemon adds what the
package's serve() can't: it binds wlan0's IPv4 address and follows it, counts clients for the screen, and guards its
own CPU. It writes Hioniq* params and frame logs, and saves validated road speed and driving personality settings from authenticated
clients; every other setting goes through settings_hub.py, which writes only what
oniq/settings/registry.py lets a phone change. An authenticated client's exact bookmark request becomes HioniqBookmarkRequest,
rate-limited, and the UI sends the userBookmark
(bookmark.py says why the bridge does not publish it). While wlan0 has no address it still reads the bus for the frame log, with no listening
socket.

oniq (stock v1.0 core), what changed from 12.16 (release b5f3039c):
  - Params HioniqFrame turns it on (12.16: HioniqBridgeEnabled); on by default. Frame logging and camera sharing are off by default.
  - the wire is ws.py on the standard library (the car's Python has no aiohttp), the bus is stock.StockBus, and the
    pinned live reader reads stock CarParams (stock.install()).
  - the manager runs it as an OptionalProcess (oniq/lanecenter/process.py): never reported as required, so its exit
    cannot raise processNotRunning, and restarted after a death. Stock's selfdrived needs no ignore hook for that.
The stop latch stays as 12.16 had it: to stop for good it sets HioniqBridgeTripped, process_config's gate turns false,
the manager sends SIGINT, and it exits 0 at once. The latch clears on the next onroad transition. Every launch that
opened msgq subscriptions counts against MAX_STARTS per drive, so restarts can't use up msgq's reader slots (stock
msgq has 25 per queue, msgq_repo/msgq/msgq.h NUM_READERS).
"""
from __future__ import annotations

import asyncio
import fcntl
import ipaddress
import json
import os
import platform
import secrets
import signal
import socket
import struct
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, MIN_OFFSET_KPH, MAX_OFFSET_KPH, OFFSET_PARAM, read_offset_kph
from openpilot.selfdrive.hioniq.bookmark import BookmarkRequests
from openpilot.selfdrive.hioniq.settings_hub import SettingsHub

PORT = 8765
IFACE = "wlan0"
CHECK_S = 5.0  # wlan0 address and CPU sample
TICK_S = 1.0  # client count and status
CPU_WINDOW_S = 30.0
CPU_LIMIT = 0.60  # Trip when process CPU averages more than 60% of one core over CPU_WINDOW_S.
# Measured 2026-12-07: 5 of 5 trips in the device log came in the first full window after a boot, with no client connected
# (startup: imports, msgq subscriptions, first bind, a device at load ~12 on 8 cores). Those seconds are not judged.
CPU_STARTUP_GRACE_S = 60.0
# Launches per drive that opened the msgq subscriptions (HioniqBridgeStarts). Opening them claims a reader slot on each
# of the queues the bridge reads; msgq never frees a slot, even after a clean exit, and once a queue's 25 are used the
# next subscriber evicts every reader of it, openpilot's own included (msgq_repo/msgq/msgq.h NUM_READERS, msgq.cc
# msgq_init_subscriber). So the count never goes down in a drive, and at MAX_STARTS the gate refuses a new launch; a
# running bridge is never stopped by it. 3 leaves openpilot's readers 2 slots more than a normal drive's 1 per queue.
MAX_STARTS = 3
# Launches per drive, counted first thing in main() (HioniqBridgeLaunches): bounds a crash before the bus opens, which
# would otherwise relaunch on every manager tick with a crash report each time. Same rule: only refuses a new launch.
MAX_LAUNCHES = 10
TOKEN_BYTES = 12
ENABLE_KEY = "HioniqFrame"  # 12.16: HioniqBridgeEnabled
RECORDER_CLOSE_S = 0.25  # the frame log's share of a manager stop: the manager joins a dying child in its loop

SIOCGIFADDR = 0xC0206921 if platform.system() == "Darwin" else 0x8915


def iface_ipv4(iface: str) -> str | None:
  """The interface's IPv4 address via ioctl(SIOCGIFADDR), or None when it has none or doesn't exist."""
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      ifreq = fcntl.ioctl(sock.fileno(), SIOCGIFADDR, struct.pack("256s", iface[:15].encode()))
  except OSError:
    return None
  return socket.inet_ntoa(ifreq[20:24])


def usable_ipv4(addr: str | None) -> str | None:
  """addr if it is one specific IPv4 address. Never the wildcard: that would listen on LTE too."""
  try:
    ip = ipaddress.ip_address(addr or "")
  except ValueError:
    return None
  return addr if ip.version == 4 and not ip.is_unspecified else None


def _count(params: Any, key: str) -> int:
  """Stock v1.0 Params has no get_int (12.16 did): an INT key reads back as int, or None when unset."""
  return int(params.get(key) or 0)


def may_run(params: Any, running: bool) -> bool:
  """process_config's gate. `running`: the manager's handle holds a live process that isn't being stopped.

  Enabled and not latched, then: a running bridge keeps running (the caps only decide before a launch); a launch needs
  HioniqBridgeStarts < MAX_STARTS and HioniqBridgeLaunches < MAX_LAUNCHES, else status `limit`. Runs in the manager loop, so it never raises; if Params
  fail it leaves things as they are.
  """
  try:
    if not params.get_bool(ENABLE_KEY) or params.get_bool("HioniqBridgeTripped"):
      return False
    if running or (_count(params, "HioniqBridgeStarts") < MAX_STARTS and _count(params, "HioniqBridgeLaunches") < MAX_LAUNCHES):
      return True
    if (params.get("HioniqBridgeStatus") or {}).get("state") != "limit":
      # manager loop: never block here (the status is advisory)
      params.put("HioniqBridgeStatus", {"state": "limit", "addr": "", "port": PORT, "clients": 0, "since": round(time.monotonic(), 3)})
  except Exception:
    cloudlog.exception("hioniq bridge: gate failed")
    return running
  return False


def count_launch(params: Any) -> int:
  """One more launch this drive, whatever happens next. Never decremented."""
  launches = _count(params, "HioniqBridgeLaunches") + 1
  params.put("HioniqBridgeLaunches", launches, block=True)  # stock put is async unless block: a crash right after must still count
  return launches


def count_start(params: Any) -> int:
  """One more launch that opened the msgq subscriptions this drive. Never decremented: the slots stay claimed."""
  starts = _count(params, "HioniqBridgeStarts") + 1
  params.put("HioniqBridgeStarts", starts, block=True)
  return starts


def ensure_token(params: Any) -> str:
  token = params.get("HioniqBridgeToken")
  if not token:
    token = secrets.token_urlsafe(TOKEN_BYTES)
    params.put("HioniqBridgeToken", token, block=True)
  return token


class CpuGuard:
  """This process's CPU time (all threads) over a sliding window of wall time, judged only once the window is full and
  the startup grace has passed (samples inside the grace are dropped, so the window starts clean after it)."""

  def __init__(self, limit: float = CPU_LIMIT, window_s: float = CPU_WINDOW_S, grace_s: float = CPU_STARTUP_GRACE_S) -> None:
    self.limit = limit
    self.window_s = window_s
    self.grace_s = grace_s
    self._first_wall: float | None = None
    self._samples: deque[tuple[float, float]] = deque()

  def usage(self, wall: float, cpu: float) -> float | None:
    """Records a sample; the share of one core used over the last window, or None before a full window."""
    if self._first_wall is None:
      self._first_wall = wall
    if wall - self._first_wall < self.grace_s:
      return None
    self._samples.append((wall, cpu))
    while len(self._samples) > 1 and self._samples[1][0] <= wall - self.window_s:
      self._samples.popleft()
    wall0, cpu0 = self._samples[0]
    span = wall - wall0
    return (cpu - cpu0) / span if span >= self.window_s else None

  def over(self, wall: float, cpu: float) -> bool:
    used = self.usage(wall, cpu)
    return used is not None and used > self.limit


class StatusWriter:
  """HioniqBridgeStatus for the screen: written when it changes, at most once a second unless forced.

  state: starting | serving | no_wifi | cpu (guard tripped) | error, all from the daemon; limit comes from the gate
  (may_run) when the launch budget refuses a launch. A clean stop removes the status; cpu, error and limit stay until
  the next daemon start or manager start.
  """

  def __init__(self, params: Any, port: int, now: float = 0.0, min_interval_s: float = TICK_S) -> None:
    self.params = params
    self.min_interval_s = min_interval_s
    self.status: dict[str, Any] = {"state": "starting", "addr": "", "port": port, "clients": 0, "since": round(now, 3)}
    self._written: dict[str, Any] | None = None
    self._written_at: float | None = None

  @property
  def state(self) -> str:
    return self.status["state"]

  def set(self, now: float, state: str | None = None, addr: str | None = None, clients: int | None = None) -> None:
    if state is not None and state != self.status["state"]:
      self.status["state"] = state
      self.status["since"] = round(now, 3)
    if addr is not None:
      self.status["addr"] = addr
    if clients is not None:
      self.status["clients"] = clients

  def flush(self, now: float, force: bool = False) -> bool:
    if self.status == self._written:
      return False
    if not force and self._written_at is not None and now - self._written_at < self.min_interval_s:
      return False
    self.params.put("HioniqBridgeStatus", dict(self.status))
    self._written, self._written_at = dict(self.status), now
    return True


class Source(Protocol):
  def ticks(self) -> Any: ...
  def stop(self) -> None: ...


class Session:
  """The vendored server on one address: Broadcaster + aiohttp site + the live reader, as serve() builds them, but
  stoppable from outside and with the client count in reach."""

  def __init__(self, host: str | None, port: int, token: str, source: Source | None, on_stuck: Callable[[], None] | None = None,
               recorder: Any = None, on_message: Callable[[str], Any] | None = None, settings: Any = None) -> None:
    """host None: no listening socket, the frames only go to the recorder (no Wi-Fi address). on_message: every
    client's authenticated requests, or None to drop them. settings: the bridge's SettingsHub."""
    self.host, self.port, self.token, self.source = host, port, token, source
    self.on_stuck = on_stuck
    self.recorder = recorder
    self.on_message = on_message
    self.settings = settings
    self.allow_road = False
    self.offroad = False
    self._out: Any = None
    self._runner: Any = None
    self._play: asyncio.Task | None = None

  async def start(self) -> None:
    from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster
    from openpilot.selfdrive.hioniq.ws import WsServer, play_live

    self._out = DiagnosticBroadcaster(self.token, self.recorder, self.on_message, self.settings)
    from openpilot.selfdrive.hioniq.diagnostics import DiagnosticSource
    from openpilot.selfdrive.hioniq.road import RoadHub
    if isinstance(self.source, DiagnosticSource):
      self.source.active = lambda: self.clients > 0 or self.recorder is not None
    if self.allow_road and self.host and self.token and isinstance(self.source, DiagnosticSource):
      self.source.road_hub = self._out.road_hub = RoadHub()
    if self.host is not None:
      self._runner = WsServer(self._out.handle)  # no access log: the request line carries the token
      try:
        await self._runner.start(self.host, self.port)
      except BaseException:
        await self._runner.cleanup()
        raise
    if self.source is not None:
      self._play = asyncio.create_task(play_live(self.source, self._out))

  @property
  def clients(self) -> int:
    return self._out.count if self._out is not None else 0

  @property
  def failed(self) -> bool:
    """The reader ended without being stopped: play_live only returns once its source does."""
    return self._play is not None and self._play.done()

  async def stop(self) -> None:
    if self.source is not None:
      self.source.stop()  # the reader thread sees it within one 50 ms tick
    if self._play is not None:
      done, _ = await asyncio.wait({self._play}, timeout=1.0)
      if not done and self.on_stuck is not None:
        self.on_stuck()
    if self._out is not None:
      await self._out.close(drain_s=0)
    if self._runner is not None:
      await self._runner.cleanup()


class SharedBus:
  """One CerealBus for every session of this process: its sub sockets hold msgq reader slots that msgq never frees, so
  a rebind must not open new ones. Called from each session's reader thread, one session at a time."""

  def __init__(self, make: Callable[[str], Any] | None = None, on_open: Callable[[], Any] | None = None) -> None:
    self._make = make
    self._on_open = on_open
    self._bus: Any = None

  def __call__(self, addr: str) -> Any:
    if self._bus is None:
      make = self._make
      if make is None:
        from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBus
        make = DiagnosticBus
      if self._on_open is not None:
        self._on_open()  # counted before subscribing: a crash while subscribing still spent the slots
      self._bus = make(addr)
    return self._bus

  def discard(self) -> None:
    """A reader thread that didn't stop may still be using it: the next session gets its own."""
    self._bus = None


def road_video_allowed(params_dir: Path) -> bool:
  try:
    return (params_dir / "HioniqRoadVideo").read_bytes() == b"1"
  except FileNotFoundError:
    return False
  except OSError as e:
    cloudlog.warning(f"hioniq: cannot read video permission (errno {e.errno}), video disabled")
    return False


def live_session(params_dir: Path, bus: SharedBus | None = None, get_recorder: Callable[[], Any] = lambda: None,
                 on_message: Callable[[str], Any] | None = None,
                 offroad: Callable[[], bool] = lambda: False, settings: Any = None) -> Callable[[str | None, int, str], Session]:
  shared = bus or SharedBus()

  def make(host: str | None, port: int, token: str) -> Session:
    from openpilot.selfdrive.hioniq import stock
    from openpilot.selfdrive.hioniq.diagnostics import DiagnosticSource
    stock.install()  # the pinned reader's own CarParams lookup wants a fork cereal: every live session reads stock's
    parked = offroad()
    allow_road = bool(host and token) and road_video_allowed(params_dir)
    # Offroad the socket accepts settings requests, and reads scenes only when video is enabled.
    source = DiagnosticSource(params_dir=params_dir, bus=shared) if not parked or allow_road else None
    session = Session(host, port, token, source, on_stuck=shared.discard,
                      recorder=None if parked else get_recorder(), on_message=on_message, settings=settings)
    session.allow_road = allow_road
    session.offroad = parked
    return session
  return make


class Bridge:
  def __init__(self, params: Any, token: str, lookup: Callable[[str], str | None] = iface_ipv4, iface: str = IFACE,
               port: int = PORT, clock: Callable[[], float] = time.monotonic, cpu_clock: Callable[[], float] = time.process_time,
               session: Callable[[str | None, int, str], Any] | None = None, guard: CpuGuard | None = None, check_s: float = CHECK_S,
               recorder: Any = None, recorder_factory: Callable[[Path], Any] | None = None) -> None:
    """recorder: the frame log (frame_log.FrameRecorder) or None. With one, a session runs without Wi-Fi too (host None),
    and its writer thread's CPU is not counted by the guard (it has a limit of its own)."""
    self.params = params
    self.recorder = recorder
    self.token = token
    self.lookup = lookup
    self.iface = iface
    self.port = port
    self.clock = clock
    self.cpu_clock = cpu_clock
    self.recorder_factory = recorder_factory
    self._recorder_cpu = 0.0
    self._was_offroad = True
    self._video_setting_lock = asyncio.Lock()
    self._speed_limit_setting_lock = asyncio.Lock()
    self._personality_setting_lock = asyncio.Lock()
    self.bookmarks = BookmarkRequests(params)  # one rate limit for every client of every session
    self.params_dir = Path(params.get_param_path())
    self.settings = SettingsHub(params)
    self.make_session = session or live_session(self.params_dir, SharedBus(on_open=lambda: count_start(params)), lambda: self.recorder,
                                                self.on_message, self.is_offroad, self.settings)
    self.guard = guard or CpuGuard()
    self.check_s = check_s
    self.status = StatusWriter(params, port, clock())
    self.session: Any = None
    self.stopped = False  # tripped or failed: waits for the manager to stop it
    self._next_check: float | None = None

  def is_offroad(self) -> bool:
    return self.params.get("IsOffroad") is True

  async def on_message(self, text: str) -> str | None:
    if not self.token:
      return None
    try:
      request = json.loads(text)
    except (ValueError, RecursionError):
      return None
    kind = request.get("type") if isinstance(request, dict) else None
    if kind in ("getPersonality", "setPersonality"):
      async with self._personality_setting_lock:
        return await asyncio.to_thread(self._personality_reply, kind, request)
    if kind in ("getSpeedLimit", "setSpeedLimit"):
      async with self._speed_limit_setting_lock:
        return await asyncio.to_thread(self._speed_limit_reply, kind, request)
    if kind != "setRoadVideo":
      return None if self.is_offroad() else self.bookmarks(text)

    value = request.get("value") if request.keys() == {"type", "value"} else None
    async with self._video_setting_lock:
      return await asyncio.to_thread(self._set_road_video, value)

  def _personality_reply(self, kind: str, request: dict) -> str:
    ok = kind == "getPersonality" and request.keys() == {"type"}
    value = request.get("value")
    if (kind == "setPersonality" and request.keys() == {"type", "value"}
        and type(value) is int and value in (0, 1, 2) and self.params.get_bool("HioniqFrame")):
      try:
        self.params.put("LongitudinalPersonality", value, block=True)
        ok = True
      except (OSError, RuntimeError):
        cloudlog.exception("hioniq bridge: personality could not be written")
    stored = self.params.get("LongitudinalPersonality")
    if stored is None and not Path(self.params.get_param_path("LongitudinalPersonality")).exists():
      stored = self.params.get_default_value("LongitudinalPersonality")
    if type(stored) is not int or stored not in (0, 1, 2):
      stored = None
      ok = False
    if kind == "setPersonality":
      ok = ok and value == stored
    return json.dumps({"type": "personalityAck", "ok": ok, "stored": stored})

  def _stored(self, key: str) -> bytes | None:
    try:
      return Path(self.params.get_param_path(key)).read_bytes()
    except OSError:
      return None

  def _speed_limit_reply(self, kind: str, request: dict) -> str:
    ok = kind == "getSpeedLimit" and request.keys() == {"type"}
    follow = request.get("follow")
    offset = request.get("offsetKph")
    if (kind == "setSpeedLimit" and request.keys() == {"type", "follow", "offsetKph"}
        and type(follow) is bool and type(offset) is int and MIN_OFFSET_KPH <= offset <= MAX_OFFSET_KPH
        and self.params.get_bool("HioniqFrame")):
      try:
        # The planner follows each write while driving. Off goes first and on goes last, so it never uses the new
        # allowance with the old switch. Params drops a write error, so the first is confirmed from its file
        # before the second: a default or a normalised value is no proof.
        wanted = str(offset).encode()
        if not follow and self._stored(FOLLOW_PARAM) != b"0":
          self.params.put_bool("FollowRoadSpeedLimit", False, block=True)
        if (follow or self._stored(FOLLOW_PARAM) == b"0") and self._stored(OFFSET_PARAM) != wanted:
          self.params.put("SpeedLimitOffsetKph", offset, block=True)
        if follow and self._stored(FOLLOW_PARAM) != b"1" and self._stored(OFFSET_PARAM) == wanted:
          self.params.put_bool("FollowRoadSpeedLimit", True, block=True)
        ok = True
      except (OSError, RuntimeError):
        cloudlog.exception("hioniq bridge: speed limit settings could not be written")
    stored_follow = self.params.get(FOLLOW_PARAM, return_default=True)
    stored_offset = read_offset_kph(self.params)
    if kind == "setSpeedLimit":
      ok = ok and follow == stored_follow and offset == stored_offset
    return json.dumps({"type": "speedLimitAck", "ok": ok, "follow": stored_follow, "offsetKph": stored_offset})

  def _set_road_video(self, value: Any) -> str:
    current = int(road_video_allowed(self.params_dir))
    asked = type(value) is int and value in (0, 1) and self.params.get_bool("HioniqFrame")
    if asked and value != current:
      try:
        self.settings.change("HioniqRoadVideo", bool(value), bool(current))
      except (OSError, RuntimeError):
        cloudlog.exception("hioniq bridge: video consent could not be written")
      current = int(road_video_allowed(self.params_dir))  # what is stored decides, also after an error
    ok = asked and value == current
    return json.dumps({"type": "roadVideoAck", "ok": ok, "value": current})

  async def step(self) -> None:
    """One tick: every check_s follow wlan0 and sample CPU; every tick refresh the client count and the status."""
    now = self.clock()
    if self.stopped:
      self.status.flush(now)
      return
    offroad = self.is_offroad()
    if isinstance(self.session, Session):
      allow_road = bool(self.session.host and self.token) and road_video_allowed(self.params_dir)
      permission_changed = self.session.allow_road != allow_road and not self._video_setting_lock.locked()
      if permission_changed or self.session.offroad != offroad:
        # Apply changes on the same Wi-Fi address and reuse existing subscriptions.
        await self._drop()
        self._next_check = None
    if self.recorder_factory is not None and self._was_offroad != offroad:
      self._was_offroad = offroad
      if not offroad:
        self.recorder = self.recorder_factory(self.params_dir)
      elif self.recorder is not None:
        await asyncio.to_thread(self.recorder.close, RECORDER_CLOSE_S)
        self._recorder_cpu += self.recorder.cpu_s
        self.recorder = None
    if self._next_check is None or now >= self._next_check:
      self._next_check = now + self.check_s
      recording_cpu = self.recorder.cpu_s if self.recorder is not None else 0.0
      if self.guard.over(now, self.cpu_clock() - self._recorder_cpu - recording_cpu):
        await self._trip(now)
        return
      await self._follow_token()
      await self._follow(usable_ipv4(self.lookup(self.iface)), now)
    elif self.session is not None and self.session.failed:
      cloudlog.warning("hioniq bridge: the live reader ended; rebuilding at the next check")
      await self._drop()
      self.status.set(now, state="error")
    self.status.set(now, clients=self.session.clients if self.session is not None else 0)
    self.status.flush(now)

  async def step_guarded(self) -> None:
    try:
      await self.step()
    except Exception:
      cloudlog.exception("hioniq bridge failed; stopped until the next drive")
      self._stop_for_this_drive(self.clock(), "error")

  def begin(self) -> None:
    """The screen sees "starting" before the first bind."""
    self.status.flush(self.clock())

  async def run(self, tick_s: float = TICK_S) -> None:
    self.begin()
    while True:
      await self.step_guarded()
      await asyncio.sleep(tick_s)

  async def _follow(self, addr: str | None, now: float) -> None:
    if self.session is not None and (self.session.host != addr or self.session.failed):
      await self._drop()
    if addr is None:
      self.status.set(now, state="no_wifi", addr="")
      if self.recorder is not None and self.session is None and not self.is_offroad():
        session = self.make_session(None, self.port, self.token)
        await session.start()  # binds nothing, so it cannot fail like a listening one
        self.session = session
      return
    if self.session is None:
      self.status.set(now, state="starting", addr=addr)
      session = self.make_session(addr, self.port, self.token)
      try:
        await session.start()
      except OSError as e:
        cloudlog.warning(f"hioniq bridge: cannot listen on {addr}:{self.port}: {e}")
        self.status.set(now, state="error")
        return
      self.session = session
      self.status.set(now, state="serving")

  async def _follow_token(self) -> None:
    """The screen's 「토큰 새로 만들기」 writes a new token: the next session uses it, and the current one is dropped so
    phones on the old token are cut off. Only the session is rebuilt; it reuses the shared bus, so no new msgq slots
    and no launch budget. An empty token is ignored: Broadcaster(None) would let every client in."""
    token = self.params.get("HioniqBridgeToken")
    if not token or token == self.token:
      return
    self.token = token
    if self.session is not None:
      await self._drop()

  async def _drop(self) -> None:
    session, self.session = self.session, None
    await session.stop()

  async def _trip(self, now: float) -> None:
    self._stop_for_this_drive(now, "cpu")
    cloudlog.warning(f"hioniq bridge: CPU over {self.guard.limit:.0%} of a core for {self.guard.window_s:.0f} s; stopped until the next drive")
    if self.session is not None:
      await self._drop()

  def _stop_for_this_drive(self, now: float, state: str) -> None:
    """Status first (the screen shows why), then the latch that makes the manager stop this process."""
    self.stopped = True
    self.status.set(now, state=state, clients=0)
    self.status.flush(now, force=True)
    self.params.put_bool("HioniqBridgeTripped", True, block=True)  # the latch must outlive an os._exit right after


def _exit_on_signal(params: Any, keep_status: Callable[[], bool], recorder: Callable[[], Any] = lambda: None) -> None:
  """The manager's stop: leave within its tick, without draining clients or joining the reader. The frame log gets
  RECORDER_CLOSE_S to write what is queued and its footer (the manager waits 5 s before SIGKILL)."""
  def handler(signum: int, frame: Any) -> None:
    if not keep_status():
      params.remove("HioniqBridgeStatus")  # nothing stale for the screen; cpu and error stay until the next start
    log = recorder()
    if log is not None:
      try:
        log.close(RECORDER_CLOSE_S)
      except Exception:
        cloudlog.exception("hioniq bridge: frame log close failed")
    os._exit(0)

  signal.signal(signal.SIGINT, handler)
  signal.signal(signal.SIGTERM, handler)


def main(lookup: Callable[[str], str | None] = iface_ipv4, iface: str = IFACE, port: int = PORT,
         cpu_limit: float = CPU_LIMIT, cpu_window_s: float = CPU_WINDOW_S, check_s: float = CHECK_S,
         cpu_grace_s: float = CPU_STARTUP_GRACE_S) -> None:
  params = Params()
  count_launch(params)  # first, so a crash anywhere after it is counted
  os.nice(10)
  failed = False
  bridge: Bridge | None = None
  _exit_on_signal(params, lambda: failed or (bridge is not None and bridge.stopped), lambda: bridge.recorder if bridge else None)
  try:
    from openpilot.selfdrive.hioniq import diagnostics, stock, ws  # noqa: F401  fail here, inside the guard, not at the first bind
    stock.install()
    token = ensure_token(params)
    from openpilot.selfdrive.hioniq.frame_log import make_recorder
    bridge = Bridge(params, token, lookup=lookup, iface=iface, port=port, guard=CpuGuard(cpu_limit, cpu_window_s, cpu_grace_s), check_s=check_s,
                    recorder_factory=make_recorder)
  except Exception:
    cloudlog.exception("hioniq bridge could not start; stopped until the next drive")
    failed = True
    params.put("HioniqBridgeStatus", {"state": "error", "addr": "", "port": port, "clients": 0, "since": round(time.monotonic(), 3)}, block=True)
    params.put_bool("HioniqBridgeTripped", True, block=True)
    while True:
      signal.pause()
  asyncio.run(bridge.run(tick_s=min(TICK_S, check_s)))


if __name__ == "__main__":
  main()
