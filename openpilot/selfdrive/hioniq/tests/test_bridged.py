import asyncio
import random
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.hioniq import bridged
from openpilot.selfdrive.hioniq.bridged import Bridge, CpuGuard, StatusWriter, ensure_token, iface_ipv4, usable_ipv4


class FakeClock:
  def __init__(self) -> None:
    self.now = 100.0

  def __call__(self) -> float:
    return self.now


class FakeParams:
  def __init__(self) -> None:
    self.store: dict[str, object] = {}
    self.puts: list[tuple[str, object]] = []

  def get(self, key):
    return self.store.get(key)

  def get_bool(self, key):
    return bool(self.store.get(key))

  def get_param_path(self, key=""):
    return "/nonexistent/params/d"

  def put(self, key, value):
    self.store[key] = value
    self.puts.append((key, value))

  def put_bool(self, key, value):
    self.put(key, value)

  def remove(self, key):
    self.store.pop(key, None)


class FakeSession:
  def __init__(self, log: list, host: str, port: int, token: str, fail: bool = False) -> None:
    self.log, self.host, self.port, self.token = log, host, port, token
    self.clients = 0
    self.failed = False
    self.fail = fail

  async def start(self) -> None:
    if self.fail:
      raise OSError(49, "Can't assign requested address")
    self.log.append(("start", self.host))

  async def stop(self) -> None:
    self.log.append(("stop", self.host))


class Rig:
  """A Bridge on a fake clock, a fake CPU clock, a scripted wlan0 address and fake sessions."""

  def __init__(self, addr: str | None = "10.0.0.5", cpu_per_s: float = 0.01, fail_bind: bool = False) -> None:
    self.clock = FakeClock()
    self.cpu = 0.0
    self.cpu_per_s = cpu_per_s
    self.addr = addr
    self.params = FakeParams()
    self.lookups: list[str] = []
    self.log: list = []
    self.sessions: list[FakeSession] = []
    self.fail_bind = fail_bind

    def lookup(iface: str) -> str | None:
      self.lookups.append(iface)
      return self.addr

    def session(host: str, port: int, token: str) -> FakeSession:
      s = FakeSession(self.log, host, port, token, fail=self.fail_bind)
      self.sessions.append(s)
      return s

    self.bridge = Bridge(self.params, "tok", lookup=lookup, iface="wlan9", port=8851, clock=self.clock,
                         cpu_clock=lambda: self.cpu, session=session)

  def step(self, seconds: float = 1.0) -> None:
    asyncio.run(self.bridge.step())
    self.clock.now += seconds
    self.cpu += self.cpu_per_s * seconds

  def status(self) -> dict:
    return self.params.store["HioniqBridgeStatus"]


# --- token


def test_the_token_is_made_once_and_kept():
  params = Params()
  first = ensure_token(params)
  assert len(first) >= 16 and params.get("HioniqBridgeToken") == first
  assert ensure_token(params) == first
  assert ensure_token(Params()) == first


# --- the wlan0 address


def test_iface_lookup_reads_an_interface_address_without_a_subprocess():
  loopback = "lo0" if _has_iface("lo0") else "lo"
  assert iface_ipv4(loopback) == "127.0.0.1"


def _has_iface(name: str) -> bool:
  return any(n == name for _, n in socket.if_nameindex())


def test_iface_lookup_of_a_missing_interface_is_none():
  assert iface_ipv4("nosuchif0") is None


@pytest.mark.parametrize("addr", [None, "", "0.0.0.0", "::1", "fe80::1", "not an ip", "300.1.1.1"])
def test_only_a_specific_ipv4_address_is_usable(addr):
  assert usable_ipv4(addr) is None


@pytest.mark.parametrize("addr", ["192.168.43.1", "10.47.3.9", "172.20.10.2", "127.0.0.1"])
def test_a_specific_ipv4_address_is_usable(addr):
  assert usable_ipv4(addr) == addr


def test_it_binds_the_interface_address_and_rechecks_every_5_s():
  rig = Rig()
  rig.step()
  assert rig.log == [("start", "10.0.0.5")]
  assert rig.lookups == ["wlan9"]
  for _ in range(4):
    rig.step()
  assert rig.lookups == ["wlan9"], "no lookup between checks"
  rig.step()
  assert rig.lookups == ["wlan9", "wlan9"]
  assert rig.log == [("start", "10.0.0.5")], "same address: no rebind"
  assert rig.status()["state"] == "serving" and rig.status()["addr"] == "10.0.0.5"


