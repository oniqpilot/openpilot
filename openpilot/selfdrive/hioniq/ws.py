"""The bridge's WebSocket transport on the standard library: stock v1.0's Python has no aiohttp (kcomma4, AGNOS 20.8,
probed 2026-12-18: aiohttp, websockets and tornado all missing), so the hash-pinned hioniq_bridge/server.py cannot be
imported on the car. This module carries the parts of it the bridge used, with the same wire:

  GET / with `Authorization: Bearer <secret>`, inside TLS 1.3 (link_identity.py), then an RFC 6455 upgrade; frames go out
  as text, one JSON frame each.

The plain link of 1.0.25 (GET /?token=<token>, no TLS) stays for phones paired before, until the first one is paired anew
(bridged.Session). It shows the scene and nothing else: whatever such a client sends is dropped.

What a client of the encrypted link may do, and nothing more:
  - connect with the right secret (constant-time compare). A wrong or missing one gets 401 before any upgrade; neither the
    secret nor the token is ever logged (no access log, no request line, no header);
  - answer pings and send pings (both are answered or dropped), close;
  - send one unfragmented text frame to the broadcaster's `on_message` (the bridge passes the bookmark request on, and
    only exactly its text: bookmark.py), which may answer that client with one text frame (the bookmark ack);
    anything else, fragmented text and binary included, is read and dropped unparsed. Nothing else a client sends
    reaches openpilot.
Limits a LAN peer cannot push past: the request head is at most MAX_HEAD bytes and must arrive within HEAD_TIMEOUT_S;
a client frame larger than MAX_FRAME closes the connection; unmasked client frames close it (RFC 6455 5.1); at most
MAX_CLIENTS connections are served at once, the rest get 503; past MAX_CLIENTS + MAX_PENDING open sockets (served or
still sending their head, so before any token check) a new one is closed unread. A peer that does not answer the heartbeat ping within
HEARTBEAT_S is closed, as aiohttp's heartbeat=10 did; one whose socket takes no write for WRITE_TIMEOUT_S (it stopped
reading) is dropped at once, so a stuck send never holds the write lock, the heartbeat or a client slot.

Broadcaster, token_ok and play_live are server.py's (hioniq 08b0e7e2), unchanged in behaviour: each client has a
one-frame slot that a newer frame replaces, a slow client only falls behind itself.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import math
import random
import re
import secrets
import socket
import ssl
import struct
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("hioniq_bridge")

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HEAD = 8192
HEAD_TIMEOUT_S = 5.0
HANDSHAKE_TIMEOUT_S = 5.0
SEND_BUFFER = 64 * 1024  # as a plain asyncio transport; TLS's own 512 KiB would let a slow phone fall seconds behind
MAX_FRAME = 4096  # the one text a client may send (a bookmark request), pings and close frames are tiny
MAX_CLIENTS = 8
MAX_PENDING = 8  # sockets past the served ones that may sit in their HEAD_TIMEOUT_S, unauthenticated
MAX_PENDING_ONE = 4  # TLS: of these, from one address; a phone opens at most three at once
REFUSED_PAUSE_S = 0.1  # TLS: accepting rests this long after a refused connection, so a flood gets 10 a second and no more
HEARTBEAT_S = 10.0
WRITE_TIMEOUT_S = 5.0  # a peer that stops reading: its send gives up and the client is dropped (below 2 * HEARTBEAT_S)
DRAIN_S = 1.0
CLOSE_S = 1.0  # a close frame and the bytes before it get this long to reach the peer, then the socket is aborted
STREAMS = 1 << 31  # the app reads the stream as a signed 32-bit int

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def token_ok(expected: str, given: str | None) -> bool:
  return given is not None and hmac.compare_digest(expected.encode(), given.encode())


def accept_key(key: str) -> str:
  return base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode()  # RFC 6455 handshake


def encode_frame(opcode: int, payload: bytes = b"") -> bytes:
  """One unmasked, unfragmented server frame."""
  n = len(payload)
  head = bytes([0x80 | opcode])
  if n < 126:
    head += bytes([n])
  elif n < 1 << 16:
    head += bytes([126]) + struct.pack("!H", n)
  else:
    head += bytes([127]) + struct.pack("!Q", n)
  return head + payload


class ProtocolError(Exception):
  pass


async def read_frame(reader: asyncio.StreamReader, max_frame: int = MAX_FRAME) -> tuple[bool, int, bytes]:
  """(fin, opcode, unmasked payload) of one client frame. Raises ProtocolError on an unmasked or oversized frame,
  asyncio.IncompleteReadError when the peer goes away."""
  b0, b1 = await reader.readexactly(2)
  fin, opcode, masked, n = bool(b0 & 0x80), b0 & 0x0F, bool(b1 & 0x80), b1 & 0x7F
  if b0 & 0x70:
    raise ProtocolError("reserved bits set")
  if not masked:
    raise ProtocolError("unmasked client frame")
  if n == 126:
    n = struct.unpack("!H", await reader.readexactly(2))[0]
  elif n == 127:
    n = struct.unpack("!Q", await reader.readexactly(8))[0]
  if opcode >= 0x8 and (n > 125 or not fin):
    raise ProtocolError("bad control frame")
  if n > max_frame:
    raise ProtocolError("frame too large")
  mask = await reader.readexactly(4)
  data = await reader.readexactly(n)
  return fin, opcode, bytes(b ^ mask[i % 4] for i, b in enumerate(data))


@dataclass
class Request:
  path: str
  query: dict[str, str]
  headers: dict[str, list[str]]  # lower-case name -> every value
  remote: str
  local: str = ""
  secure: bool = False  # it came over TLS

  def header(self, name: str) -> str | None:
    values = self.headers.get(name.lower(), [])
    return values[0] if len(values) == 1 else None


def parse_head(head: bytes, remote: str) -> Request | None:
  """The request line and headers, or None when they are not a GET we can read."""
  try:
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ")
  except ValueError:
    return None
  if method != "GET" or not version.startswith("HTTP/1."):
    return None
  headers: dict[str, list[str]] = {}
  for line in lines[1:]:
    if not line:
      continue
    name, sep, value = line.partition(":")
    if not sep:
      return None
    headers.setdefault(name.strip().lower(), []).append(value.strip())
  url = urlsplit(target)
  query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items() if len(v) == 1}
  return Request(url.path, query, headers, remote)


def http_response(status: int, reason: str, text: str = "", headers: dict[str, str] | None = None) -> bytes:
  body = text.encode()
  lines = [f"HTTP/1.1 {status} {reason}", "Content-Type: text/plain; charset=utf-8", f"Content-Length: {len(body)}",
           "Connection: close", *(f"{k}: {v}" for k, v in (headers or {}).items())]
  return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


class WebSocket:
  """One upgraded client. send_str is the only way out; run() reads what the client sends, passes single text frames to
  its `on_text` and drops the rest."""

  def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, remote: str,
               heartbeat_s: float | None = None, write_timeout_s: float | None = None, secure: bool = False) -> None:
    self.reader, self.writer, self.remote, self.secure = reader, writer, remote, secure
    self.heartbeat_s = HEARTBEAT_S if heartbeat_s is None else heartbeat_s
    self.write_timeout_s = WRITE_TIMEOUT_S if write_timeout_s is None else write_timeout_s
    self.closed = False
    self._last_pong = time.monotonic()
    self._write_lock = asyncio.Lock()
    self._close_deadline: float | None = None  # loop time by which the socket is gone, flushed or aborted

  async def _write(self, data: bytes, *, still_valid: Callable[[], bool] | None = None) -> None:
    if self.closed:
      raise ConnectionResetError("closed")
    async with self._write_lock:
      if self.closed:
        raise ConnectionResetError("closed")
      # A road packet can expire or be invalidated while a scene write holds the lock.
      if still_valid is not None and not still_valid():
        return
      self.writer.write(data)
      try:
        await asyncio.wait_for(self.writer.drain(), self.write_timeout_s)
      except TimeoutError:
        log.info("client %s stopped reading; dropped", self.remote)
        self._abort()
        raise ConnectionResetError("write timed out") from None

  def _abort(self) -> None:
    """Drop the connection without flushing: the reader in run() sees it end, which frees the client slot."""
    self.closed = True
    self.writer.transport.abort()

  async def send_str(self, text: str) -> None:
    await self._write(encode_frame(OP_TEXT, text.encode()))

  def _deadline(self) -> float:
    """The close deadline, set once by whichever path starts closing first; later paths keep it."""
    if self._close_deadline is None:
      self._close_deadline = asyncio.get_running_loop().time() + CLOSE_S
    return self._close_deadline

  async def close(self, code: int = 1000) -> None:
    """Send the close frame and let the socket flush it (and what was queued before it) by the close deadline (CLOSE_S
    after closing began); abort when that does not happen, so a slow but reading peer still gets a clean close. If this
    wait is cancelled (run() ended on EOF), the deadline stays in force: run()'s cleanup finishes the socket by it."""
    deadline = self._deadline()
    sent = False
    if not self.closed:
      try:
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        await asyncio.wait_for(self._write(encode_frame(OP_CLOSE, struct.pack("!H", code))), remaining)
        sent = True
      except (OSError, ConnectionError, TimeoutError, RuntimeError):
        pass
    if not sent:
      self._abort()
      return
    await self._finish()

  async def _finish(self) -> None:
    """Close the socket once its buffer is written out, by the close deadline; abort it at the deadline."""
    deadline = self._deadline()
    self.closed = True
    self.writer.close()
    try:
      await asyncio.wait_for(self.writer.wait_closed(), max(0.0, deadline - asyncio.get_running_loop().time()))
    except (OSError, ConnectionError, TimeoutError):
      self.writer.transport.abort()  # a peer that stopped reading: do not wait for it

  async def _deliver(self, on_text: Callable[[str], Any], payload: bytes) -> str | None:
    try:
      text = payload.decode("utf-8")
    except UnicodeDecodeError:
      return None
    try:
      reply = on_text(text)
      if isinstance(reply, Awaitable):
        reply = await reply
    except Exception:
      log.exception("client %s: message handler failed", self.remote)
      return None
    return reply if isinstance(reply, str) else None

  async def _heartbeat(self) -> None:
    while not self.closed:
      await asyncio.sleep(self.heartbeat_s)
      if time.monotonic() - self._last_pong > 2 * self.heartbeat_s:
        log.info("client %s missed the heartbeat", self.remote)
        await self.close(1001)
        return
      try:
        await self._write(encode_frame(OP_PING, b"hb"))
      except (OSError, ConnectionError, RuntimeError):
        await self.close(1001)
        return

  async def run(self, on_text: Callable[[str], Any] | None = None) -> None:
    """Until the client closes, errs or misses the heartbeat. A text frame that is whole (fin, not a continuation) and
    valid UTF-8 goes to `on_text`, which must not block; a str it returns or resolves to is sent back to this client.
    Its errors never end the connection. The rest is dropped."""
    heartbeat = asyncio.create_task(self._heartbeat())
    ended = False  # the client ended (close, EOF, error): finish the socket by the close deadline
    try:
      try:
        while not self.closed:
          fin, opcode, payload = await read_frame(self.reader)
          if opcode == OP_TEXT and fin and on_text is not None:
            reply = await self._deliver(on_text, payload)
            if reply is not None:
              await self._write(encode_frame(OP_TEXT, reply.encode()))
          elif opcode == OP_PING:
            await self._write(encode_frame(OP_PONG, payload))
          elif opcode == OP_PONG:
            self._last_pong = time.monotonic()
          elif opcode == OP_CLOSE:
            await self.close()
          elif opcode not in (OP_CONT, OP_TEXT, OP_BINARY):
            raise ProtocolError("unknown opcode")
      except ProtocolError as e:
        log.info("client %s: %s", self.remote, e)
        await self.close(1002)
      except (asyncio.IncompleteReadError, OSError, ConnectionError, RuntimeError):
        pass  # EOF (a half-close included) or a dead socket: bytes may still be queued, _finish bounds them
      ended = True
    finally:
      heartbeat.cancel()
      if not ended:
        self._abort()  # cancelled (the server is stopping) or an unexpected error: nothing waits for the peer
    try:
      await asyncio.gather(heartbeat, return_exceptions=True)  # a close it was in keeps its deadline (_deadline)
      await self._finish()
    except asyncio.CancelledError:
      self._abort()
      raise

