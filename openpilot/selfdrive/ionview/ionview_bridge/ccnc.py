"""Hyundai/Kia CAN FD cluster message ccNC 0x162 (opendbc hyundai_canfd.dbc, BO_ 354, 32 bytes).

The cluster draws the objects it tracks as icons: a car, a truck, a person. openpilot's radar
gives no class, so this is the only class signal on the wire. Slots are the cluster's own
bookkeeping and can be reassigned between targets from one frame to the next.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from .can import MAX_AGE_NS, CanSample

CCNC_LENGTH = 32

# name -> (icon start bit, distance start bit, lateral start bit), little-endian Intel numbering
_SLOT_BITS = (
    ("LEAD", 64, 69, 80),
    ("LEAD_LEFT", 112, 117, 128),
    ("LEAD_RIGHT", 136, 141, 152),
)
_ICON_BITS, _DISTANCE_BITS, _LATERAL_BITS = 5, 11, 7
DISTANCE_SENTINEL_M = 204.0  # an empty slot reads 204.6 / 204.7, or 0
EMPTY_DISTANCE_M = 0.05  # raw distance 0 is an empty slot whatever its icon says; real detections start at 0.1

# icon pairs are gray / white variants of the same picture; car and box are left unclassed on purpose
_ICON_CLASS = {
    5: "box_truck", 6: "box_truck",
    7: "pedestrian", 8: "pedestrian",
    9: "bicycle", 10: "bicycle",
    11: "motorcycle", 12: "motorcycle",
}

GATE_DISTANCE_M = 3.0
MAIN_LANE_HALF_WIDTH_M = 1.8


@dataclass(frozen=True)
class Slot:
    name: str
    icon: int
    distance_m: float
    lateral_m: float


@dataclass(frozen=True)
class CcncReading:
    slots: tuple[Slot, ...]
    log_ns: int


def _field(value: int, start: int, width: int) -> int:
    return (value >> start) & ((1 << width) - 1)


def ccnc_slots(data: bytes) -> list[Slot]:
    if len(data) != CCNC_LENGTH:
        raise ValueError(f"ccNC 0x162 is {CCNC_LENGTH} bytes, got {len(data)}")
    word = int.from_bytes(data, "little")
    return [
        Slot(
            name,
            _field(word, icon_bit, _ICON_BITS),
            round(_field(word, dist_bit, _DISTANCE_BITS) * 0.1, 1),
            round(_field(word, lat_bit, _LATERAL_BITS) * 0.1, 1),
        )
        for name, icon_bit, dist_bit, lat_bit in _SLOT_BITS
    ]


def ccnc_reading(sample: CanSample | None) -> CcncReading | None:
    return None if sample is None else CcncReading(tuple(ccnc_slots(sample.data)), sample.log_ns)


def _tracked(slot: Slot) -> str | None:
    if slot.distance_m < EMPTY_DISTANCE_M or slot.distance_m >= DISTANCE_SENTINEL_M:
        return None
    return _ICON_CLASS.get(slot.icon)


def _accepts(slot: Slot, d: float, y: float) -> bool:
    if abs(d - slot.distance_m) >= GATE_DISTANCE_M:
        return False
    if slot.name == "LEAD":
        # lateral is an unsigned magnitude with an untested convention, so the main slot only means "ego lane"
        return abs(y) < MAIN_LANE_HALF_WIDTH_M
    return y > 0 if slot.name == "LEAD_LEFT" else y < 0


def tag_classes(cars: Sequence[Any], reading: CcncReading | None, now_ns: int | None, same_track: Any) -> list[Any]:
    """Cars with vehicleClass set from the cluster's slots; nothing else about them changes.

    Observations of one physical target (same track id, for a radar lead that is also a live track)
    are one target; matching any member of a group joins it, transitively. Each slot tags the one nearest target inside its gate, each target takes at most
    one class, and the closest slot-target pairs win. Every observation of a tagged target gets it.
    """
    if reading is None or now_ns is None or not 0 <= now_ns - reading.log_ns <= MAX_AGE_NS:
        return list(cars)
    root = list(range(len(cars)))

    def find(i: int) -> int:
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i

    for i, car in enumerate(cars):
        for j in range(i):
            if same_track(car, cars[j].id, cars[j].dRel, cars[j].yRel, cars[j].vRel):
                root[find(i)] = find(j)
    target_of = [find(i) for i in range(len(cars))]
    pairs = []
    for s, slot in enumerate(reading.slots):
        if _tracked(slot) is None:
            continue
        for i, car in enumerate(cars):
            if _accepts(slot, car.dRel, car.yRel):
                side_gap = 0.0 if slot.name == "LEAD" else abs(abs(car.yRel) - slot.lateral_m)
                pairs.append((abs(car.dRel - slot.distance_m), side_gap, s, target_of[i]))
    classes: dict[int, str] = {}
    used_slots: set[int] = set()
    for _, _, s, t in sorted(pairs):
        if s in used_slots or t in classes:
            continue
        used_slots.add(s)
        classes[t] = _tracked(reading.slots[s]) or ""
    return [replace(car, vehicleClass=classes.get(target_of[i], car.vehicleClass)) for i, car in enumerate(cars)]