def test_it_rebinds_when_the_address_changes():
  rig = Rig()
  rig.step(5)
  rig.addr = "192.168.43.1"
  rig.step(5)
  assert rig.log == [("start", "10.0.0.5"), ("stop", "10.0.0.5"), ("start", "192.168.43.1")]
  assert rig.status()["addr"] == "192.168.43.1"


def test_without_an_address_it_does_not_listen():
  rig = Rig(addr=None)
  rig.step(5)
  assert rig.log == []
  assert rig.status() | {"since": 0} == {"state": "no_wifi", "addr": "", "port": 8851, "clients": 0, "since": 0}
  rig.addr = "10.0.0.5"
  rig.step(5)
  assert rig.log == [("start", "10.0.0.5")]
  rig.addr = "0.0.0.0"
  rig.step(5)
  assert rig.log[-1] == ("stop", "10.0.0.5")
  assert rig.status()["state"] == "no_wifi"


def test_it_never_binds_anything_but_the_lookup_result():
  for addr in ("0.0.0.0", "", None):
    rig = Rig(addr=addr)
    rig.step(5)
    assert rig.sessions == []


def test_a_failed_bind_is_an_error_retried_on_the_next_check():
  rig = Rig(fail_bind=True)
  rig.step()
  assert rig.status()["state"] == "error"
  assert not rig.bridge.stopped
  for _ in range(4):
    rig.step()
  assert len(rig.sessions) == 1
  rig.fail_bind = False
  rig.step()
  assert len(rig.sessions) == 2 and rig.status()["state"] == "serving"


def test_a_session_that_fails_is_torn_down_and_rebuilt():
  rig = Rig()
  rig.step()
  rig.sessions[0].failed = True
  rig.step()
  assert rig.log[-1] == ("stop", "10.0.0.5")
  assert rig.status()["state"] == "error"
  for _ in range(4):
    rig.step()
  assert rig.log[-1] == ("start", "10.0.0.5") and rig.status()["state"] == "serving"


# --- CPU guard


def test_the_guard_judges_only_a_full_window():
  guard = CpuGuard(limit=0.15, window_s=30.0, grace_s=0.0)
  assert guard.usage(0.0, 0.0) is None
  for t in range(5, 30, 5):
    assert guard.usage(float(t), t * 0.9) is None, "under 30 s of samples: no verdict even at 90 %"
  assert guard.usage(30.0, 27.0) == pytest.approx(0.9)


def test_the_window_slides():
  guard = CpuGuard(limit=0.15, window_s=30.0, grace_s=0.0)
  for t in range(0, 35, 5):
    guard.usage(float(t), 0.1 * t)
  # 10 % for 30 s, then 20 % for 30 s: at 60 s the window holds only the last 30 s.
  for t in range(35, 65, 5):
    used = guard.usage(float(t), 3.0 + 0.2 * (t - 30))
  assert used == pytest.approx(0.2)
  assert guard.over(65.0, 3.0 + 0.2 * 35) is True


@pytest.mark.parametrize("percent,trips", [(29.9, False), (30.1, True)])
def test_the_limit_is_30_percent_of_one_core(percent, trips):
  rig = Rig(cpu_per_s=percent / 100)
  for _ in range(100):
    rig.step()
  assert (rig.status()["state"] == "cpu") is trips
  assert rig.bridge.stopped is trips


def test_a_startup_spike_inside_the_grace_is_not_judged():
  rig = Rig(cpu_per_s=0.01)
  for _ in range(55):  # 100 % of a core for the first 55 s, then idle
    rig.cpu += 0.99
    rig.step()
  for _ in range(100):
    rig.step()
  assert rig.status()["state"] != "cpu" and rig.bridge.stopped is False