@dataclass
class Upgrade:
  """A handler's answer: upgrade with these extra response headers, then `on_open(ws)` runs for the connection."""
  on_open: Callable[[WebSocket], Awaitable[None]]
  headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Reject:
  status: int
  reason: str
  text: str
  headers: dict[str, str] = field(default_factory=dict)


Handler = Callable[[Request], "Upgrade | Reject"]


class Bucket:
  def __init__(self, burst: float, per_s: float) -> None:
    self.burst, self.per_s = burst, per_s
    self.left, self.at = burst, 0.0

  def level(self, now: float) -> float:
    return min(self.burst, self.left + (now - self.at) * self.per_s)

  def take(self, now: float) -> None:
    self.left, self.at = self.level(now) - 1, now


class HandshakeLimit:
  """How many TLS handshakes may start. Each costs a signature before the peer has proved anything, and a bridge over its
  CPU limit stops for the drive (bridged.CpuGuard). One address cannot use up everybody's share; a phone has at most
  three connections (driving view, Android Auto, Reality View)."""
  TOTAL = (16, 4.0)  # burst, per second
  ONE = (8, 2.0)
  MAX_ADDRESSES = 256

  def __init__(self) -> None:
    self.total = Bucket(*self.TOTAL)
    self.each: dict[str, Bucket] = {}

  def allow(self, address: str, now: float) -> bool:
    if len(self.each) >= self.MAX_ADDRESSES:
      self.each = {a: b for a, b in self.each.items() if b.level(now) < b.burst}
    one = self.each.get(address) or Bucket(*self.ONE)
    if one.level(now) < 1 or self.total.level(now) < 1:
      return False
    self.each[address] = one
    one.take(now)
    self.total.take(now)
    return True


