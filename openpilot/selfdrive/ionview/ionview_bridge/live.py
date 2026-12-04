"""Frames from the device's cereal bus, read-only: it subscribes and reads Params files, and never publishes or writes.

A reader thread ticks at 20 Hz on the device's monotonic clock. Each tick takes the latest message of every scene
service (conflated sockets), drains every `can` batch queued since the last tick (a conflated socket would drop all
but one of the five), feeds them to the same FrameClock replay uses, then reads the clock and builds the frame.

Against replay on the same messages, only the tick phase differs: `t` counts from the first tick that has carState
and modelV2 (replay: from the message that completed them), and the ages are measured at a tick that may fall up to
one period later than replay's. With ticks on replay's grid the frames are identical (tests/test_live.py).
"""
from __future__ import annotations

import dataclasses
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from .can import MAX_AGE_NS, fresh
from .frame import SERVICES, LatestMessages, SceneFrame
from .sources import FRAME_HZ, FrameClock

log = logging.getLogger("ionview_bridge")

PARAMS_DIR = Path(os.environ.get("IONVIEW_PARAMS_DIR", "/data/params/d"))
CAR_PARAMS_KEYS = ("CarParams", "CarParamsPersistent")
CLOCK_SKEW_NS = 100_000_000


def _cereal() -> tuple[Any, Any]:
    try:
        from openpilot.cereal import car, messaging  # noqa: PLC0415
    except ImportError:
        from cereal import car, messaging  # noqa: PLC0415  (openpilot trees with cereal at the top level)
    return car, messaging


def read_car_params(params_dir: Path = PARAMS_DIR) -> Any:
    """carParams from the Params files card writes, opened read-only. Params() itself would create its directory."""
    car, messaging = _cereal()
    for key in CAR_PARAMS_KEYS:
        try:
            data = (params_dir / key).read_bytes()
        except OSError:
            continue
        if data:
            try:
                return messaging.log_from_bytes(data, car.CarParams)
            except Exception:  # noqa: BLE001  a half-written or foreign value: try the next key
                log.warning("could not parse %s", params_dir / key)
    return None


class Bus(Protocol):
    def receive(self) -> list[Any]:
        """log.Events that arrived since the last call, without blocking."""
        ...


class CerealBus:
    """Sub sockets on the device's msgq: the scene services conflated to their latest message, `can` queued."""

    def __init__(self, addr: str = "127.0.0.1") -> None:
        _, messaging = _cereal()
        self._messaging = messaging
        self._latest = [messaging.sub_sock(s, addr=addr, conflate=True) for s in SERVICES]
        self._can = messaging.sub_sock("can", addr=addr)

    def receive(self) -> list[Any]:
        from_bytes = self._messaging.log_from_bytes
        events = [from_bytes(raw) for sock in self._latest if (raw := sock.receive(non_blocking=True)) is not None]
        events += [from_bytes(raw) for raw in self._messaging.drain_sock_raw(self._can)]
        return events


REQUIRED = ("carState", "modelV2")
# How old each service's newest message may be at a tick and still count (now - logMonoTime <= limit). Required ones
# gate the frame; a stale optional one is left out of that tick's frame. carParams never goes stale; `can` samples use
# can.MAX_AGE_NS (0.5 s), as replay does. selfdriveState's 1 s is FrameClock's engagement rule; the nav services get
# three publish periods (carrotNavi 2 Hz, navInstruction 1 Hz).
LIMITS_NS = {
    "carState": 1_000_000_000,
    "modelV2": 1_000_000_000,
    "radarState": MAX_AGE_NS,
    "liveTracks": MAX_AGE_NS,
    "selfdriveState": 1_000_000_000,
    "carrotNavi": 1_500_000_000,
    "navInstruction": 3_000_000_000,
}
STALL_NS = LIMITS_NS["carState"]