def test_the_daemon_entry_point_builds_its_guard_with_the_default_grace(mocker):
  """main() is the only place the production guard is built: a CPU spike inside the default grace must not trip it."""
  built: list[CpuGuard] = []

  class StubBridge:
    stopped = False

    def __init__(self, params, token, **kw) -> None:
      built.append(kw["guard"])

    async def run(self, tick_s: float) -> None:
      return None

  mocker.patch.object(bridged, "Params", FakeParams)
  mocker.patch.object(bridged, "count_launch")
  mocker.patch.object(bridged, "Bridge", StubBridge)
  mocker.patch.object(bridged, "_exit_on_signal")
  mocker.patch.object(bridged.os, "nice")
  bridged.main()  # default settings, as `python -m ...bridged` runs it

  assert len(built) == 1
  guard = built[0]
  assert guard.grace_s == bridged.CPU_STARTUP_GRACE_S
  tripped = False
  for t in range(0, 55, 5):  # 100 % of a core inside the grace, sampled as the daemon does
    tripped |= guard.over(float(t), float(t))
  assert tripped is False


def test_sustained_load_after_the_grace_still_trips():
  rig = Rig(cpu_per_s=0.5)
  for _ in range(60 + 29):
    rig.step()
  assert rig.bridge.stopped is False, "the window starts after the grace and needs 30 s"
  for _ in range(10):
    rig.step()
  assert rig.status()["state"] == "cpu"


def test_the_constants():
  assert bridged.CPU_LIMIT == 0.30
  assert bridged.CPU_STARTUP_GRACE_S == 60.0
  assert bridged.CPU_WINDOW_S == 30.0
  assert bridged.CHECK_S == 5.0
  assert bridged.PORT == 8765
  assert bridged.IFACE == "wlan0"


def test_a_trip_stops_serving_sets_the_latch_and_logs_one_line(capsys, mocker):
  warn = mocker.patch.object(bridged.cloudlog, "warning")
  rig = Rig(cpu_per_s=0.5)
  for _ in range(100):
    rig.step()
  assert rig.status()["state"] == "cpu"
  assert rig.status()["clients"] == 0
  assert rig.params.store["HioniqBridgeTripped"] is True
  assert rig.log[-1] == ("stop", "10.0.0.5")
  for _ in range(20):
    rig.step()
  assert rig.log[-1] == ("stop", "10.0.0.5"), "stays stopped"
  assert warn.call_count == 1


def test_the_trip_writes_cpu_before_the_latch():
  rig = Rig(cpu_per_s=0.5)
  for _ in range(100):
    rig.step()
  keys = [k for k, _ in rig.params.puts]
  assert keys.index("HioniqBridgeTripped") > max(i for i, (k, v) in enumerate(rig.params.puts) if k == "HioniqBridgeStatus" and v["state"] == "cpu")


def test_an_unexpected_error_latches_and_waits_instead_of_exiting():
  rig = Rig()

  def boom(iface):
    raise ValueError("boom")

  rig.bridge.lookup = boom
  asyncio.run(rig.bridge.step_guarded())
  assert rig.status()["state"] == "error"
  assert rig.params.store["HioniqBridgeTripped"] is True
  assert rig.bridge.stopped


# --- status


def test_status_carries_state_addr_port_clients_and_since():
  rig = Rig()
  rig.step()
  rig.sessions[0].clients = 1
  rig.step()
  assert rig.status() == {"state": "serving", "addr": "10.0.0.5", "port": 8851, "clients": 1, "since": 100.0}


def test_the_first_status_is_starting_then_serving_a_second_later():
  rig = Rig()
  rig.bridge.begin()
  assert rig.status() == {"state": "starting", "addr": "", "port": 8851, "clients": 0, "since": 100.0}
  rig.clock.now += 0.2
  rig.step(0.8)
  assert rig.status()["state"] == "starting", "rate limit: under a second since the first write"
  rig.step()
  assert rig.status()["state"] == "serving"


def test_status_is_written_on_change_only_and_at_most_once_a_second():
  params = FakeParams()
  status = StatusWriter(params, 8765)
  status.set(10.0, state="starting", addr="10.0.0.5")
  assert status.flush(10.0)
  status.set(10.2, state="serving")
  status.set(10.3, clients=1)
  assert not status.flush(10.3), "under a second since the last write"
  assert status.flush(11.0)
  assert params.puts[-1][1] == {"state": "serving", "addr": "10.0.0.5", "port": 8765, "clients": 1, "since": 10.2}
  assert not status.flush(13.0), "nothing changed"
  assert len(params.puts) == 2


def test_status_since_moves_only_with_the_state():
  params = FakeParams()
  status = StatusWriter(params, 8765)
  status.set(1.0, state="serving", addr="10.0.0.5")
  status.set(5.0, clients=2)
  status.flush(5.0)
  assert params.puts[-1][1]["since"] == 1.0


