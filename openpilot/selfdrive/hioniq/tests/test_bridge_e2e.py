"""The whole daemon on stock, end to end over the stdlib transport: 12.16's two aiohttp session tests
(b5f3039c openpilot/selfdrive/hioniq/tests/test_bridged.py:417 and :573), with websocket-client (the one websocket
library on the device) as the phone, and stock Params."""
import asyncio
import json
import random
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import websocket

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.hioniq import bridged
from openpilot.selfdrive.hioniq.bridged import Bridge, ensure_token
from openpilot.selfdrive.hioniq.stock import StockAdapter



def free_port() -> int:
  for port in random.sample(range(8851, 9000), 149):
    with socket.socket() as s:
      try:
        s.bind(("127.0.0.1", port))
      except OSError:
        continue
      return port
  raise RuntimeError("no free port in 8851..8999")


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


class FreshBus:
  """stock.StockBus without msgq: stock carState and modelV2 stamped now on every receive, through the same adapter."""

  def __init__(self) -> None:
    self.adapter = StockAdapter()

  def receive(self):
    from openpilot.cereal import messaging
    events = []
    for which in ("carState", "modelV2"):
      msg = messaging.new_message(which)
      msg.logMonoTime = time.monotonic_ns()
      events.append(msg.as_reader())
    return self.adapter.adapt(events)


def status_of(url: str) -> int:
  """The HTTP status a websocket upgrade gets (101 when it is served)."""
  try:
    websocket.create_connection(url, timeout=3).close()
  except websocket.WebSocketBadStatusException as e:
    return e.status_code
  return 101


def connect(url: str) -> websocket.WebSocket:
  return websocket.create_connection(url, timeout=3, header=["Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2"])


class TestSession(unittest.TestCase):
  def test_serves_on_its_host_only_and_stops_within_a_second_with_a_client_connected(self):
    port = free_port()
    source = IdleSource()

    async def scenario():
      session = bridged.Session("127.0.0.1", port, "tok", source)
      await session.start()
      self.assertEqual(await asyncio.to_thread(status_of, f"ws://127.0.0.1:{port}/"), 401)
      self.assertEqual(await asyncio.to_thread(status_of, f"ws://127.0.0.1:{port}/?token=nope"), 401)
      ws = await asyncio.to_thread(connect, f"ws://127.0.0.1:{port}/?token=tok")
      for _ in range(50):
        if session.clients == 1:
          break
        await asyncio.sleep(0.02)
      self.assertEqual(session.clients, 1)
      loop = asyncio.get_running_loop()
      t0 = loop.time()
      await session.stop()
      took = loop.time() - t0
      ws.close()
      return took

    took = asyncio.run(scenario())
    self.assertLess(took, 1.5)
    self.assertTrue(source.thread is not None and not source.thread.is_alive(), "the reader thread ended")
    with socket.socket() as s:
      # the listener is gone: the port takes a new listener (SO_REUSEADDR as the server binds, so the closed
      # connection's TIME_WAIT does not count; macOS refuses a plain bind over one, Linux does not)
      s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      s.bind(("127.0.0.1", port))
      s.listen()


class TestBridge(unittest.TestCase):
  def setUp(self):
    self.enterContext(OpenpilotPrefix())  # a params dir of its own: the runner runs test files in parallel
    self.params = Params()

  def test_a_rotation_turns_the_old_token_away_and_serves_the_new_one_without_a_new_launch(self):
    params = self.params
    params.put("HioniqBridgeLaunches", 1, block=True)  # this process's launch, as main() counts it
    old = ensure_token(params)
    self.assertEqual(params.get("HioniqBridgeToken"), old, "the token is on disk before a phone can see it")
    port = free_port()
    opened = []
    bus = bridged.SharedBus(lambda addr: opened.append(addr) or FreshBus(), on_open=lambda: bridged.count_start(params))
    with tempfile.TemporaryDirectory() as d:
      bridge = Bridge(params, old, lookup=lambda iface: "127.0.0.1", port=port, session=bridged.live_session(Path(d), bus), check_s=0.3)
      url = f"ws://127.0.0.1:{port}/"

      async def until(cond, limit_s=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + limit_s
        while not cond():
          self.assertLess(loop.time(), end, "timed out")
          await bridge.step()
          await asyncio.sleep(0.05)

      async def frame(ws) -> str:
        return await asyncio.to_thread(ws.recv)

      async def scenario():
        bridge.begin()
        await until(lambda: bridge.session is not None)
        first = bridge.session
        ws_old = await asyncio.to_thread(connect, f"{url}?token={old}")
        self.assertEqual(ws_old.getheaders().get("hioniq-protocol"), "2")
        self.assertEqual(json.loads(await frame(ws_old))["version"], 2)

        new = "rotated-token-01"
        params.put("HioniqBridgeToken", new, block=True)
        await until(lambda: bridge.session is not None and bridge.session is not first)
        self.assertEqual(bridge.status.state, "serving")

        def drain_to_close():
          try:
            while ws_old.recv():  # what was already queued
              pass
          except (websocket.WebSocketConnectionClosedException, ConnectionError):
            pass
          return ws_old.connected
        self.assertFalse(await asyncio.to_thread(drain_to_close))

        self.assertEqual(await asyncio.to_thread(status_of, f"{url}?token={old}"), 401)
        ws_new = await asyncio.to_thread(connect, f"{url}?token={new}")
        self.assertTrue(await frame(ws_new))
        second = bridge.session
        checks = bridge._next_check
        await until(lambda: bridge._next_check != checks)
        self.assertIs(bridge.session, second, "the stored token reads back equal: one rebuild only")
        ws_new.close()
        await bridge.session.stop()

      asyncio.run(scenario())
    self.assertEqual(len(opened), 1, "one set of sub sockets for both sessions")
    self.assertEqual(params.get("HioniqBridgeStarts"), 1)
    self.assertEqual(params.get("HioniqBridgeLaunches"), 1)


if __name__ == "__main__":
  unittest.main()
