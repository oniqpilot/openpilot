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
from unittest.mock import patch
from pathlib import Path

import websocket

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.hioniq import bridged
from openpilot.selfdrive.hioniq.bridged import Bridge, ensure_token
from openpilot.selfdrive.hioniq.stock import StockAdapter


class TestCpuGuard(unittest.TestCase):
  def test_default_one_core_limit(self):
    for cpu_seconds, expected in ((18.0, False), (18.01, True)):
      with self.subTest(cpu_seconds=cpu_seconds):
        guard = bridged.CpuGuard(grace_s=0)
        self.assertFalse(guard.over(0, 0))
        self.assertEqual(guard.over(30, cpu_seconds), expected)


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


class TestDefaultBus(unittest.TestCase):
  """The bus main() really opens (diagnostics.DiagnosticBus on stock.StockBus), on this machine's msgq: stock services
  in, fork-shaped events out, hioniqBody folded into carState.bodyState."""

  def test_reads_stock_msgq_through_the_adapter(self):
    self.enterContext(OpenpilotPrefix())
    from openpilot.cereal import messaging
    pm = messaging.PubMaster(["carState", "hioniqBody", "extrinsicsCalibration"])
    bus = bridged.SharedBus()("127.0.0.1")
    self.assertIn("extrinsicsCalibration", bus.services)
    got: dict[str, object] = {}
    for _ in range(40):
      body = messaging.new_message("hioniqBody", valid=True)  # stock default is False; bodyd sends valid
      body.hioniqBody.enabled = True
      body.hioniqBody.locked = "yes"
      pm.send("hioniqBody", body)
      cs = messaging.new_message("carState")
      cs.carState.vEgo = 12.5
      pm.send("carState", cs)
      pm.send("extrinsicsCalibration", messaging.new_message("extrinsicsCalibration"))
      time.sleep(0.02)
      got.update((e.which(), e) for e in bus.receive())
      if "carState" in got and "liveCalibration" in got and getattr(got["carState"].carState, "bodyState", None) is not None:
        break  # a sub socket made before its first message skips one receive (msgq reader reset), so a few rounds
    self.assertIn("liveCalibration", got, "read by its fork name")
    self.assertNotIn("hioniqBody", got, "consumed by the adapter")
    car = got["carState"].carState
    self.assertEqual(car.vEgo, 12.5)
    self.assertTrue(car.bodyState.locked)


class TestFrameLog(unittest.TestCase):
  def test_the_log_keeps_what_the_phone_was_sent(self):
    """Broadcaster.on_sent -> FrameRecorder.sent across ws.py: each logged frame is a payload the client received."""
    import zstandard
    from openpilot.selfdrive.hioniq.frame_log import FILENAME, FrameRecorder
    self.enterContext(OpenpilotPrefix())
    d = Path(self.enterContext(tempfile.TemporaryDirectory()))
    route = "0000002a--0123456789"
    (d / "params").mkdir()
    (d / "params" / "CurrentRoute").write_text(route)
    (d / "realdata" / f"{route}--0").mkdir(parents=True)
    recorder = FrameRecorder(d / "params", root=d / "realdata", meta=dict)
    port = free_port()
    bus = bridged.SharedBus(lambda addr: FreshBus())
    bridge = Bridge(Params(), "tok", lookup=lambda iface: "127.0.0.1", port=port, recorder=recorder,
                    session=bridged.live_session(d / "params", bus, lambda: recorder), check_s=0.3)
    sent: list[dict] = []

    async def scenario():
      bridge.begin()
      while bridge.session is None:
        await bridge.step()
        await asyncio.sleep(0.05)
      client = await asyncio.to_thread(connect, f"ws://127.0.0.1:{port}/?token=tok")
      for _ in range(5):
        sent.append(json.loads(await asyncio.to_thread(client.recv)))
      client.close()
      await bridge.session.stop()

    asyncio.run(scenario())
    recorder.step()
    recorder.close()
    data = (d / "realdata" / f"{route}--0" / FILENAME).read_bytes()
    lines = [json.loads(x) for x in zstandard.ZstdDecompressor().stream_reader(data, read_across_frames=True).read().splitlines()]
    logged = [line["frame"] for line in lines if line["k"] == "frame"]
    self.assertTrue(logged)
    self.assertTrue(all(frame["version"] == 2 for frame in logged))
    self.assertTrue(any(frame in sent for frame in logged), "a logged frame is byte for byte one the phone got")