def test_a_forced_write_ignores_the_rate_limit():
  params = FakeParams()
  status = StatusWriter(params, 8765)
  status.set(1.0, state="serving")
  status.flush(1.0)
  status.set(1.1, state="cpu")
  assert status.flush(1.1, force=True)
  assert params.puts[-1][1]["state"] == "cpu"


# --- the real session (aiohttp, a fake live source)


class IdleSource:
  """A LiveSource stand-in: no frames, ends when stopped, and says which thread read it."""

  def __init__(self) -> None:
    self._stop = threading.Event()
    self.thread: threading.Thread | None = None

  def ticks(self):
    self.thread = threading.current_thread()
    while not self._stop.wait(0.05):
      pass
    return
    yield

  def stop(self) -> None:
    self._stop.set()


def _free_port() -> int:
  for port in random.sample(range(8851, 9000), 149):  # random: xdist workers pick at the same time
    with socket.socket() as s:
      try:
        s.bind(("127.0.0.1", port))
      except OSError:
        continue
      return port
  raise RuntimeError("no free port in 8851..8999")


def test_a_session_serves_on_its_host_only_and_stops_within_a_second_with_a_client_connected():
  import aiohttp

  port = _free_port()
  source = IdleSource()

  async def scenario():
    session = bridged.Session("127.0.0.1", port, "tok", source)
    await session.start()
    async with aiohttp.ClientSession() as http:
      async with http.get(f"http://127.0.0.1:{port}/") as resp:
        assert resp.status == 401
      ws = await http.ws_connect(f"http://127.0.0.1:{port}/?token=tok")
      for _ in range(50):
        if session.clients == 1:
          break
        await asyncio.sleep(0.02)
      assert session.clients == 1
      loop = asyncio.get_running_loop()
      t0 = loop.time()
      await session.stop()
      took = loop.time() - t0
      await ws.close()
    return took

  took = asyncio.run(scenario())
  assert took < 1.5
  assert source.thread is not None and not source.thread.is_alive(), "the reader thread ended"
  with socket.socket() as s:
    s.bind(("127.0.0.1", port))  # the port is free again


# --- msgq reader slots. Every sub socket claims a slot that msgq never frees (40 per queue, then it evicts every reader,
# openpilot's included), so one process keeps one CerealBus for its life instead of one per session.


class EmptyBus:
  def receive(self):
    return []


def test_the_shared_bus_is_made_once_until_discarded():
  made = []
  shared = bridged.SharedBus(lambda addr: made.append(addr) or EmptyBus())
  first = shared("127.0.0.1")
  assert shared("127.0.0.1") is first
  shared.discard()
  assert shared("127.0.0.1") is not first
  assert len(made) == 2


def test_opening_the_bus_is_what_counts_a_launch():
  events = []
  shared = bridged.SharedBus(lambda addr: events.append("make") or EmptyBus(), on_open=lambda: events.append("count"))
  shared("127.0.0.1")
  shared("127.0.0.1")
  assert events == ["count", "make"], "counted before subscribing, so a crash while subscribing still counts"
  shared.discard()
  shared("127.0.0.1")
  assert events == ["count", "make", "count", "make"], "a new bus claims new slots"


def test_rebinding_reuses_one_cereal_bus(tmp_path):
  made = []
  make = bridged.live_session(tmp_path, bridged.SharedBus(lambda addr: made.append(addr) or EmptyBus()))
  port = _free_port()

  async def scenario():
    for _ in range(3):
      session = make("127.0.0.1", port, "tok")
      await session.start()
      await asyncio.sleep(0.2)
      await session.stop()

  asyncio.run(scenario())
  assert len(made) == 1, "three sessions, one set of sub sockets"


def test_a_reader_that_does_not_stop_in_time_gives_up_its_bus():
  release = threading.Event()

  class StuckSource:
    def ticks(self):
      release.wait(5)
      return
      yield

    def stop(self):
      pass

  stuck = []

  async def scenario():
    session = bridged.Session("127.0.0.1", _free_port(), "tok", StuckSource(), on_stuck=lambda: stuck.append(True))
    await session.start()
    await session.stop()
    release.set()

  asyncio.run(scenario())
  assert stuck == [True], "a thread may still hold the bus: the next session must not share it"


# --- token rotation: the screen writes a new HioniqBridgeToken; the running bridge takes it at its next check by
# rebuilding only the session, on the same bus, so it costs no msgq slots and no launch budget.