class WsServer:
  """One listening address; every connection goes through `handler` before any upgrade. With a TLS context it accepts by
  itself: asyncio.start_server(ssl=...) reports a connection only after the handshake, so nothing could be limited before.
  `admit` has the last word before the 101, for what must be stored before the client may rely on it."""

  def __init__(self, handler: Handler, max_clients: int = MAX_CLIENTS, max_pending: int = MAX_PENDING,
               tls: ssl.SSLContext | None = None, admit: Callable[[], Awaitable[bool]] | None = None) -> None:
    self.tls = tls
    self.admit = admit
    self.handshakes = HandshakeLimit()
    self._socket: socket.socket | None = None
    self.handler = handler
    self.max_clients = max_clients
    self.max_pending = max_pending
    self.connections = 0  # every open socket, served or still sending its head
    self.clients = 0  # upgraded ones: the 503 cap, so silent unauthenticated sockets cannot take a phone's place
    self.waiting: Counter[str] = Counter()  # TLS: sockets by address that have not been upgraded, until they are closed
    self._server: asyncio.Server | None = None
    self._accepting: asyncio.Task | None = None
    self._tasks: set[asyncio.Task] = set()

  @property
  def port(self) -> int:
    listening = self._socket or (self._server.sockets[0] if self._server is not None else None)
    return listening.getsockname()[1] if listening is not None else 0

  async def start(self, host: str, port: int) -> None:
    if self.tls is not None:
      self._socket = socket.create_server((host, port), backlog=self.max_clients + self.max_pending)
      self._socket.setblocking(False)
      self._accepting = asyncio.create_task(self._accept_tls(self._socket, self.tls))
      return
    self._server = await asyncio.start_server(self._accept, host, port, limit=MAX_HEAD, reuse_address=True)

  async def stop_listening(self) -> None:
    """Nobody new gets in; the clients stay."""
    if self._server is not None:
      self._server.close()
    if self._accepting is not None:
      self._accepting.cancel()
      await asyncio.gather(self._accepting, return_exceptions=True)
      self._accepting = None
    if self._socket is not None:
      self._socket.close()

  async def cleanup(self) -> None:
    await self.stop_listening()
    for task in list(self._tasks):
      task.cancel()
    await asyncio.gather(*self._tasks, return_exceptions=True)
    if self._server is not None:
      try:
        await asyncio.wait_for(self._server.wait_closed(), 1.0)
      except TimeoutError:
        pass

  def _may_start(self, address: str) -> bool:
    return (self.waiting.total() < self.max_pending and self.waiting[address] < MAX_PENDING_ONE
            and self.handshakes.allow(address, time.monotonic()))

  async def _accept_tls(self, listening: socket.socket, tls: ssl.SSLContext) -> None:
    loop = asyncio.get_running_loop()
    while True:
      try:
        sock, peer = await loop.sock_accept(listening)
      except OSError:  # out of descriptors, or the peer is gone already
        await asyncio.sleep(0.1)
        continue
      if not self._may_start(peer[0]):
        sock.close()
        await asyncio.sleep(REFUSED_PAUSE_S)
        continue
      self.connections += 1
      self.waiting[peer[0]] += 1
      task = asyncio.create_task(self._secure(sock, peer[0], tls))
      self._tasks.add(task)
      task.add_done_callback(self._tasks.discard)
      await asyncio.sleep(0)  # sock_accept does not yield while more are queued

  async def _secure(self, sock: socket.socket, address: str, tls: ssl.SSLContext) -> None:
    writer = None
    waiting = True

    def upgraded() -> None:
      nonlocal waiting
      if waiting:
        waiting = False
        self.waiting[address] -= 1
        self.waiting += Counter()  # forgets the addresses at zero

    try:
      loop = asyncio.get_running_loop()
      reader = asyncio.StreamReader(limit=MAX_HEAD)
      protocol = asyncio.StreamReaderProtocol(reader)
      transport, _ = await loop.connect_accepted_socket(lambda: protocol, sock, ssl=tls, ssl_handshake_timeout=HANDSHAKE_TIMEOUT_S,
                                                        ssl_shutdown_timeout=CLOSE_S)
      transport.set_write_buffer_limits(high=SEND_BUFFER)
      writer = asyncio.StreamWriter(transport, protocol, reader, loop)
      await self._serve(reader, writer, secure=True, upgraded=upgraded)
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
      pass  # ssl.SSLError is an OSError
    except asyncio.CancelledError:  # the server is stopping: nothing waits for the peer
      if writer is not None:
        writer.transport.abort()
      raise
    finally:
      try:
        if writer is None:
          sock.close()
        else:
          await self._closed(writer)
      finally:  # a socket still shutting down keeps its place
        upgraded()
        self.connections -= 1

  @staticmethod
  async def _closed(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
      await asyncio.wait_for(writer.wait_closed(), CLOSE_S)
    except (OSError, TimeoutError):
      pass
    finally:
      writer.transport.abort()

  async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    task = asyncio.current_task()
    if task is not None:
      self._tasks.add(task)
    self.connections += 1
    try:
      if self.connections <= self.max_clients + self.max_pending:
        await self._serve(reader, writer)
    except (OSError, ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
      pass
    finally:
      self.connections -= 1
      writer.close()
      if task is not None:
        self._tasks.discard(task)

  async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secure: bool = False,
                   upgraded: Callable[[], None] = lambda: None) -> None:
    peer = writer.get_extra_info("peername")
    remote = str(peer[0]) if isinstance(peer, tuple) and peer else "?"
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT_S)
    request = parse_head(head[:-4], remote)
    if request is None:
      writer.write(http_response(400, "Bad Request", "bad request\n"))
      return
    if self.clients >= self.max_clients:
      writer.write(http_response(503, "Service Unavailable", "too many clients\n"))
      return
    local = writer.get_extra_info("sockname")
    request.local = str(local[0]) if isinstance(local, tuple) and local else ""
    request.secure = secure
    answer = self.handler(request)
    if isinstance(answer, Reject):
      writer.write(http_response(answer.status, answer.reason, answer.text, answer.headers))
      await writer.drain()
      return
    key = request.header("sec-websocket-key")
    upgrade = (request.header("upgrade") or "").lower()
    if request.path != "/" or key is None or upgrade != "websocket" or request.header("sec-websocket-version") != "13":
      writer.write(http_response(400, "Bad Request", "websocket upgrade required\n"))
      return
    self.clients += 1  # before anything is awaited: two phones must not take the last place
    upgraded()
    try:
      await self._upgrade(reader, writer, remote, secure, answer, key)
    finally:
      self.clients -= 1

  async def _upgrade(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, remote: str, secure: bool, answer: Upgrade, key: str) -> None:
    if self.admit is not None and not await self.admit():
      writer.write(http_response(503, "Service Unavailable", "try again\n"))
      return
    lines = ["HTTP/1.1 101 Switching Protocols", "Upgrade: websocket", "Connection: Upgrade",
             f"Sec-WebSocket-Accept: {accept_key(key)}", *(f"{k}: {v}" for k, v in answer.headers.items())]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
    await writer.drain()
    await answer.on_open(WebSocket(reader, writer, remote, secure=secure))


