"""WebSocket server: plays a FrameSource in real time to every connected client, or a LiveSource as it reads the car.

Display-only. Inbound messages are read and dropped; nothing is ever sent towards the car. A live bridge serves only
clients that know its token.
"""
from __future__ import annotations

import asyncio
import hmac
import itertools
import logging
import math
import random
import time
from collections.abc import Callable, Iterator
from dataclasses import replace

from aiohttp import WSMsgType, web

from .frame import SceneFrame
from .live import LiveSource
from .sources import FrameSource

log = logging.getLogger("hioniq_bridge")

DRAIN_S = 1.0
STREAMS = 1 << 31  # the app reads the stream as a signed 32-bit int


class Broadcaster:
    """Each client gets its own sender task and a one-frame slot: a new frame replaces an unsent one, so a
    peer with a full write buffer only falls behind itself and never stalls the others or the replay clock."""

    def __init__(self, token: str | None = None) -> None:
        self.token = token
        self._slots: dict[object, asyncio.Queue[tuple[SceneFrame, float]]] = {}
        self._senders: dict[object, asyncio.Task[None]] = {}
        self.on_sent: Callable[[SceneFrame, str], None] | None = None  # sees each serialized payload just before it is sent (the frame log's tap)
        self.on_unsent: Callable[[SceneFrame, str], None] | None = None  # that payload's send failed: the tap takes it back

    @property
    def count(self) -> int:
        return len(self._slots)

    def add(self, ws) -> None:
        slot: asyncio.Queue[tuple[SceneFrame, float]] = asyncio.Queue(maxsize=1)
        self._slots[ws] = slot
        self._senders[ws] = asyncio.create_task(self._pump(ws, slot))

    def remove(self, ws) -> None:
        self._slots.pop(ws, None)
        task = self._senders.pop(ws, None)
        if task is not None:
            task.cancel()

    async def _pump(self, ws, slot: asyncio.Queue[tuple[SceneFrame, float]]) -> None:
        while True:
            frame, scheduled_at = await slot.get()
            try:
                if frame.carStateAgeMs is not None:
                    # Include producer/scheduler lag and this peer's queue wait, once. Only this field: the app
                    # compares it with its own clock, while laneLineAgeMs stays on the frame's t clock.
                    late_ms = math.ceil(max(0.0, time.monotonic() - scheduled_at) * 1000)
                    frame = replace(frame, carStateAgeMs=frame.carStateAgeMs + late_ms)
                text = frame.to_json()
                # The body is decided here, before send_str can suspend on a backpressured peer: the client may read the frame
                # while the drain is still pending, and the log must already hold what it read. A send that then fails is taken back.
                self._tap("on_sent", frame, text)
                try:
                    await ws.send_str(text)
                except BaseException:
                    self._tap("on_unsent", frame, text)
                    raise
            except (ConnectionResetError, RuntimeError):
                self._slots.pop(ws, None)
                self._senders.pop(ws, None)
                return
            finally:
                slot.task_done()

    def _tap(self, name: str, frame: SceneFrame, text: str) -> None:
        fn = getattr(self, name)
        if fn is not None:
            try:
                fn(frame, text)
            except Exception:
                setattr(self, name, None)  # a tap that fails never touches the client's stream

    async def send(self, frame: SceneFrame, scheduled_at: float) -> None:
        self.offer(frame, scheduled_at)

    def offer(self, frame: SceneFrame, scheduled_at: float) -> None:
        for slot in list(self._slots.values()):
            if slot.full():
                slot.get_nowait()
                slot.task_done()
            slot.put_nowait((frame, scheduled_at))

    async def close(self, drain_s: float = DRAIN_S) -> None:
        """Lets every peer finish what is queued (the last frame of a finite replay), for at most `drain_s`, then stops."""
        slots = list(self._slots.values())
        if slots:
            try:
                await asyncio.wait_for(asyncio.gather(*(slot.join() for slot in slots)), timeout=drain_s)
            except TimeoutError:
                log.info("closing with frames still queued for a slow client")
        tasks = list(self._senders.values())
        for ws in list(self._slots):
            self.remove(ws)
        await asyncio.gather(*tasks, return_exceptions=True)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and not token_ok(self.token, request.query.get("token")):
            log.warning("rejected client %s: %s token", request.remote, "wrong" if request.query.get("token") else "no")
            return web.Response(status=401, text="token required\n")
        ws = web.WebSocketResponse(heartbeat=10.0)
        await ws.prepare(request)
        self.add(ws)
        log.info("client connected %s (%d total)", request.remote, self.count)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.remove(ws)
            log.info("client left %s (%d total)", request.remote, self.count)
        return ws


def token_ok(expected: str, given: str | None) -> bool:
    return given is not None and hmac.compare_digest(expected.encode(), given.encode())


def looped(source: FrameSource, loop: bool, first_stream: int) -> Iterator[tuple[SceneFrame, float]]:
    """Each frame with when to send it, in seconds from the first. Every pass sends the source's own `t` and a stream of its
    own, from `first_stream` on, so the app starts each pass afresh even when dropped frames hide `t` going back; the send
    times carry straight on."""
    played = 0.0
    for n in itertools.count() if loop else range(1):
        stream = (first_stream + n) % STREAMS
        last = 0.0
        for frame in source.frames():
            last = frame.t
            yield replace(frame, stream=stream), played + frame.t
        played += last + 0.05


async def play_live(source: LiveSource, out: Broadcaster) -> None:
    """Sends each frame as the reader thread makes it: no pacing, no passes. Each run between stalls is a stream."""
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


async def play(source: FrameSource, out: Broadcaster, loop: bool) -> None:
    if isinstance(source, LiveSource):
        await play_live(source, out)
        return
    wall0 = time.monotonic()
    # A random first stream, so a restarted bridge (another route, or --hold at another moment) never repeats the stream
    # the app saw last.
    for frame, at in looped(source, loop, random.randrange(STREAMS)):
        scheduled_at = wall0 + at
        delay = scheduled_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        await out.send(frame, scheduled_at)


async def serve(source: FrameSource, host: str, port: int, loop: bool, token: str | None = None) -> None:
    """With a `token`, only clients that send it as `?token=` get frames; the others get 401."""
    out = Broadcaster(token)
    app = web.Application()
    app.router.add_get("/", out.handle)
    # The access log prints each request line, query and all, so it stays off while a token is in the query.
    runner = web.AppRunner(app, access_log=None) if token is not None else web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("serving ws://%s:%d/", host, port)
    try:
        await play(source, out, loop)
    finally:
        await out.close()
        await runner.cleanup()