def test_a_new_token_rebuilds_the_session_at_the_next_check():
  rig = Rig()
  rig.step()
  rig.params.store["HioniqBridgeToken"] = "new"
  for _ in range(4):
    rig.step()
  assert rig.log == [("start", "10.0.0.5")], "not between checks"
  rig.step()
  assert rig.log == [("start", "10.0.0.5"), ("stop", "10.0.0.5"), ("start", "10.0.0.5")]
  assert [s.token for s in rig.sessions] == ["tok", "new"]
  assert rig.status()["state"] == "serving"
  for _ in range(5):
    rig.step()
  assert len(rig.sessions) == 2, "the same token again: no rebuild"


@pytest.mark.parametrize("stored", [None, ""])
def test_a_missing_token_keeps_the_current_one(stored):
  """An empty token must never reach the Broadcaster: Broadcaster(None) would let every client in."""
  rig = Rig()
  rig.params.store["HioniqBridgeToken"] = stored
  for _ in range(11):
    rig.step()
  assert [s.token for s in rig.sessions] == ["tok"]


def test_a_token_changed_without_wifi_is_used_by_the_next_session():
  rig = Rig(addr=None)
  rig.step(5)
  rig.params.store["HioniqBridgeToken"] = "new"
  rig.step(5)
  assert rig.sessions == []
  rig.addr = "10.0.0.5"
  rig.step(5)
  assert [s.token for s in rig.sessions] == ["new"]


class FreshBus:
  """carState and modelV2 stamped now on every receive: LiveReader makes a frame each tick."""

  def receive(self):
    from openpilot.cereal import messaging
    events = []
    for which in ("carState", "modelV2"):
      msg = messaging.new_message(which)
      msg.logMonoTime = time.monotonic_ns()
      events.append(msg.as_reader())
    return events


def test_a_rotation_turns_the_old_token_away_and_serves_the_new_one_without_a_new_launch(tmp_path):
  import aiohttp

  params = Params()
  params.put_int("HioniqBridgeLaunches", 1)  # this process's launch, as main() counts it
  old = ensure_token(params)
  port = _free_port()
  opened = []
  bus = bridged.SharedBus(lambda addr: opened.append(addr) or FreshBus(), on_open=lambda: bridged.count_start(params))
  bridge = Bridge(params, old, lookup=lambda iface: "127.0.0.1", port=port, session=bridged.live_session(tmp_path, bus),
                  check_s=0.3)
  url = f"http://127.0.0.1:{port}/"

  async def until(cond, limit_s=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + limit_s
    while not cond():
      assert loop.time() < end, "timed out"
      await bridge.step()
      await asyncio.sleep(0.05)

  async def frame(ws) -> bool:
    msg = await ws.receive(timeout=3.0)
    return msg.type in (aiohttp.WSMsgType.BINARY, aiohttp.WSMsgType.TEXT)

  async def scenario():
    bridge.begin()
    await until(lambda: bridge.session is not None)
    first = bridge.session
    async with aiohttp.ClientSession() as http:
      ws_old = await http.ws_connect(f"{url}?token={old}")
      assert await frame(ws_old)

      new = "rotated-token-01"
      params.put("HioniqBridgeToken", new)
      await until(lambda: bridge.session is not None and bridge.session is not first)
      assert bridge.status.state == "serving"

      msg = await ws_old.receive(timeout=3.0)
      while msg.type in (aiohttp.WSMsgType.BINARY, aiohttp.WSMsgType.TEXT):  # what was already queued
        msg = await ws_old.receive(timeout=3.0)
      assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED)

      async with http.get(f"{url}?token={old}") as resp:
        assert resp.status == 401
      ws_new = await http.ws_connect(f"{url}?token={new}")
      assert await frame(ws_new)
      second = bridge.session
      checks = bridge._next_check
      await until(lambda: bridge._next_check != checks)
      assert bridge.session is second, "the stored token reads back equal: one rebuild only"
      await ws_new.close()
    await bridge.session.stop()

  asyncio.run(scenario())
  assert len(opened) == 1, "one set of sub sockets for both sessions"
  assert params.get_int("HioniqBridgeStarts") == 1
  assert params.get_int("HioniqBridgeLaunches") == 1