class TestBridge(unittest.TestCase):
  def setUp(self):
    self.enterContext(OpenpilotPrefix())  # a params dir of its own: the runner runs test files in parallel
    self.params = Params()

  def test_revocation_closes_active_video_even_before_the_next_address_check(self):
    from unittest.mock import AsyncMock
    params = self.params
    token = ensure_token(params)
    params.put_bool("HioniqRoadVideo", True, block=True)
    bridge = Bridge(params, token, lookup=lambda _: None)
    active = bridge.make_session("127.0.0.1", 8765, token)
    active.stop = AsyncMock()
    bridge.session = active
    bridge._next_check = float("inf")
    self.assertTrue(active.allow_road)
    params.remove("HioniqRoadVideo")
    asyncio.run(bridge.step())
    active.stop.assert_awaited_once()
    self.assertIsNone(bridge.session)
    self.assertFalse(bridge.make_session("127.0.0.1", 8765, token).allow_road)

  def test_video_permission_is_separate_and_persists_after_a_drive(self):
    from openpilot.common.params import ParamKeyFlag
    params = self.params
    params.put_bool("HioniqFrame", True, block=True)
    bridge = Bridge(params, "test")
    def session():
      return bridge.make_session("127.0.0.1", 8765, "test")

    self.assertFalse(session().allow_road)
    params.put_bool("HioniqRoadVideo", True, block=True)
    self.assertTrue(session().allow_road)
    self.assertFalse(bridge.make_session(None, 8765, "test").allow_road)
    params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)
    self.assertTrue(session().allow_road)
    self.assertTrue(params.get_bool("HioniqFrame"))
    params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
    self.assertTrue(session().allow_road)

  def test_a_failed_first_speed_limit_write_stops_the_second(self):
    """Params drops a write error. The planner follows each write, so the allowance must not change with the old switch."""
    params = self.params
    params.put_bool("HioniqFrame", True, block=True)
    bridge = Bridge(params, "test")
    for stored, follow, offset, failing in ((True, False, -30, "put_bool"), (False, True, 30, "put")):
      with self.subTest(failing=failing):
        params.put_bool("FollowRoadSpeedLimit", stored, block=True)
        params.put("SpeedLimitOffsetKph", 0, block=True)
        with patch.object(params, failing) as lost:
          reply = json.loads(bridge._speed_limit_reply("setSpeedLimit", {"type": "setSpeedLimit", "follow": follow, "offsetKph": offset}))
        lost.assert_called_once()
        self.assertEqual(reply, {"type": "speedLimitAck", "ok": False, "follow": stored, "offsetKph": 0})
        self.assertEqual((params.get("FollowRoadSpeedLimit"), params.get("SpeedLimitOffsetKph")), (stored, 0))

  def test_a_first_speed_limit_write_that_cannot_be_read_back_stops_the_second(self):
    """The default (follow on, allowance 0) or a normalised value must not pass for the value the first write stored."""
    params = self.params
    params.put_bool("HioniqFrame", True, block=True)
    bridge = Bridge(params, "test")
    follow_file, offset_file = (Path(params.get_param_path(k)) for k in ("FollowRoadSpeedLimit", "SpeedLimitOffsetKph"))
    def lose(path, how):
      if how == "missing":
        path.unlink()
      elif how == "unreadable":
        path.chmod(0)
      else:
        path.write_bytes(b"99" if path == offset_file else b"broken")
    for how in ("missing", "unreadable", "invalid"):
      for stored, follow, offset, failing in ((True, False, -30, "put_bool"), (False, True, 0, "put")):
        with self.subTest(how=how, failing=failing):
          for path in (follow_file, offset_file):
            path.unlink(missing_ok=True)
          params.put_bool("FollowRoadSpeedLimit", stored, block=True)
          params.put("SpeedLimitOffsetKph", 10, block=True)
          first, second = (follow_file, offset_file) if stored else (offset_file, follow_file)
          before = second.read_bytes()
          with patch.object(params, failing, side_effect=lambda *_, _first=first, _how=how, **kw: lose(_first, _how)) as lost:
            bridge._speed_limit_reply("setSpeedLimit", {"type": "setSpeedLimit", "follow": follow, "offsetKph": offset})
          lost.assert_called_once()
          self.assertEqual(second.read_bytes(), before)

  def test_speed_limit_settings_never_stored_before_can_be_set(self):
    params = self.params
    params.put_bool("HioniqFrame", True, block=True)
    bridge = Bridge(params, "test")
    for follow in (True, False):
      with self.subTest(follow=follow):
        for key in ("FollowRoadSpeedLimit", "SpeedLimitOffsetKph"):
          params.remove(key)
        reply = json.loads(bridge._speed_limit_reply("setSpeedLimit", {"type": "setSpeedLimit", "follow": follow, "offsetKph": 0}))
        self.assertEqual(reply, {"type": "speedLimitAck", "ok": True, "follow": follow, "offsetKph": 0})

  def test_authenticated_app_video_setting_and_session_rebuild_on_same_wifi(self):
    params = self.params
    token = ensure_token(params)
    params.put_bool("HioniqFrame", True, block=True)
    params.put_bool("IsOffroad", True, block=True)
    port = free_port()
    url = f"ws://127.0.0.1:{port}/"
    bridge = Bridge(params, token, lookup=lambda _: "127.0.0.1", port=port)
    # A fake bus keeps this test independent of messaging and camera producers.
    bridge.make_session = bridged.live_session(bridge.params_dir, bridged.SharedBus(lambda _: FreshBus()),
                                               on_message=bridge.on_message, offroad=bridge.is_offroad)

    def request(message, ack_type="roadVideoAck"):
      ws = connect(f"{url}?token={token}")
      try:
        capabilities = ws.getheaders()["hioniq-capabilities"]
        self.assertIn("roadVideoSetting.v1", capabilities)
        self.assertIn("speedLimitSetting.v1", capabilities)
        self.assertIn("personalitySetting.v1", capabilities)
        ws.send(json.dumps(message))
        while True:
          reply = json.loads(ws.recv())
          if reply.get("type") == ack_type:
            return reply
      finally:
        ws.close()

    async def set_video(value, **extra):
      return await asyncio.to_thread(request, {"type": "setRoadVideo", "value": value, **extra})

    async def speed_limit(kind, **fields):
      return await asyncio.to_thread(request, {"type": kind, **fields}, "speedLimitAck")

    async def personality(kind, **fields):
      return await asyncio.to_thread(request, {"type": kind, **fields}, "personalityAck")

    async def scenario():
      await bridge.step()
      try:
        first = bridge.session
        self.assertIsNone(first.source)
        self.assertEqual(await asyncio.to_thread(status_of, f"{url}?token=invalid"), 401)
        self.assertEqual(await speed_limit("getSpeedLimit"),
                         {"type": "speedLimitAck", "ok": True, "follow": True, "offsetKph": 0})
        self.assertEqual(await speed_limit("setSpeedLimit", follow=False, offsetKph=-30),
                         {"type": "speedLimitAck", "ok": True, "follow": False, "offsetKph": -30})
        for follow, offset in ((True, -31), (True, 31), (1, 0), (True, 0.0), (True, True)):
          self.assertEqual(await speed_limit("setSpeedLimit", follow=follow, offsetKph=offset),
                           {"type": "speedLimitAck", "ok": False, "follow": False, "offsetKph": -30})
        for follow, offset, order in ((True, 10, ["SpeedLimitOffsetKph", "FollowRoadSpeedLimit"]),
                                      (False, -30, ["FollowRoadSpeedLimit", "SpeedLimitOffsetKph"])):
          wrote = []
          put, put_bool = bridge.params.put, bridge.params.put_bool
          with (patch.object(bridge.params, "put", side_effect=lambda k, *a, _w=wrote, _p=put, **kw: (_w.append(k), _p(k, *a, **kw))),
                patch.object(bridge.params, "put_bool", side_effect=lambda k, *a, _w=wrote, _p=put_bool, **kw: (_w.append(k), _p(k, *a, **kw)))):
            self.assertTrue((await speed_limit("setSpeedLimit", follow=follow, offsetKph=offset))["ok"])
          self.assertEqual([k for k in wrote if k in order], order)  # never the new allowance with the old switch
        params.remove("LongitudinalPersonality")
        self.assertEqual(await personality("getPersonality"),
                         {"type": "personalityAck", "ok": True, "stored": 1})
        await asyncio.to_thread(Path(params.get_param_path("LongitudinalPersonality")).write_text, "broken")
        self.assertEqual(await personality("getPersonality"),
                         {"type": "personalityAck", "ok": False, "stored": None})
        self.assertEqual(await personality("setPersonality", value=1),
                         {"type": "personalityAck", "ok": True, "stored": 1})
        self.assertEqual(await asyncio.to_thread(Path(params.get_param_path("LongitudinalPersonality")).read_text), "1")
        params.put("LongitudinalPersonality", 1, block=True)
        self.assertEqual(await personality("getPersonality"),
                         {"type": "personalityAck", "ok": True, "stored": 1})
        for value in (True, False, 1.0, "1", None, -1, 3):
          self.assertEqual(await personality("setPersonality", value=value),
                           {"type": "personalityAck", "ok": False, "stored": 1})
        self.assertFalse((await personality("setPersonality", value=0, extra=True))["ok"])
        self.assertFalse((await personality("getPersonality", value=0))["ok"])
        self.assertEqual((await set_video(True))["ok"], False)
        self.assertEqual((await set_video(1, key="HioniqFrame"))["ok"], False)
        self.assertEqual(await set_video(1), {"type": "roadVideoAck", "ok": True, "value": 1})
        await bridge.step()
        self.assertIsNot(bridge.session, first)
        self.assertIsNotNone(bridge.session._out.road_hub)

        params.put_bool("IsOffroad", False, block=True)
        await bridge.step()
        active = bridge.session
        for value in (0, 2, 1):
          self.assertEqual(await personality("setPersonality", value=value),
                           {"type": "personalityAck", "ok": True, "stored": value})
          self.assertEqual(params.get("LongitudinalPersonality"), value)
        params.put("LongitudinalPersonality", 2, block=True)  # steering wheel or comma settings
        self.assertEqual((await personality("getPersonality"))["stored"], 2)
        params.put_bool("HioniqFrame", False, block=True)
        self.assertFalse((await personality("setPersonality", value=0))["ok"])
        self.assertEqual(params.get("LongitudinalPersonality"), 2)
        params.put_bool("HioniqFrame", True, block=True)
        self.assertEqual(await speed_limit("setSpeedLimit", follow=True, offsetKph=30),
                         {"type": "speedLimitAck", "ok": True, "follow": True, "offsetKph": 30})
        self.assertEqual(await speed_limit("getSpeedLimit"),
                         {"type": "speedLimitAck", "ok": True, "follow": True, "offsetKph": 30})
        self.assertEqual(await set_video(0), {"type": "roadVideoAck", "ok": True, "value": 0})
        await bridge.step()
        self.assertIsNot(bridge.session, active)
        self.assertIsNone(bridge.session._out.road_hub)
        self.assertEqual(await set_video(1), {"type": "roadVideoAck", "ok": False, "value": 0})
        self.assertTrue(params.get_bool("HioniqFrame"))

        params.put_bool("IsOffroad", True, block=True)
        await bridge.step()
        params.put_bool("HioniqRoadVideo", True, block=True)  # comma screen
        await bridge.step()
        self.assertIsNotNone(bridge.session._out.road_hub)
        params.put_bool("HioniqRoadVideo", False, block=True)
        await bridge.step()
        self.assertIsNone(bridge.session._out.road_hub)
      finally:
        if bridge.session is not None:
          await bridge.session.stop()

    asyncio.run(scenario())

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