class Broadcaster:
  """server.py's Broadcaster: each client gets its own sender task and a one-frame slot, so a new frame replaces an
  unsent one and a peer with a full write buffer only falls behind itself."""

  def __init__(self, token: str | None = None, secret: str | None = None) -> None:
    self.secret = secret  # the encrypted link's; `token` is the plain link's
    self.token = token
    self._challenges: dict[tuple[str, str, str], float] = {}
    self._slots: dict[object, asyncio.Queue] = {}
    self._senders: dict[object, asyncio.Task[None]] = {}
    self.on_sent: Callable[[Any, str], None] | None = None  # sees each payload after its send completed (frame log tap)
    self.on_message: Callable[[str], Any] | None = None  # a client's text frames (bookmark.BookmarkRequests): a str it returns
    # goes back to that client; None drops them
    self.settings: Any = None  # settings_hub.SettingsHub, for the clients that may use it
    self.closing = False  # nobody is added any more
    self.plain_ended = False  # nobody without encryption is

  @property
  def count(self) -> int:
    return len(self._slots)

  def add(self, ws) -> None:
    slot: asyncio.Queue = asyncio.Queue(maxsize=1)
    self._slots[ws] = slot
    self._senders[ws] = asyncio.create_task(self._pump(ws, slot))

  def remove(self, ws) -> None:
    self._slots.pop(ws, None)
    task = self._senders.pop(ws, None)
    if task is not None:
      task.cancel()

  async def _pump(self, ws, slot: asyncio.Queue) -> None:
    while True:
      frame, scheduled_at = await slot.get()
      try:
        if frame.carStateAgeMs is not None:
          # producer/scheduler lag and this peer's queue wait, once; only this field (server.py)
          late_ms = math.ceil(max(0.0, time.monotonic() - scheduled_at) * 1000)
          frame = replace(frame, carStateAgeMs=frame.carStateAgeMs + late_ms)
        if not getattr(ws, "secure", True) and getattr(frame, "voice_relay", ""):
          frame = replace(frame, voice_relay="", voice_relay_pulse=False)
        text = frame.to_json()
        await ws.send_str(text)
        self._tap(frame, text)
      except (ConnectionResetError, RuntimeError, OSError):
        self._slots.pop(ws, None)
        self._senders.pop(ws, None)
        return
      finally:
        slot.task_done()

  def _tap(self, frame: Any, text: str) -> None:
    if self.on_sent is not None:
      try:
        self.on_sent(frame, text)
      except Exception:
        self.on_sent = None  # a tap that fails never touches the client's stream

  def offer(self, frame: Any, scheduled_at: float) -> None:
    for slot in list(self._slots.values()):
      if slot.full():
        slot.get_nowait()
        slot.task_done()
      slot.put_nowait((frame, scheduled_at))

  def refuse(self) -> None:
    """Nobody is added any more, not even who is between a good secret and its 101."""
    self.closing = True

  async def close(self, drain_s: float = DRAIN_S) -> None:
    self.refuse()
    slots = list(self._slots.values())
    if slots:
      try:
        await asyncio.wait_for(asyncio.gather(*(slot.join() for slot in slots)), timeout=drain_s)
      except TimeoutError:
        log.info("closing with frames still queued for a slow client")
    tasks = list(self._senders.values())
    clients = list(self._slots)
    for ws in clients:
      self.remove(ws)
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.gather(*(ws.close(1001) for ws in clients if isinstance(ws, WebSocket)))

  async def serve_client(self, ws: WebSocket) -> None:
    if self.closing or (self.plain_ended and not ws.secure):  # ended between its 101 and here
      await ws.close(1001)
      return
    self.add(ws)
    log.info("client connected %s (%d total)%s", ws.remote, self.count, "" if ws.secure else ", not encrypted")
    try:
      if not ws.secure:
        await ws.run()  # display only
        return
      await ws.run(self.on_message if self.settings is None else self.settings.messages(ws, self.on_message))
    finally:
      if self.settings is not None:
        self.settings.leave(ws)
      self.remove(ws)
      log.info("client left %s (%d total)", ws.remote, self.count)

  def end_plain(self) -> list[WebSocket]:
    """From this moment nothing more is sent to a client without encryption, and none is added; the caller closes these."""
    self.plain_ended = True
    ended = [ws for ws in self._slots if isinstance(ws, WebSocket) and not ws.secure]
    for ws in ended:
      self.remove(ws)
    return ended

  def authorized(self, request: Request) -> bool:
    if request.secure:
      scheme, _, given = (request.header("Authorization") or "").partition(" ")
      return bool(self.secret) and scheme == "Bearer" and token_ok(self.secret or "", given)
    if self.token is None or token_ok(self.token, request.query.get("token")):
      return True
    authorization = request.header("Hioniq-Discovery-Authorization") or ""
    nonce, _, proof = authorization.partition(":")
    if not re.fullmatch(r"[0-9a-f]{64}", nonce) or not re.fullmatch(r"[0-9a-f]{64}", proof):
      return False
    expires = self._challenges.pop((request.remote, request.local, nonce), 0.0)
    if expires <= time.monotonic():
      return False
    expected = hmac.new(self.token.encode("utf-8"), ("hioniq-connect-v1:" + nonce + ":" + request.local).encode("ascii"),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, proof)

  def handle(self, request: Request) -> Upgrade | Reject:
    """server.py's Broadcaster.handle: a token, then the upgrade."""
    if "hioniq_discovery" in request.query and not request.secure:
      nonce = request.query["hioniq_discovery"]
      if request.path != "/" or not re.fullmatch(r"[0-9a-f]{64}", nonce) or not self.token or not request.local:
        return Reject(400, "Bad Request", "invalid discovery request\n")
      now = time.monotonic()
      self._challenges = {key: expiry for key, expiry in self._challenges.items() if expiry > now}
      if len(self._challenges) >= 128:
        return Reject(503, "Service Unavailable", "discovery busy\n")
      challenge = secrets.token_hex(32)
      proof = hmac.new(self.token.encode("utf-8"),
                       ("hioniq-discovery-v1:" + nonce + ":" + request.local + ":" + challenge).encode("ascii"),
                       hashlib.sha256).hexdigest()
      self._challenges[(request.remote, request.local, challenge)] = now + 5.0
      return Reject(200, "OK", proof, {"Hioniq-Discovery-Challenge": challenge})
    if not self.authorized(request):
      log.warning("rejected client %s", request.remote)
      return Reject(401, "Unauthorized", "token required\n")
    return Upgrade(self.serve_client)


async def play_live(source, out: Broadcaster) -> None:
  """server.py's play_live: sends each frame as the reader thread makes it. Each run between stalls is a stream."""
  first_stream = random.randrange(STREAMS)
  aloop = asyncio.get_running_loop()

  def read() -> None:
    for frame, tick_ns in source.ticks():
      frame = replace(frame, stream=(first_stream + frame.stream) % STREAMS)
      try:
        aloop.call_soon_threadsafe(out.offer, frame, tick_ns / 1e9)
      except RuntimeError:  # the loop closed under us
        return

  try:
    await asyncio.to_thread(read)
  finally:
    source.stop()
