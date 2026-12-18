"""Side zones: the nearest car in the lane on each side, behind ego (rear zones) and ahead of it (front zones), as the
cluster draws them.

ccNC 0x162 carries them (opendbc hyundai_canfd.dbc LR_* / RR_* / LF_* / RF_*) and ADRV 0x1EA mirrors the same values,
so 0x1EA is read only while no fresh 0x162 is. Each zone has a detect state and a longitudinal distance in 0.1 m steps;
its lateral is a constant 3.0 m lane code, not a measurement, so it is not read. (ccnc.py reads the front zones' detect
field as the cluster's icon for vehicle classes.)

All four zones share one origin with the radar's dRel: a car passing ego reads LR 0.3 then LF 0.1 on the next frame
(IONIQ 9 seg40, 5.70 s), and the other way LF 0.1, LR 0.0, LR 0.1 (18.90 s). So d = -distance behind and +distance
ahead in the frame's ego coordinates, with no offset. Not checked against ground truth.

Only a detecting zone with a distance below saturation places a car. The rear distance saturates for a car the zone
notices but cannot range (25.0 m on IONIQ 9, 20.0 m on KONA EV 2 and IONIQ 6); that is a car present at an unknown
distance. The same 20.0 and 25.0 count as saturation in the front zones, and so do their empty-slot values from 204.0 m.
A zone that is off, or a message that is missing or stale, says nothing about the lane.

Off is detect 0, or the idle reading the owner's IONIQ 9 sends instead: detect 30 on 0x162 (no class in the DBC, which
names 1-14), mirrored as 4 on 0x1EA, with distance 0. The same car also ranges cars under 30 / 4 for whole drives
(route 0000000a--9593356269 seg 4, 2026-12-10, bus 2), so the code alone is not off; with distance 0 it is. It sits in all
four zones at once for seconds at a time (2026-12-07), and in a rear zone for minutes while ego waits at a light with
the car that passed it stopped ahead in the front zone (seg 4, 24-77 s): read as a range, that was a car level with ego
that was not there. carrot passes 30 / 4 with distance 0 on unchanged and relabels every other 30 / 4 a car (3 / 1) in
the 0x162 / 0x1EA it transmits. A real car level with ego reads distance 0 under a car's code (seg40, 18.95 s).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .can import ADRV_ADDRESS, CCNC_ADDRESS, CanSample, fresh

End = Literal["rear", "front"]

# address -> (end, side) -> (detect start bit, detect width, distance start bit, distance width), little-endian bit
# numbering, distance in 0.1 m. The DBC gives 0x162 LR_DETECT_DISTANCE as 175|8@0 (all of byte 21) and the 0x1EA
# detect fields as big-endian 3-bit fields: LF 74|3@0, RF 98|3@0, LR 162|3@0, RR 186|3@0.
_LAYOUT: dict[int, dict[tuple[End, str], tuple[int, int, int, int]]] = {
    CCNC_ADDRESS: {
        ("rear", "left"): (163, 5, 168, 8), ("rear", "right"): (192, 5, 197, 8),
        ("front", "left"): (112, 5, 117, 11), ("front", "right"): (136, 5, 141, 11),
    },
    ADRV_ADDRESS: {
        ("rear", "left"): (160, 3, 139, 8), ("rear", "right"): (184, 3, 163, 8),
        ("front", "left"): (72, 3, 46, 11), ("front", "right"): (96, 3, 75, 11),
    },
}
# 20.0 m on every car: a real 20.0 on IONIQ 9 is lost, but a KONA's 20.0 read as a range would put a car past the chase
# camera's frame and end it.
_SATURATED_RAW = frozenset({200, 250})
_SATURATED_FROM_RAW = {8: 250, 11: 2040}
_SIGN: dict[End, int] = {"rear": -1, "front": 1}
_IDLE_DETECT = {CCNC_ADDRESS: 30, ADRV_ADDRESS: 4}


@dataclass(frozen=True)
class Zone:
    """A zone that sees a car: [d] metres from ego (negative behind), or None when it cannot range it."""
    d: float | None

    def to_wire(self) -> dict[str, float]:
        return {} if self.d is None else {"d": self.d}


@dataclass(frozen=True)
class Zones:
    left: Zone | None
    right: Zone | None

    def to_wire(self) -> dict[str, dict[str, float] | None]:
        return {side: None if zone is None else zone.to_wire() for side, zone in (("left", self.left), ("right", self.right))}


def _field(value: int, start: int, width: int) -> int:
    return (value >> start) & ((1 << width) - 1)


def _zone(
    word: int, end: End, idle: int, detect_bit: int, detect_width: int, distance_bit: int, distance_width: int,
) -> Zone | None:
    detect = _field(word, detect_bit, detect_width)
    raw = _field(word, distance_bit, distance_width)
    if detect == 0 or (detect == idle and raw == 0):
        return None
    if raw in _SATURATED_RAW or raw >= _SATURATED_FROM_RAW[distance_width]:
        return Zone(None)
    return Zone(round(0.0 + _SIGN[end] * raw / 10, 1))


def decode_zones(address: int, data: bytes, end: End) -> Zones:
    word = int.from_bytes(data, "little")
    layout, idle = _LAYOUT[address], _IDLE_DETECT[address]
    return Zones(_zone(word, end, idle, *layout[(end, "left")]), _zone(word, end, idle, *layout[(end, "right")]))


def side_zones(samples: Mapping[int, CanSample], now_ns: int | None, end: End) -> Zones | None:
    """The zones at `now_ns` from a fresh 0x162, else a fresh 0x1EA, else None."""
    for address in (CCNC_ADDRESS, ADRV_ADDRESS):
        sample = fresh(samples.get(address), now_ns)
        if sample is not None:
            return decode_zones(address, sample.data, end)
    return None
