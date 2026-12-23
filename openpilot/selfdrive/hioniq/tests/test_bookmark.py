"""The Hioniq car screen's bookmark button (bookmark.py): the app's request over the authenticated WebSocket, the bridge's
rate limit and Param, the UI tick that sends the standard userBookmark, and the whole path on stock msgq and Params."""
import asyncio
import struct
import time
import unittest

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.hioniq import bookmark, ws
from openpilot.selfdrive.hioniq.bookmark import ACK_FAIL, ACK_OK, KEY, MESSAGE, BookmarkRequests, BookmarkTick
from openpilot.selfdrive.hioniq.diagnostics import CAPABILITIES, DiagnosticBroadcaster
from openpilot.selfdrive.hioniq.tests.phone import connect
from openpilot.selfdrive.hioniq.tests.test_bridge_e2e import free_port
from openpilot.selfdrive.hioniq.tests.test_ws import TOKEN, Server, client_frame, read_server_frame, run


class FakeParams:
  def __init__(self, value=None, fail=False):
    self.values = {} if value is None else {KEY: value}
    self.puts = []
    self.fail = fail

  def put(self, key, value, block=False):
    if self.fail:
      raise OSError("disk")
    self.puts.append((key, value, block))
    self.values[key] = value

  def get(self, key):
    return self.values.get(key)


class TestBookmarkRequests(unittest.TestCase):
  def test_only_the_exact_request_counts(self):
    params = FakeParams()
    requests = BookmarkRequests(params, clock_ms=lambda: 1000)
    for text in ("", "bookmark", '{"type": "bookmark"}', '{"type":"bookmark"} ', '{"type":"bookmarks"}', MESSAGE.upper()):
      self.assertIsNone(requests(text), text)
    self.assertEqual(params.puts, [])
    self.assertEqual(requests(MESSAGE), ACK_OK)
    self.assertEqual(params.puts, [(KEY, [1000], False)], "asynchronous put: the event loop never waits on the disk")

  def test_the_wire_literals(self):
    # the app's BridgeClient sends and matches these exact texts
    self.assertEqual(MESSAGE, '{"type":"bookmark"}')
    self.assertEqual((ACK_OK, ACK_FAIL), ('{"type":"bookmarkAck","ok":true}', '{"type":"bookmarkAck","ok":false}'))

  def test_one_per_interval_across_every_client(self):
    self.assertLess(bookmark.MIN_INTERVAL_S, 2.0, "below the app's 2 s debounce: a press the app toasts as saved is kept")
    now = [10_000]
    params = FakeParams()
    requests = BookmarkRequests(params, clock_ms=lambda: now[0])
    self.assertEqual(requests(MESSAGE), ACK_OK)
    now[0] += 1499
    self.assertEqual(requests(MESSAGE), ACK_FAIL)
    now[0] += 1
    self.assertEqual(requests(MESSAGE), ACK_OK)
    self.assertEqual([v for _, v, _ in params.puts], [[10_000], [10_000, 11_500]], "an unread request is kept, not overwritten")
    now[0] += bookmark.FRESH_MS + 1
    self.assertEqual(requests(MESSAGE), ACK_OK)
    self.assertEqual(params.puts[-1][1], [now[0]], "stale ones are pruned")
    self.assertEqual(requests.accepted, 3)

  def test_a_failing_write_never_raises_into_the_connection(self):
    requests = BookmarkRequests(FakeParams(fail=True), clock_ms=lambda: 1)
    self.assertEqual(requests(MESSAGE), ACK_FAIL)
    self.assertEqual(requests.accepted, 0)

  def test_capability_is_advertised(self):
    self.assertIn(bookmark.CAPABILITY, [c.strip() for c in CAPABILITIES.split(",")])


