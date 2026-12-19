"""Raw CAN messages the bridge decodes itself, kept one sample per address from one bus.

A message can reach the panda on more than one bus, and the panda logs what it transmits as src 128 + bus; carrot
rewrites some 0x162 fields in what it sends. So transmitted copies are skipped and each address is read from the lowest
bus it arrives on: a higher bus is used only while the lower one's sample is stale.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

MAX_AGE_NS = 500_000_000
CCNC_ADDRESS = 0x162
ADRV_ADDRESS = 0x1EA
RADAR_FIRST_ADDRESS = 0x3A5  # the front radar's 32 object slots, 0x3A5..0x3C4 (radar.py)
RADAR_SLOTS = 32
RADAR_LENGTH = 24
RADAR_BUS = 0  # the radar's slots are read from this bus alone: the same addresses elsewhere are other messages
LANE_ADDRESS = 0x362  # CAM_0x362, the front camera's lane-line colour and type (carrotpilot's DBC)
# Received on bus 1 or 2 depending on the car (1 in our own drives, 2 in the Ioniq 9 fixture). carrot transmits a copy
# towards bus 0, so bus 0 is never read for it.
LANE_BUSES = frozenset({1, 2})
WATCHED_LENGTHS = {
    CCNC_ADDRESS: 32, ADRV_ADDRESS: 32, LANE_ADDRESS: 32,
    **{address: RADAR_LENGTH for address in range(RADAR_FIRST_ADDRESS, RADAR_FIRST_ADDRESS + RADAR_SLOTS)},
}
_TX_SRC = 128


@dataclass(frozen=True)
class CanSample:
    data: bytes
    bus: int
    log_ns: int


def lane_codes(data: bytes) -> tuple[int, int]:
    """CAM_0x362's left and right lane line as carrotpilot's colour * 10 + type: types in byte 5 and colours in byte 6,
    the left line in each low nibble and the right in the high one."""
    return (data[6] & 0xF) * 10 + (data[5] & 0xF), (data[6] >> 4) * 10 + (data[5] >> 4)


def fresh(sample: CanSample | None, now_ns: int | None) -> CanSample | None:
    if sample is None or now_ns is None or not 0 <= now_ns - sample.log_ns <= MAX_AGE_NS:
        return None
    return sample


def keep_latest(
    frames: Iterable[Any], log_ns: int, kept: Mapping[int, CanSample],
    *, on_radar_frame: Callable[[int, CanSample], None] | None = None,
) -> dict[int, CanSample]:
    """Keep the last watched frame on the lowest bus and report every accepted radar frame in batch order."""
    found: dict[int, CanSample] = {}
    for frame in frames:
        length = WATCHED_LENGTHS.get(frame.address)
        if length is None:
            continue
        bus = int(frame.src)
        if bus >= _TX_SRC or len(frame.dat) != length:
            continue
        is_radar = RADAR_FIRST_ADDRESS <= frame.address < RADAR_FIRST_ADDRESS + RADAR_SLOTS
        if is_radar and bus != RADAR_BUS:
            continue
        if frame.address == LANE_ADDRESS and bus not in LANE_BUSES:
            continue
        best = found.get(frame.address)
        if best is None or bus <= best.bus:
            sample = CanSample(bytes(frame.dat), bus, log_ns)
            found[frame.address] = sample
            if is_radar and on_radar_frame is not None:
                on_radar_frame(frame.address - RADAR_FIRST_ADDRESS, sample)
    out = dict(kept)
    for address, sample in found.items():
        previous = kept.get(address)
        if previous is None or sample.bus <= previous.bus or fresh(previous, log_ns) is None:
            out[address] = sample
    return out
