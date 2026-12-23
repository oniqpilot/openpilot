"""ws.py, the bridge's standard-library WebSocket transport: the 12.16 wire, the token, and what a LAN peer cannot do."""
import asyncio
import base64
import json
import hashlib
import hmac
import os
import socket
import struct
import threading
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest import mock

from openpilot.selfdrive.hioniq import link_identity, ws
from openpilot.selfdrive.hioniq.diagnostics import CAPABILITIES, PLAIN_CAPABILITIES, DiagnosticBroadcaster
from openpilot.selfdrive.hioniq.tests.phone import bearer, client_context, identity, many_connections

TOKEN = "t0ken-for-tests"


@dataclass(frozen=True)
class Frame:
  n: int
  carStateAgeMs: int | None = None
  stream: int = 0

  def to_json(self) -> str:
    return json.dumps({"n": self.n, "carStateAgeMs": self.carStateAgeMs})


def client_frame(opcode: int, payload: bytes = b"", masked: bool = True, fin: bool = True) -> bytes:
  head = bytes([(0x80 if fin else 0) | opcode])
  n = len(payload)
  mask_bit = 0x80 if masked else 0
  if n < 126:
    head += bytes([mask_bit | n])
  elif n < 1 << 16:
    head += bytes([mask_bit | 126]) + struct.pack("!H", n)
  else:
    head += bytes([mask_bit | 127]) + struct.pack("!Q", n)
  if not masked:
    return head + payload
  key = os.urandom(4)
  return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


async def read_server_frame(reader):
  b0, b1 = await reader.readexactly(2)
  n = b1 & 0x7F
  if n == 126:
    n = struct.unpack("!H", await reader.readexactly(2))[0]
  elif n == 127:
    n = struct.unpack("!Q", await reader.readexactly(8))[0]
  assert not b1 & 0x80, "server frames are never masked"
  return b0 & 0x0F, await reader.readexactly(n)