class TestBookmarkTick(unittest.TestCase):
  def setUp(self):
    self.now = 50_000
    self.started = True
    self.sent = 0

  def tick(self, params, **kw):
    def send():
      self.sent += 1
    return BookmarkTick(send, lambda: self.started, params=params, clock_ms=lambda: self.now, **kw)

  def advance(self, ms=250):
    self.now += ms

  def test_a_new_fresh_request_is_sent_once(self):
    params = FakeParams()
    tick = self.tick(params)
    tick()
    params.values[KEY] = [self.now - 100]
    self.advance()
    tick()
    self.advance()
    tick()
    self.assertEqual(self.sent, 1)

  def test_two_unread_requests_are_both_sent(self):
    # the UI did not tick for 2.25 s: both requests are still fresh and both are sent (r1: the second overwrote the first)
    now = [10_000]
    params = FakeParams()
    requests = BookmarkRequests(params, clock_ms=lambda: now[0])
    tick = BookmarkTick(lambda: setattr(self, "sent", self.sent + 1), lambda: True, params=params, clock_ms=lambda: now[0])
    requests(MESSAGE)
    now[0] += 2000
    requests(MESSAGE)
    now[0] += 250
    tick()
    self.assertEqual(self.sent, 2)

  def test_a_request_written_during_the_read_is_not_lost(self):
    # r1: the clock was sampled before the read, so a request written in between looked like the future, was marked seen
    # and never sent. Now the clock is read after the Params read.
    params = FakeParams()
    clock = [self.now]
    tick = BookmarkTick(lambda: setattr(self, "sent", self.sent + 1), lambda: True, params=params, clock_ms=lambda: clock[0])

    class WritingParams(FakeParams):
      def get(inner, key):
        clock[0] += 1
        params.values[KEY] = [clock[0]]  # the bridge writes while the UI reads
        return params.values.get(key)

    tick.params = WritingParams()
    clock[0] += 250
    tick()
    self.assertEqual(self.sent, 1)

  def test_the_value_seen_at_start_is_never_replayed(self):
    tick = self.tick(FakeParams(value=[self.now - 900, self.now - 10]))  # a UI restart right after two requests
    for _ in range(4):
      tick()
      self.advance()
    self.assertEqual(self.sent, 0)

  def test_stale_offroad_and_future_requests_are_dropped(self):
    params = FakeParams()
    tick = self.tick(params)
    params.values[KEY] = [self.now - bookmark.FRESH_MS - 1]
    tick()
    self.advance()
    self.started = False
    params.values[KEY] = [self.now]
    tick()
    self.advance()
    self.started = True
    params.values[KEY] = [self.now + 10_000]  # not a monotonic time of this boot
    tick()
    params.values[KEY] = 12345  # the old INT shape, or anything not a list
    self.advance()
    tick()
    self.assertEqual(self.sent, 0)

  def test_polls_at_most_every_poll_interval(self):
    reads = []

    class CountingParams(FakeParams):
      def get(self, key):
        reads.append(key)
        return super().get(key)

    tick = self.tick(CountingParams())
    reads.clear()
    for _ in range(10):
      tick()
      self.advance(20)
    self.assertEqual(len(reads), 1, "10 frames inside 250 ms read the Param once")

  def test_never_raises_into_the_ui(self):
    def boom():
      raise RuntimeError("pm")
    params = FakeParams()
    tick = BookmarkTick(boom, lambda: True, params=params, clock_ms=lambda: self.now)
    params.values[KEY] = [self.now]
    tick()  # logged, not raised