def test_default_shared_bus_subscribes_to_and_reads_diagnostics(monkeypatch):
  from types import SimpleNamespace

  from openpilot.selfdrive.hioniq.hioniq_bridge import live

  messages = {service: object() for service in ("longitudinalPlan", "carControl", "liveCalibration", "carrotMan")}

  def sub_sock(service, *, addr, conflate=False):
    assert addr == "127.0.0.1"
    if service in messages:
      assert conflate
    return SimpleNamespace(receive=lambda *, non_blocking: messages.get(service))

  messaging = SimpleNamespace(sub_sock=sub_sock, log_from_bytes=lambda raw: raw, drain_sock_raw=lambda _: [])
  monkeypatch.setattr(live, "_cereal", lambda: (None, messaging))
  bus = bridged.SharedBus()("127.0.0.1")
  assert bus.receive() == list(messages.values())


# --- the frame log


def test_without_wifi_a_recorder_keeps_a_socketless_session():
  """With the frame log on, no wlan0 address still reads the bus (host None: nothing listens); an address replaces it."""
  rig = Rig(addr=None)
  rig.bridge.recorder = SimpleNamespace(cpu_s=0.0)
  rig.step()
  assert rig.log == [("start", None)] and rig.status()["state"] == "no_wifi"
  rig.step(bridged.CHECK_S)
  assert rig.log == [("start", None)]  # kept, not rebuilt every check
  rig.addr = "10.0.0.5"
  rig.step(bridged.CHECK_S)
  assert rig.log == [("start", None), ("stop", None), ("start", "10.0.0.5")] and rig.status()["state"] == "serving"
  rig.addr = None
  rig.step(bridged.CHECK_S)
  assert rig.log[-2:] == [("stop", "10.0.0.5"), ("start", None)]


def test_without_wifi_the_real_startup_still_feeds_the_recorder(tmp_path):
  """The real Bridge + Session path with no wlan0 address and no fake session: the reader task must run, or no frame ever
  reaches the recorder (a drive without Wi-Fi is not recorded)."""
  import json
  from dataclasses import dataclass

  import zstandard

  from openpilot.selfdrive.hioniq.frame_log import FILENAME, FrameRecorder

  @dataclass(frozen=True)
  class Tick:
    tick_ns: int
    stream: int | None = None
    inputs: None = None

  class Frames:
    def __init__(self) -> None:
      self._stop = threading.Event()

    def ticks(self):
      for i in range(1, 11):
        yield Tick(i * 100_000_000, 0), i * 100_000_000
      while not self._stop.wait(0.02):
        pass

    def stop(self) -> None:
      self._stop.set()

  route = "0000002a--0123456789"
  (tmp_path / "params").mkdir()
  (tmp_path / "params" / "CurrentRoute").write_text(route)
  (tmp_path / "realdata" / f"{route}--0").mkdir(parents=True)
  recorder = FrameRecorder(tmp_path / "params", root=tmp_path / "realdata", meta=lambda: {}, encode=lambda f, t: json.dumps({"t": t}))
  clock = FakeClock()
  bridge = Bridge(FakeParams(), "tok", lookup=lambda _: None, clock=clock, cpu_clock=lambda: 0.0, recorder=recorder,
                  session=lambda host, port, token: bridged.Session(host, port, token, Frames(), recorder=recorder))

  async def scenario():
    await bridge.step()
    assert bridge.session is not None and bridge.session.host is None
    for _ in range(100):
      if recorder._queue:
        break
      await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    await bridge.session.stop()

  asyncio.run(scenario())
  recorder.step()
  recorder.close()
  data = (tmp_path / "realdata" / f"{route}--0" / FILENAME).read_bytes()
  text = zstandard.ZstdDecompressor().stream_reader(data, read_across_frames=True).read().decode()
  assert text.count('"k":"frame"') == 10  # all ten ticks of the real reader reached the file


def test_without_a_recorder_no_wifi_means_no_session():
  rig = Rig(addr=None)
  rig.step()
  assert rig.log == [] and rig.status()["state"] == "no_wifi"


def test_the_recorder_cpu_is_not_the_bridge_cpu():
  cpu = [10.0]
  recorder = SimpleNamespace(cpu_s=4.0)
  bridge = Bridge(FakeParams(), "tok", lookup=lambda _: None, cpu_clock=lambda: cpu[0], session=lambda *a: None, recorder=recorder)
  assert bridge.cpu_clock() == 6.0