class LiveReader:
    """One tick at a time: receive, read the clock, feed, and build a frame from what is fresh at that tick.

    Freshness is per service and per tick: now - the newest message's logMonoTime against LIMITS_NS, whenever that
    message was drained. No frame unless carState and modelV2 are both fresh. A tick that makes a frame after one that
    made none (or the first) opens a new `stream` with `t` from 0. Nothing else is remembered between ticks: a stale
    optional service is simply absent from the frame, and comes back when a fresh message does. Each row below has a
    test named after it in tests/test_live.py.

    | row | case                             | previous tick         | this tick                                   | frame? | stream          | optional present?      |
    | R1  | first fresh tick                 | none / required stale | carState and modelV2 fresh                  | yes    | new (0), t 0    | the fresh ones         |
    | R2  | one required service goes stale  | frame                 | carState 1.05 s old                         | no     | logs "stalled"  | -                      |
    | R3  | one required stale, then both    | carState stale        | both fresh                                  | yes    | new, t 0        | -                      |
    | R4  | r3 review case                   | stale (1.55..1.95 s)  | at 2.00: both 2.00, radar 0.55 with a lead  | yes    | new, t 0        | no lead (radar 1.45 s) |
    | R5  | r2 review case                   | frame at 1.45 s       | at 1.50: carState 1.49, modelV2 1.50        | yes    | same, t 1.5     | -                      |
    | R6  | sub-1 s dip                      | frames                | last stamps 0.50, resume 1.40               | yes    | same throughout | -                      |
    | R7  | required at the limit            | frame                 | age exactly 1 s / 1 s + 1 ns                | yes/no | same / -        | -                      |
    | R8  | optional stale and back          | frames                | radar 0.5 s old / + 1 ns / new again        | yes    | same throughout | lead / none / lead     |
    | R9  | zones over 0.5 s                 | frames                | 0x162 0.5 s old / 0.6 s old                 | yes    | same            | zones / none           |
    | R10 | reader late, old samples queued  | frame at 0.50 s       | at 2.00: newest stamps 0.50                 | no     | -               | -                      |
    | R11 | reader late, fresh samples       | frame at 0.50 s       | at 2.00: newest stamps 2.00                 | yes    | same, t 2.0     | -                      |
    | R12 | engagement streak across a stall | engaged frames        | first frame of a new stream                 | yes    | new             | streak unknown (None)  |
    """

    def __init__(self, bus: Bus, clock: Callable[[], int] = time.monotonic_ns, params_dir: Path = PARAMS_DIR) -> None:
        self.bus = bus
        self.clock = clock
        self.params_dir = params_dir
        self.run = -1
        self.tick_ns = 0
        self._frames = FrameClock(read_car_params(params_dir))
        self._stamps: dict[str, int] = {}
        self._was_fresh = False
        self._skew_logged = False
        log.info("live: waiting for carState and modelV2")

    def tick(self) -> SceneFrame | None:
        events = self.bus.receive()
        # The clock is read after the drain, so every event is at or before the tick, as in replay.
        now = self.tick_ns = self.clock()
        events.sort(key=lambda e: e.logMonoTime)
        if events and events[-1].logMonoTime - now > CLOCK_SKEW_NS and not self._skew_logged:
            self._skew_logged = True
            log.warning("live: a %s message is stamped %d ms after the bridge clock", events[-1].which(), (events[-1].logMonoTime - now) // 1_000_000)
        for event in events:
            self._frames.feed(event)
            which = event.which()
            if which in LIMITS_NS:
                self._stamps[which] = event.logMonoTime

        if not all(self._fresh(which, now) for which in REQUIRED):
            if self._was_fresh:
                log.info("live: stalled (carState or modelV2 older than %.1f s)", LIMITS_NS["carState"] / 1e9)
            self._was_fresh = False
            return None
        if not self._was_fresh:
            self.run += 1
            car_params = read_car_params(self.params_dir)
            if car_params is not None:
                self._frames.latest.carParams = car_params
            self._frames.start(now)
            log.info("live: streaming (run %d)%s", self.run, "" if self._frames.latest.carParams is not None else ", no carParams yet")
        self._was_fresh = True
        return replace(self._frames.frame(now, self.view(now)), stream=self.run)

    def view(self, now: int) -> LatestMessages:
        """What was fed, without the optional services and `can` samples that are stale at `now`."""
        latest = self._frames.latest
        stale = {which: None for which in LIMITS_NS if which not in REQUIRED and not self._fresh(which, now)}
        can = {address: sample for address, sample in latest.can.items() if fresh(sample, now) is not None}
        return dataclasses.replace(latest, **stale, can=can)

    def _fresh(self, which: str, now: int) -> bool:
        stamp = self._stamps.get(which)
        return stamp is not None and now - stamp <= LIMITS_NS[which]


class LiveSource:
    """Frames from the device's cereal bus, made in a reader thread at FRAME_HZ. The thread owns the sockets."""

    live = True

    def __init__(
        self, addr: str = "127.0.0.1", params_dir: Path = PARAMS_DIR, hz: int = FRAME_HZ,
        bus: Callable[[str], Bus] = CerealBus, clock: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self.addr = addr
        self.params_dir = params_dir
        self.period_ns = 1_000_000_000 // hz
        self._bus = bus
        self._clock = clock
        self._stop = threading.Event()

    def ticks(self) -> Iterator[tuple[SceneFrame, int]]:
        """Each frame with its tick on the monotonic clock, ns. Blocks between ticks; ends after stop()."""
        reader = LiveReader(self._bus(self.addr), self._clock, self.params_dir)
        next_ns = self._clock()
        while not self._stop.is_set():
            delay_ns = next_ns - self._clock()
            if delay_ns > 0 and self._stop.wait(delay_ns / 1e9):
                break
            frame = reader.tick()
            next_ns += self.period_ns
            if next_ns <= reader.tick_ns:  # behind by a whole period: skip the missed ticks instead of bursting
                next_ns = reader.tick_ns + self.period_ns
            if frame is not None:
                yield frame, reader.tick_ns

    def frames(self) -> Iterator[SceneFrame]:
        return (frame for frame, _ in self.ticks())

    def stop(self) -> None:
        self._stop.set()