class TestWebSocketText(unittest.TestCase):
  """ws.py passes a whole text frame from an authenticated client to on_message; nothing else."""

  def test_only_whole_text_frames_reach_the_handler(self):
    got: list[str] = []

    def handler(text):
      got.append(text)

    async def go():
      out = DiagnosticBroadcaster(TOKEN, on_message=handler)
      async with Server(out, secure=True) as s:
        for headers in ((), ("Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2")):  # v1 and v2 clients
          status, _, reader, writer = await s.connect(headers=headers)
          self.assertEqual(status, 101)
          writer.write(client_frame(ws.OP_TEXT, MESSAGE.encode())
                       + client_frame(ws.OP_TEXT, b'{"type":', fin=False) + client_frame(ws.OP_CONT, b'"bookmark"}')
                       + client_frame(ws.OP_BINARY, MESSAGE.encode())
                       + client_frame(ws.OP_TEXT, b"\xff\xfe")
                       + client_frame(ws.OP_PING, b"p"))
          await writer.drain()
          self.assertEqual(await read_server_frame(reader), (ws.OP_PONG, b"p"))
          writer.write(client_frame(ws.OP_CLOSE, struct.pack("!H", 1000)))
          await writer.drain()
          self.assertEqual((await read_server_frame(reader))[0], ws.OP_CLOSE)
    run(go())
    self.assertEqual(got, [MESSAGE, MESSAGE], "one per client: fragmented, binary and invalid UTF-8 are dropped")

  def test_the_handlers_reply_goes_back_to_that_client(self):
    async def go():
      async with Server(DiagnosticBroadcaster(TOKEN, on_message=lambda text: "ack:" + text), secure=True) as s:
        _, _, reader, writer = await s.connect()
        writer.write(client_frame(ws.OP_TEXT, MESSAGE.encode()))
        await writer.drain()
        self.assertEqual(await read_server_frame(reader), (ws.OP_TEXT, ("ack:" + MESSAGE).encode()))
        writer.close()
    run(go())

  def test_a_failing_handler_keeps_the_connection(self):
    def boom(text):
      raise RuntimeError(text)

    async def go():
      async with Server(DiagnosticBroadcaster(TOKEN, on_message=boom), secure=True) as s:
        _, _, reader, writer = await s.connect()
        writer.write(client_frame(ws.OP_TEXT, MESSAGE.encode()) + client_frame(ws.OP_PING, b"still here"))
        await writer.drain()
        self.assertEqual(await read_server_frame(reader), (ws.OP_PONG, b"still here"))
        writer.close()
    run(go())

  def test_without_a_handler_text_is_dropped_as_before(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        _, _, reader, writer = await s.connect()
        writer.write(client_frame(ws.OP_TEXT, MESSAGE.encode()) + client_frame(ws.OP_PING, b"p"))
        await writer.drain()
        self.assertEqual(await read_server_frame(reader), (ws.OP_PONG, b"p"))
        writer.close()
    run(go())


class TestEndToEnd(unittest.TestCase):
  """The phone's request through the real daemon, stock Params and msgq, to the userBookmark selfdrived reads."""

  def test_app_request_becomes_one_user_bookmark(self):
    self.enterContext(OpenpilotPrefix())
    from openpilot.cereal import messaging
    from openpilot.selfdrive.hioniq.bridged import Bridge

    params = Params()
    port = free_port()
    bridge = Bridge(params, "bookmark-e2e", lookup=lambda iface: "127.0.0.1", port=port, plain_port=free_port(), check_s=0.3)
    ui_pm = messaging.PubMaster(["bookmarkButton", "userBookmark"])  # the UI's own publisher, as layouts/main.py holds it

    def on_bookmark():  # layouts/main.py _on_bookmark_clicked
      for service in ("bookmarkButton", "userBookmark"):
        ui_pm.send(service, messaging.new_message(service, valid=True))

    tick = BookmarkTick(on_bookmark, lambda: True, params=params, poll_s=0.0)
    sm = messaging.SubMaster(["userBookmark"])
    bookmarks = []

    def collect(seconds):
      deadline = time.monotonic() + seconds
      while time.monotonic() < deadline:
        tick()
        sm.update(20)
        if sm.updated["userBookmark"]:
          bookmarks.append(sm.logMonoTime["userBookmark"])

    async def scenario():
      bridge.begin()
      while bridge.session is None:
        await bridge.step()
        await asyncio.sleep(0.05)
      client = await asyncio.to_thread(connect, port, bridge.link)
      self.assertIn("bookmark.v1", client.getheaders()["hioniq-capabilities"])
      wrong = await asyncio.to_thread(lambda: _refused(port, bridge.link))
      self.assertTrue(wrong, "a wrong secret never gets a socket to send on")
      client.send(MESSAGE)
      self.assertEqual(await asyncio.to_thread(_next_ack, client), ACK_OK)
      client.send(MESSAGE)  # inside the bridge's interval
      self.assertEqual(await asyncio.to_thread(_next_ack, client), ACK_FAIL)
      await asyncio.to_thread(collect, 1.5)
      client.close()
      await bridge.session.stop()

    collect(0.2)  # the subscriber's first update syncs to the queue
    asyncio.run(scenario())
    self.assertEqual(len(bookmarks), 1)
    self.assertEqual(bridge.bookmarks.accepted, 1)


def _next_ack(client) -> str:
  """The next bookmark ack, skipping scene frames the bridge sends meanwhile."""
  while True:
    text = client.recv()
    if '"bookmarkAck"' in text:
      return text


def _refused(port: int, link) -> bool:
  try:
    connect(port, link, secret="wrong")
  except Exception as e:  # websocket-client raises WebSocketBadStatusException on 401
    return "401" in str(e)
  return False


if __name__ == "__main__":
  unittest.main()