class Server:
  """A broadcaster behind a WsServer on an ephemeral loopback port, plain or as the encrypted link."""

  def __init__(self, out, secure=False, **kw):
    self.out, self.secure = out, secure
    if secure:
      out.secret = identity().secret
      if isinstance(out, DiagnosticBroadcaster):
        out.v2.secret = out.secret
      kw["tls"] = link_identity.server_context(identity())
    self.server = ws.WsServer(out.handle, **kw)

  async def __aenter__(self):
    await self.server.start("127.0.0.1", 0)
    self.port = self.server.port
    return self

  async def __aexit__(self, *exc):
    await self.out.close(drain_s=0)
    await self.server.cleanup()

  async def connect(self, query=None, headers=(), key=None, raw_head=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", self.port, ssl=client_context() if self.secure else None)
    if query is None:
      query = "" if self.secure else "?token=" + TOKEN
      headers = (*headers, bearer(identity())) if self.secure else headers
    key = key or base64.b64encode(os.urandom(16)).decode()
    lines = [f"GET /{query} HTTP/1.1", "Host: x", "Upgrade: websocket", "Connection: Upgrade",
             f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13", *headers]
    writer.write(raw_head if raw_head is not None else ("\r\n".join(lines) + "\r\n\r\n").encode())
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
    status = int(head.split(b" ", 2)[1])
    hdrs = {}
    for line in head.decode().split("\r\n")[1:]:
      if ":" in line:
        k, v = line.split(":", 1)
        hdrs[k.strip().lower()] = v.strip()
    if status == 101:
      self.assert_accept(key, hdrs)
    return status, hdrs, reader, writer

  @staticmethod
  def assert_accept(key, hdrs):
    assert hdrs["sec-websocket-accept"] == ws.accept_key(key)


def run(coro):
  return asyncio.run(asyncio.wait_for(coro, 10))


class TestHandshake(unittest.TestCase):
  def test_accept_key_is_rfc6455(self):
    self.assertEqual(ws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")  # RFC 6455 1.3

  def test_discovery_proves_identity_without_a_token_or_stream(self):
    async def go():
      nonce = "ab" * 32
      async with Server(DiagnosticBroadcaster(TOKEN)) as s:
        status, headers, reader, writer = await s.connect(raw_head=(
          f"GET /?hioniq_discovery={nonce} HTTP/1.1\r\nHost: 192.168.1.99\r\n\r\n").encode())
        self.assertEqual(status, 200)
        challenge = headers["hioniq-discovery-challenge"]
        expected = hmac.new(TOKEN.encode(), ("hioniq-discovery-v1:" + nonce + ":127.0.0.1:" + challenge).encode(),
                            hashlib.sha256).hexdigest()
        self.assertEqual(headers["content-length"], "64")
        self.assertEqual((await reader.read()).decode(), expected)
        self.assertEqual(s.out.count, 0)
        self.assertEqual(s.out.v2.count, 0)
        writer.close()
    run(go())

  def test_discovery_authorization_negotiates_v2_once_and_expires(self):
    async def go():
      async with Server(DiagnosticBroadcaster(TOKEN)) as s:
        async def discover():
          _, headers, reader, writer = await s.connect(query="?hioniq_discovery=" + "a" * 64)
          await reader.read()
          writer.close()
          return headers["hioniq-discovery-challenge"]

        def authorization(nonce):
          proof = hmac.new(TOKEN.encode(), ("hioniq-connect-v1:" + nonce + ":127.0.0.1").encode(), hashlib.sha256).hexdigest()
          return ("Hioniq-Discovery-Authorization: " + nonce + ":" + proof,
                  "Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2")

        challenge = await discover()
        status, headers, _, writer = await s.connect(query="", headers=authorization(challenge))
        self.assertEqual((status, headers["hioniq-protocol"]), (101, "2"))
        writer.close()
        status, _, _, writer = await s.connect(query="", headers=authorization(challenge))
        self.assertEqual(status, 401)
        writer.close()

        challenge = await discover()
        s.out._challenges = dict.fromkeys(s.out._challenges, 0)
        status, _, _, writer = await s.connect(query="", headers=authorization(challenge))
        self.assertEqual(status, 401)
        writer.close()

        challenge = await discover()
        wrong = ("Hioniq-Discovery-Authorization: " + challenge + ":" + "0" * 64,)
        status, _, _, writer = await s.connect(query="", headers=wrong)
        self.assertEqual(status, 401)
        writer.close()
        status, _, _, writer = await s.connect(query="", headers=authorization(challenge))
        self.assertEqual(status, 401)
        writer.close()
    run(go())

  def test_discovery_challenges_are_bounded_and_bound_to_peer_and_local(self):
    out = ws.Broadcaster(TOKEN)
    request = ws.Request("/", {"hioniq_discovery": "a" * 64}, {}, "192.168.1.2", "192.168.1.3")
    answer = out.handle(request)
    nonce = answer.headers["Hioniq-Discovery-Challenge"]
    proof = hmac.new(TOKEN.encode(), ("hioniq-connect-v1:" + nonce + ":192.168.1.3").encode(), hashlib.sha256).hexdigest()
    headers = {"hioniq-discovery-authorization": [nonce + ":" + proof]}
    self.assertFalse(out.authorized(ws.Request("/", {}, headers, "192.168.1.4", request.local)))
    self.assertFalse(out.authorized(ws.Request("/", {}, headers, request.remote, "192.168.1.5")))
    self.assertTrue(out.authorized(ws.Request("/", {}, headers, request.remote, request.local)))
    for _ in range(128):
      self.assertEqual(out.handle(request).status, 200)
    self.assertEqual(out.handle(request).status, 503)
    self.assertEqual(len(out._challenges), 128)

  def test_discovery_rejects_bad_nonces_paths_and_missing_token(self):
    async def go():
      for token in (TOKEN, None, ""):
        async with Server(ws.Broadcaster(token)) as s:
          for path, nonce in (("/", ""), ("/", "a" * 63), ("/", "A" * 64), ("/", "z" * 64),
                              ("/other", "a" * 64), ("/", "a" * 64)):
            if token and path == "/" and nonce == "a" * 64:
              continue
            status, _, _, writer = await s.connect(raw_head=(
              f"GET {path}?hioniq_discovery={nonce} HTTP/1.1\r\nHost: x\r\n\r\n").encode())
            self.assertEqual(status, 400)
            writer.close()
    run(go())

  def test_a_wrong_or_missing_token_gets_401_before_any_upgrade(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        for query in ("", "?token=", "?token=wrong", "?token=" + TOKEN + "x", "?token=a&token=" + TOKEN):
          status, _, _, w = await s.connect(query)
          self.assertEqual(status, 401, query)
          w.close()
        self.assertEqual(s.out.count, 0)
    run(go())

  def test_the_right_token_upgrades_and_frames_flow(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        status, _, reader, writer = await s.connect()
        self.assertEqual(status, 101)
        for _ in range(50):
          if s.out.count:
            break
          await asyncio.sleep(0.01)
        s.out.offer(Frame(1), asyncio.get_running_loop().time())
        opcode, payload = await read_server_frame(reader)
        self.assertEqual((opcode, json.loads(payload)["n"]), (ws.OP_TEXT, 1))
        writer.close()
    run(go())

  def test_bad_requests(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        status, *_ = await s.connect(raw_head=b"POST / HTTP/1.1\r\n\r\n")
        self.assertEqual(status, 400)
        status, *_ = await s.connect(raw_head=f"GET /?token={TOKEN} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        self.assertEqual(status, 400)  # no upgrade
        status, *_ = await s.connect(query="other?token=" + TOKEN)
        self.assertEqual(status, 400)  # only "/"
    run(go())

  def test_an_oversized_or_slow_head_is_dropped(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        reader, writer = await asyncio.open_connection("127.0.0.1", s.port)
        writer.write(b"GET /?token=" + b"a" * (ws.MAX_HEAD * 2))
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")  # closed, nothing sent
    run(go())

  def test_too_many_clients_get_503(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN), max_clients=2) as s:
        open_ = [await s.connect() for _ in range(2)]
        status, *_ = await s.connect()
        self.assertEqual(status, 503)
        status, *_, discovery_writer = await s.connect("?hioniq_discovery=" + "a" * 64)
        self.assertEqual(status, 503)
        discovery_writer.close()
        for *_, w in open_:
          w.close()
    run(go())


  def test_two_phones_do_not_take_the_last_place_together(self):
    async def scenario():
      async def admit():
        await asyncio.sleep(0.1)
        return True
      async with Server(ws.Broadcaster(TOKEN), max_clients=1, admit=admit) as server:
        answers = await asyncio.gather(*(server.connect() for _ in range(2)))
        self.assertEqual(sorted(status for status, *_ in answers), [101, 503])
        for *_, writer in answers:
          writer.close()
    run(scenario())

  def test_silent_sockets_past_the_pending_cap_are_closed_unread(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN), max_clients=1, max_pending=2) as s:
        silent = [await asyncio.open_connection("127.0.0.1", s.port) for _ in range(3)]  # no head: still unauthenticated
        reader, writer = await asyncio.open_connection("127.0.0.1", s.port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")  # closed at once, nothing read or sent
        for _, w in (*silent, (reader, writer)):
          w.close()
        await asyncio.sleep(0.05)
        status, *_ = await s.connect()  # the slots come back
        self.assertEqual(status, 101)
    run(go())

  def test_silent_sockets_do_not_take_a_phones_place(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN), max_clients=2, max_pending=8) as s:
        silent = [await asyncio.open_connection("127.0.0.1", s.port) for _ in range(4)]  # more than max_clients, no head
        await asyncio.sleep(0.05)
        status, *_, w = await s.connect()
        self.assertEqual(status, 101)
        for _, sw in silent:
          sw.close()
        w.close()
    run(go())


class TestClientFrames(unittest.TestCase):
  def test_ping_is_answered_and_text_dropped(self):
    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        _, _, reader, writer = await s.connect()
        writer.write(client_frame(ws.OP_TEXT, b"anything at all") + client_frame(ws.OP_PING, b"p1"))
        await writer.drain()
        self.assertEqual(await read_server_frame(reader), (ws.OP_PONG, b"p1"))
        writer.write(client_frame(ws.OP_CLOSE, struct.pack("!H", 1000)))
        await writer.drain()
        self.assertEqual((await read_server_frame(reader))[0], ws.OP_CLOSE)
    run(go())

  def test_protocol_violations_close_the_connection(self):
    cases = {
      "unmasked": client_frame(ws.OP_TEXT, b"x", masked=False),
      "oversized": client_frame(ws.OP_BINARY, b"x" * (ws.MAX_FRAME + 1)),
      "fragmented ping": client_frame(ws.OP_PING, b"x", fin=False),
      "unknown opcode": client_frame(0x3, b""),
    }

    async def go():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        for name, data in cases.items():
          _, _, reader, writer = await s.connect()
          writer.write(data)
          await writer.drain()
          opcode, payload = await read_server_frame(reader)
          self.assertEqual((opcode, struct.unpack("!H", payload)[0]), (ws.OP_CLOSE, 1002), name)
          self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"", name)
    run(go())

  def test_a_silent_peer_misses_the_heartbeat(self):
    async def go():
      reader = asyncio.StreamReader()
      reader.feed_data(b"")

      class Writer:
        closed = False
        sent: list = []

        def write(self, data):
          self.sent.append(data)

        async def drain(self):
          pass

        def close(self):
          self.closed = True

        async def wait_closed(self):
          pass

      writer = Writer()
      writer.transport = SimpleNamespace(get_write_buffer_size=lambda: 0, abort=lambda: None)
      sock = ws.WebSocket(reader, writer, "peer", heartbeat_s=0.05)
      await asyncio.wait_for(sock._heartbeat(), 2)
      self.assertTrue(sock.closed and writer.closed)
      self.assertEqual(writer.sent[0][0] & 0x0F, ws.OP_PING)
    run(go())


@dataclass(frozen=True)
class BigFrame:
  carStateAgeMs: int | None = None
  stream: int = 0

  def to_json(self) -> str:
    return "x" * (256 << 10)


class TestSlowReader(unittest.TestCase):
  def test_a_phone_that_stops_reading_is_dropped_and_frees_its_slot(self):
    async def go():
      out = ws.Broadcaster(TOKEN)
      async with Server(out, max_clients=1) as s:
        status, _, _, writer = await s.connect()
        self.assertEqual(status, 101)
        writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        while s.server.clients or out.count:  # never read: the server's send buffer fills, then its drain stalls
          self.assertLess(loop.time() - t0, 5, "the stuck client was never dropped")
          out.offer(BigFrame(), loop.time())
          await asyncio.sleep(0.01)
        status, *_, w = await s.connect()  # its slot is free again (max_clients=1)
        self.assertEqual(status, 101)
        w.close()
        writer.close()
    with mock.patch.object(ws, "WRITE_TIMEOUT_S", 0.3):
      run(go())

  def test_a_close_waits_for_a_slow_peer_that_resumes_reading(self):
    """Kernel send buffer full and bytes still queued in the transport; the client sends close, then reads again: it
    gets every queued frame and then the close reply, not a reset."""
    async def go():
      out = ws.Broadcaster(TOKEN)
      async with Server(out) as s:
        status, _, reader, writer = await s.connect()
        self.assertEqual(status, 101)
        writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        for _ in range(100):  # the upgrade reply is out before serve_client registers the client
          if out.count:
            break
          await asyncio.sleep(0.01)
        transport = next(iter(out._slots)).writer.transport
        transport.set_write_buffer_limits(high=64 << 20)  # sends never wait: the bytes pile up in the transport
        loop = asyncio.get_running_loop()
        while transport.get_write_buffer_size() < (1 << 20):
          out.offer(BigFrame(), loop.time())
          await asyncio.sleep(0.005)
        writer.write(client_frame(ws.OP_CLOSE, struct.pack("!H", 1000)))
        await writer.drain()
        frames = 0
        while True:
          opcode, payload = await asyncio.wait_for(read_server_frame(reader), 3)
          if opcode == ws.OP_CLOSE:
            break
          frames += 1
        self.assertGreater(frames, 3)
        self.assertEqual(struct.unpack("!H", payload)[0], 1000)
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")  # then a clean end
        writer.close()
    run(go())

  def test_a_drained_close_whose_flush_stalls_is_aborted_at_the_deadline(self):
    async def go():
      aborted, closed = [], []

      class Writer:
        transport = SimpleNamespace(abort=lambda: aborted.append(True), get_write_buffer_size=lambda: 1)

        def write(self, data):
          pass

        async def drain(self):
          pass  # the close frame is queued at once

        def close(self):
          closed.append(True)

        async def wait_closed(self):
          await asyncio.sleep(3600)  # the transport never gets its buffer out

      sock = ws.WebSocket(asyncio.StreamReader(), Writer(), "peer")
      loop = asyncio.get_running_loop()
      t0 = loop.time()
      await asyncio.wait_for(sock.close(1001), 2)
      self.assertTrue(closed, "a clean close was tried first")
      self.assertTrue(aborted, "and the socket aborted at the deadline")
      self.assertAlmostEqual(loop.time() - t0, 0.2, delta=0.15)
    with mock.patch.object(ws, "CLOSE_S", 0.2):
      run(go())

  def test_a_half_close_during_a_heartbeat_close_still_ends_the_socket_by_the_deadline(self):
    """The heartbeat closes a peer that stopped reading: its close frame waits in drain() behind megabytes the peer will
    not take. The peer then half-closes its write side: run() sees EOF and cancels the heartbeat mid-close. The queued
    bytes must still be gone (flushed or aborted) by the close deadline, and the slot freed."""
    async def go():
      out = ws.Broadcaster(TOKEN)
      async with Server(out) as s:
        status, _, _, writer = await s.connect()
        self.assertEqual(status, 101)
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        for _ in range(100):
          if out.count:
            break
          await asyncio.sleep(0.01)
        server_ws = next(iter(out._slots))
        transport = server_ws.writer.transport
        server_ws.writer.write(ws.encode_frame(ws.OP_TEXT, b"x" * (4 << 20)))  # far over the high-water mark: drain waits
        server_ws._last_pong = 0.0  # the next heartbeat tick closes it
        loop = asyncio.get_running_loop()
        await asyncio.sleep(3 * ws.HEARTBEAT_S)  # the heartbeat is now in close(), its close frame stuck in drain()
        self.assertGreater(transport.get_write_buffer_size(), 0)
        self.assertFalse(transport.is_closing())
        sock.shutdown(socket.SHUT_WR)  # the half-close: EOF for run(), which cancels the heartbeat
        t0 = loop.time()
        while transport.get_write_buffer_size():  # the peer never reads again: only an abort empties this buffer
          self.assertLess(loop.time() - t0, ws.CLOSE_S + 0.3, "queued bytes outlived the close deadline")
          await asyncio.sleep(0.01)
        self.assertTrue(transport.is_closing())
        for _ in range(100):
          if not (out.count or s.server.clients):
            break
          await asyncio.sleep(0.01)
        self.assertEqual((out.count, s.server.clients), (0, 0))
        writer.close()
    with mock.patch.object(ws, "HEARTBEAT_S", 0.1), mock.patch.object(ws, "CLOSE_S", 1.0), \
         mock.patch.object(ws, "WRITE_TIMEOUT_S", 30.0):
      run(go())

  def test_a_stuck_send_does_not_hold_the_heartbeat(self):
    async def go():
      reader = asyncio.StreamReader()
      aborted = []

      class Writer:
        transport = SimpleNamespace(abort=lambda: aborted.append(True), get_write_buffer_size=lambda: 1)

        def write(self, data):
          pass

        async def drain(self):
          await asyncio.sleep(3600)  # the peer never reads

      sock = ws.WebSocket(reader, Writer(), "peer", heartbeat_s=0.05, write_timeout_s=0.1)
      with self.assertRaises(ConnectionResetError):
        await asyncio.wait_for(sock.send_str("frame"), 2)
      self.assertTrue(sock.closed and aborted)
      await asyncio.wait_for(sock._heartbeat(), 2)  # returns at once: the lock is free, the socket is closed
    run(go())


class TestProtocolNegotiation(unittest.TestCase):
  """DiagnosticBroadcaster.handle: the 12.16 Hioniq-Protocol headers, now on ws.py."""

  def setUp(self):
    self.enterContext(many_connections())

  def test_v2_v1_and_refusals(self):
    async def go():
      async with Server(DiagnosticBroadcaster(TOKEN)) as s:
        _, hdrs, _, w = await s.connect(headers=("Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 5"))
        self.assertEqual((hdrs["hioniq-protocol"], hdrs["hioniq-capabilities"]), ("2", PLAIN_CAPABILITIES))
        w.close()
      async with Server(DiagnosticBroadcaster(TOKEN), secure=True) as s:
        status, hdrs, _, w = await s.connect(headers=("Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 5"))
        self.assertEqual((status, hdrs["hioniq-protocol"], hdrs["hioniq-capabilities"]), (101, "2", CAPABILITIES))
        w.close()
        status, hdrs, _, w = await s.connect(headers=("Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 1"))
        self.assertEqual((status, hdrs["hioniq-protocol"]), (101, "1"))
        self.assertNotIn("hioniq-capabilities", hdrs)
        w.close()
        for headers, want in (((("Hioniq-Protocol-Min: 3", "Hioniq-Protocol-Max: 4")), 426),
                              ((("Hioniq-Protocol-Min: 2", "Hioniq-Protocol-Max: 1")), 400),
                              ((("Hioniq-Protocol-Min: x", "Hioniq-Protocol-Max: 2")), 400),
                              ((("Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2")), 400)):
          status, *_ = await s.connect(headers=headers)
          self.assertEqual(status, want, headers)
        status, *_ = await s.connect(query="?token=no", headers=("Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2"))
        self.assertEqual(status, 401)
    run(go())


class TestInterop(unittest.TestCase):
  def test_websocket_client_library(self):
    """stock's own websocket-client (pyproject) talks to it: a third-party client implementation, not ours."""
    import websocket
    started, done = threading.Event(), threading.Event()
    holder = {}

    async def serve():
      async with Server(ws.Broadcaster(TOKEN)) as s:
        holder["port"] = s.port
        started.set()
        while not done.is_set():
          if s.out.count:
            s.out.offer(Frame(7, carStateAgeMs=5), asyncio.get_running_loop().time())
          await asyncio.sleep(0.02)

    thread = threading.Thread(target=lambda: asyncio.run(serve()))
    thread.start()
    try:
      started.wait(5)
      conn = websocket.create_connection(f"ws://127.0.0.1:{holder['port']}/?token={TOKEN}", timeout=5)
      body = json.loads(conn.recv())
      self.assertEqual(body["n"], 7)
      self.assertGreaterEqual(body["carStateAgeMs"], 5)
      conn.ping(b"x")
      conn.close()
      with self.assertRaises(websocket.WebSocketBadStatusException):
        websocket.create_connection(f"ws://127.0.0.1:{holder['port']}/?token=bad", timeout=5)
    finally:
      done.set()
      thread.join(5)


if __name__ == "__main__":
  unittest.main()
