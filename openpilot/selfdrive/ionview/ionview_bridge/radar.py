"""Oncoming cars from the front radar's own object list on CAN FD (opendbc hyundai_canfd_radar.dbc, RADAR_TRACK_3a5..3c4).

The IONIQ 9's front radar sends 32 slots, 24 bytes each, at 20 Hz on bus 0, whether or not openpilot reads them. carrot
publishes these slots as liveTracks only with EnableRadarTracks on, a setting that also hands it longitudinal control, so
the bridge reads them itself and changes nothing on the car. Only cars driving towards us leave here: same-direction
traffic still comes from radarState and liveTracks.

A slot is a car when VALID_CNT > 10, carrot's own gate (radar_interface.canfd_group2_track_status). The slot index is
the radar's track id, so carrot's liveTracks ids for the same objects are 32 + slot.

VALID_CNT is the radar's age counter for the object in the slot: it counts up from 1 or 2 (steps of 0-2 a frame,
saturating at 255) and restarts when the slot takes another object, to 0 (the empty slot) or, rarely, straight down
(tools/radar_lives.py over 16 segments of the IONIQ 9 route). So a slot holds one object for a life: from a nonzero
count until the count restarts (slot_life). The bridge names the life on every reading and on every carrot copy of one,
so the app ties a copy to its object whichever of its frames reached it.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

from .can import RADAR_FIRST_ADDRESS, RADAR_LENGTH, RADAR_SLOTS, CanSample

RADAR_ADDRESSES = tuple(range(RADAR_FIRST_ADDRESS, RADAR_FIRST_ADDRESS + RADAR_SLOTS))
RADAR_MAX_AGE_NS = 200_000_000  # four radar cycles: a slot that stops arriving is gone, not held

# Ground speed at or below this is a car driving towards us. 5 m/s is also the bridge's floor for any moving track: on
# the IONIQ 9 route the -2..-5 m/s band was clutter that lived one frame, and wall reflections beside a divided
# expressway sit at -3 m/s.
ONCOMING_MAX_GROUND_SPEED_MPS = -5.0
ONCOMING_MAX_RANGE_M = 150.0
ONCOMING_MAX_LATERAL_M = 20.0  # opposite carriageways beyond a wide median reach 15-20 m to the left

_VALID_CNT_MIN = 10


@dataclass(frozen=True)
class Oncoming:
    """A radar object driving towards us, ego frame (x forward, y left, metres); vRel is its closing speed, negative."""
    id: int
    dRel: float
    yRel: float
    vRel: float
    sample: int  # the CAN frame this reading came in: its log time in microseconds. A slot's frame resent is the same sample.
    life: int  # the object's monotonically increasing life ID within its slot (slot_life)

    def to_wire(self) -> dict[str, float]:
        return asdict(self)


def _bits(word: int, start: int, width: int, signed: bool = False) -> int:
    value = (word >> start) & ((1 << width) - 1)
    if signed and value >> (width - 1):
        value -= 1 << width
    return value


@dataclass(frozen=True)
class RadarSlot:
    valid_cnt: int
    d: float
    y: float
    v: float


_D_SCALE, _Y_SCALE, _V_SCALE = 0.05, 0.05, 0.01
# carrot's liveTracks copy of a slot is a radar cycle behind it at most: a copy is looked for among the slot's last
# COPY_WINDOW frames logged by its message. The bridge keeps RADAR_HISTORY, enough for frames logged while it waits.
COPY_WINDOW = 4
RADAR_HISTORY = 8


@dataclass(frozen=True)
class SlotFrame:
    """A front slot's CAN frame and the life of the object in it (None while the slot is empty)."""
    sample: CanSample
    life: int | None


def slot_life(previous: SlotFrame | None, sample: CanSample, *, last_life: int | None = None) -> int | None:
    """The life `sample` belongs to, after the slot's `previous` frame: a nonzero VALID_CNT continues the previous life
    unless the count restarted (from 0, or down) or no frame came for RADAR_MAX_AGE_NS. A new life uses its first
    sample in µs, raised above the last ID if the same batch contains two lives. VALID_CNT 0 is the empty slot."""
    count = sample.data[5]
    if count == 0:
        return None
    if (
        previous is None or previous.life is None or count < previous.sample.data[5]
        or sample.log_ns - previous.sample.log_ns > RADAR_MAX_AGE_NS
    ):
        if last_life is None and previous is not None:
            last_life = previous.life
        sample_us = sample.log_ns // 1000
        return sample_us if last_life is None else max(sample_us, last_life + 1)
    return previous.life


def _raw(data: bytes) -> tuple[int, int, int]:
    """LONG_DIST, LAT_DIST and REL_SPEED as sent, before scaling."""
    if len(data) != RADAR_LENGTH:
        raise ValueError(f"radar track is {RADAR_LENGTH} bytes, got {len(data)}")
    word = int.from_bytes(data, "little")
    return _bits(word, 63, 13), _bits(word, 76, 12, signed=True), _bits(word, 88, 14, signed=True)


def decode_slot(data: bytes) -> RadarSlot:
    """One RADAR_TRACK message. VALID_CNT is 47|8@0+, a big-endian byte that is all of byte 5; the rest are little-endian."""
    d, y, v = _raw(data)
    return RadarSlot(valid_cnt=data[5], d=d * _D_SCALE, y=y * _Y_SCALE, v=v * _V_SCALE)


def copied_frame(history: Sequence[SlotFrame], d: float, y: float, v: float, at_ns: int) -> SlotFrame | None:
    """The slot's CAN frame a liveTracks point logged at `at_ns` copies: carrot publishes slot n's
    LONG_DIST, LAT_DIST and REL_SPEED unchanged as track 32 + n, and only while VALID_CNT passes its gate
    (radar_interface.py), so the three raw values of one of the slot's last COPY_WINDOW fresh frames logged by then
    that passed the gate identify the frame. None when no fresh frame matches."""
    raw = (round(d / _D_SCALE), round(y / _Y_SCALE), round(v / _V_SCALE))
    logged = [f for f in history if 0 <= at_ns - f.sample.log_ns <= RADAR_MAX_AGE_NS][-COPY_WINDOW:]
    for f in reversed(logged):
        if _raw(f.sample.data) == raw and f.sample.data[5] > _VALID_CNT_MIN:
            return f
    return None


def oncoming_cars(slots: Mapping[int, Sequence[SlotFrame]], now_ns: int | None, v_ego: float) -> tuple[Oncoming, ...]:
    """The radar's slots at `now_ns` (each slot's frames, latest last) that hold a car driving towards us within range,
    nearest first."""
    if now_ns is None:
        return ()
    out = []
    for slot, frames in slots.items():
        if not frames:
            continue
        latest = frames[-1]
        sample = latest.sample
        if latest.life is None or not 0 <= now_ns - sample.log_ns <= RADAR_MAX_AGE_NS:
            continue
        s = decode_slot(sample.data)
        if s.valid_cnt <= _VALID_CNT_MIN or v_ego + s.v > ONCOMING_MAX_GROUND_SPEED_MPS:
            continue
        if not (0.0 < s.d <= ONCOMING_MAX_RANGE_M and abs(s.y) <= ONCOMING_MAX_LATERAL_M):
            continue
        out.append(Oncoming(slot, round(s.d, 2), round(s.y, 2), round(s.v, 2), sample.log_ns // 1000, latest.life))
    return tuple(sorted(out, key=lambda o: (o.dRel, o.id)))
