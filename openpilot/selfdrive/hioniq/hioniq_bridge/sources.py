"""Where scene frames come from: a replayed route here, the device's cereal bus in live.py.

Both drive the same FrameClock, so they yield the same SceneFrame stream.
"""
from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Any, Protocol

from .frame import LatestMessages, SceneFrame, build_frame

FRAME_HZ = 20
DEMO_ROUTE = "5beb9b58bd12b691/0000010a--a51155e496"


class FrameSource(Protocol):
    def frames(self) -> Iterator[SceneFrame]:
        """Frames in time order, `t` in seconds, spaced 1 / FRAME_HZ apart."""
        ...


class EngagementDistance:
    """Integrate only a continuous engagement whose start is known in this stream."""

    def __init__(self) -> None:
        self._previous: tuple[int, float, bool] | None = None
        self._distance: float | None = None

    def update(self, tick_ns: int, speed: float, engaged: bool, fresh: bool) -> int | None:
        if not fresh:
            self._previous = None
            self._distance = None
            return None
        speed = max(0.0, speed)
        previous = self._previous
        self._previous = (tick_ns, speed, engaged)
        if not engaged:
            self._distance = None
        elif previous is not None and not previous[2]:
            self._distance = 0.0
        elif previous is not None and self._distance is not None:
            dt = (tick_ns - previous[0]) / 1e9
            self._distance = self._distance + (speed + previous[1]) * dt / 2 if 0 < dt <= 1.0 else None
        return round(self._distance) if self._distance is not None else None


class FrameClock:
    """The frame state both sources drive: feed it log events in time order, read a frame at each tick.

    `t` counts from start(), the first tick that has carState and modelV2. A frame at tick T carries the latest message
    of each service fed before it. carStateAgeMs measures the age of the last valid vehicle sample, including ticks that
    only update other services.
    """

    def __init__(self, car_params: Any = None) -> None:
        self.latest = LatestMessages(carParams=car_params)
        self.start_ns: int | None = None
        self._car_state_ns: int | None = None
        self._selfdrive_ns: int | None = None
        self._streak = EngagementDistance()

    def feed(self, event: Any) -> bool:
        """True when the event updates a scene service."""
        which = event.which()
        mono = event.logMonoTime
        if which == "can":
            self.latest.update_can(event.can, mono)
        if which == "liveTracks":
            self.latest.liveTracks_ns = mono
        if which == "carState":
            self._car_state_ns = mono if bool(event.valid) and math.isfinite(float(event.carState.vEgo)) else None
        if which == "selfdriveState":
            self._selfdrive_ns = mono if bool(event.valid) else None
        return self.latest.update(which, getattr(event, which))

    def start(self, tick_ns: int) -> None:
        """`t` counts from here; an engagement that began before it is not this stream's to measure."""
        self.start_ns = tick_ns
        self._streak = EngagementDistance()

    def frame(self, tick_ns: int, latest: LatestMessages | None = None) -> SceneFrame:
        """The frame at `tick_ns` from `latest`, a filtered view of what was fed (live), or everything fed (replay)."""
        car_state_ns, selfdrive_ns = self._car_state_ns, self._selfdrive_ns
        age_ms = None if car_state_ns is None else (tick_ns - car_state_ns) // 1_000_000
        scene = build_frame(
            (tick_ns - self.start_ns) / 1e9, self.latest if latest is None else latest, car_state_age_ms=age_ms,
            now_ns=None if car_state_ns is None else tick_ns, tick_ns=tick_ns, car_state_valid=car_state_ns is not None,
        )
        pilot = scene.openpilot
        fresh = age_ms is not None and age_ms <= 1000 and selfdrive_ns is not None and tick_ns - selfdrive_ns <= 1e9
        distance = self._streak.update(tick_ns, scene.vEgo, pilot is not None and pilot.state in ("enabled", "softDisabling"), fresh)
        if pilot is not None and distance is not None:
            return replace(scene, openpilot=replace(pilot, streakDistanceM=distance))
        return scene


def sample_frames(events: Iterable[Any], hz: int = FRAME_HZ, car_params: Any = None) -> Iterator[SceneFrame]:
    """Turn log events (sorted by logMonoTime) into frames at a fixed log-time rate.

    The first tick is the event that brings carState and modelV2 together; a tick at T takes every event at or before T.
    carParams is static per drive but logged once at an arbitrary time, so callers pass it in up front.
    """
    period_ns = 1_000_000_000 // hz
    clock = FrameClock(car_params)
    next_tick_ns: int | None = None
    mono = 0
    for event in events:
        if event.which() == "carParams":
            continue
        mono = event.logMonoTime
        while next_tick_ns is not None and mono > next_tick_ns:
            yield clock.frame(next_tick_ns)
            next_tick_ns += period_ns
        if clock.feed(event) and next_tick_ns is None and clock.latest.ready():
            clock.start(mono)
            next_tick_ns = mono
    # A tick at or before the last event is complete even though no later event arrived to close it.
    while next_tick_ns is not None and next_tick_ns <= mono:
        yield clock.frame(next_tick_ns)
        next_tick_ns += period_ns


class ReplaySource:
    """Frames from a recorded route, read with carrotpilot's LogReader.

    `route` is anything LogReader takes: "<dongle>/<route>/<segments>/r" or a local log path.
    """

    def __init__(self, route: str):
        self.route = route
        self._frames: list[SceneFrame] | None = None

    def frames(self) -> Iterator[SceneFrame]:
        if self._frames is None:
            from openpilot.tools.lib.logreader import LogReader  # noqa: PLC0415  (needs carrotpilot on PYTHONPATH)

            events = sorted(LogReader(self.route), key=lambda e: e.logMonoTime)
            car_params = next((e.carParams for e in events if e.which() == "carParams"), None)
            self._frames = list(sample_frames(events, car_params=car_params))
            if not self._frames:
                raise RuntimeError(f"no frames from {self.route}: the log has no carState + modelV2")
        return iter(self._frames)


class HeldSource:
    """One moment of another source, repeated at the frame rate: identical before/after screenshots."""

    def __init__(self, source: FrameSource, at_s: float):
        self.source = source
        self.at_s = at_s

    def frames(self) -> Iterator[SceneFrame]:
        held = min(self.source.frames(), key=lambda f: abs(f.t - self.at_s))
        for i in itertools.count():
            age_ms = None if held.carStateAgeMs is None else held.carStateAgeMs + round(i * 1000 / FRAME_HZ)
            yield replace(held, t=round(i / FRAME_HZ, 3), carStateAgeMs=age_ms)
