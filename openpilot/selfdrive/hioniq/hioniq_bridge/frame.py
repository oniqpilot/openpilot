"""Scene frame: the one JSON shape the phone app draws from.

Every point is in the ego frame: x forward, y left, metres, on the ground plane.
modelV2 uses y-right (device frame), radarState and liveTracks use y-left, so the
sign flip for model lines happens here and nowhere else.
"""
from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from .can import CCNC_ADDRESS, LANE_ADDRESS, MAX_AGE_NS, RADAR_SLOTS, CanSample, keep_latest, lane_codes
from .ccnc import ccnc_reading, tag_classes
from .nav import Nav, build_nav
from .radar import (
    RADAR_HISTORY,
    Oncoming,
    SlotFrame,
    copied_frame,
    oncoming_cars,
    slot_life,
)
from .zones import Zones, side_zones

FRAME_VERSION = 1

TRACK_MAX_LATERAL_M = 12.0
TRACK_MAX_RANGE_M = 150.0
TRACK_MIN_RANGE_M = -40.0  # corner radars see cars behind ego
TRACK_MIN_ABS_SPEED_MPS = 5.0  # require motion before accepting possible roadside clutter
SAME_TRACK_DX_M = 2.5
SAME_TRACK_DY_M = 0.65
SAME_TRACK_DV_MPS = 1.5

SOURCE_RADAR_LEAD = "radar_lead"
SOURCE_LIVE_TRACK = "live_track"
SOURCE_CORNER = "corner"  # liveTracks points from a corner radar

# carrot's radar layouts (opendbc hyundai/values.py: HyundaiFlags.CANFD, HyundaiExtFlags.RADAR_GROUP1 / RADAR_GROUP3). On a
# CAN-FD Hyundai with neither group flag, carrot reads the 0x3A5 front radar (radar.py) and publishes slot n as liveTracks
# trackId 32 + n (radar_interface.py, RadarInterface._update), up to a radar cycle late. Other layouts number their
# tracks otherwise.
_HYUNDAI_CANFD = 1 << 13
_RADAR_GROUP1 = 1 << 7
_RADAR_GROUP3 = 1 << 11
FRONT_SLOT_TRACK_ID = 32

# Which carState status fields each opendbc brand's carstate.py actually assigns. capnp gives
# 0 / False for unset fields, so a field is only sent for brands listed here; the test
# test_brand_tables_match_opendbc re-derives these sets from the carrotpilot checkout.
BRANDS_WITHOUT_DOOR_SEATBELT = frozenset({"body", "mock"})
BRANDS_WITH_FUEL_GAUGE = frozenset({"body"})
BRANDS_WITHOUT_BLINKERS = frozenset({"body", "mock"})
BRANDS_WITH_BRAKE_LIGHTS = frozenset({"hyundai", "tesla"})
# The electric parking brake and auto hold: only brands whose opendbc carstate sets them (an unset field reads False).
BRANDS_WITH_PARKING_BRAKE = frozenset({"ford", "gm", "honda", "hyundai", "psa", "tesla", "toyota", "volkswagen"})
BRANDS_WITH_BRAKE_HOLD = frozenset({"honda", "hyundai", "tesla", "toyota"})
BRANDS_WITHOUT_BLINDSPOT = frozenset({"body", "mock", "nissan", "psa"})  # also needs carParams.enableBsm

LANE_LINE_MAX_AGE_NS = 1_000_000_000  # a camera lane-line report older than this is not the road we are on

Point = tuple[float, float]
Line = tuple[Point, ...]


@dataclass(frozen=True)
class Lead:
    dRel: float
    yRel: float
    vRel: float
    status: bool


@dataclass(frozen=True)
class Car:
    """A surrounding car, ego frame. accel is its absolute longitudinal m/s^2 when known."""
    id: int
    source: str
    dRel: float
    yRel: float
    vRel: float
    accel: float | None = None
    vehicleClass: str | None = None  # sedan, suv, pickup, van, box_truck, bus, motorcycle, semi
    sample: int | None = None  # the liveTracks message the point came in: its log time in microseconds
    # Set on carrot's copy of a front radar slot (frame.oncoming's id), not a reading of its own. frontLife is the life of
    # the object it copies (Oncoming.life); on carrot's own layout a copy the bridge cannot match comes without it.
    frontSlot: int | None = None
    frontLife: int | None = None
    frontSample: int | None = None  # log time of the copied CAN frame, in microseconds
    movingHistory: bool | None = None  # slow return with continuous prior forward motion

    def to_wire(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class CarStatus:
    """Dashboard status. None means openpilot does not read it for this car: hide it."""
    gear: str | None = None
    doorOpen: bool | None = None
    seatbeltUnlatched: bool | None = None
    fuelGauge: float | None = None
    setSpeedKmh: int | None = None
    brakeLights: bool | None = None
    parkingBrake: bool | None = None  # the electric parking brake is applied
    brakeHoldActive: bool | None = None  # auto hold is holding the car
    leftBlinker: bool | None = None
    rightBlinker: bool | None = None
    reverseLights: bool | None = None  # derived: gear is reverse
    leftBlindspot: bool | None = None
    rightBlindspot: bool | None = None
    leftLaneLine: int | None = None  # carrotpilot code colour*10 + type, only while the camera report is fresh
    rightLaneLine: int | None = None
    laneLineAgeMs: int | None = None  # age of that camera report at this frame
    # The lamps come from carState.bodyState (body_status) on the cars openpilot decodes them for; None elsewhere.
    headlights: bool | None = None
    automaticHeadlights: bool | None = None
    highBeam: bool | None = None
    locked: bool | None = None  # every door locked (carState.bodyState); None while the car does not say
    # One bit per window that is not fully closed (0x01 the driver's; the others unmapped), 0 all closed.
    windowOpenFlags: int | None = None
    seatPosition: float | None = None  # driver seat fore/aft, 0 rearmost .. 1 foremost
    # Steering-wheel angle, degrees, positive to the left (openpilot's convention); the app turns the park model's front wheels.
    steeringAngleDeg: float | None = None
    # The wiper switch: off, low, high, mist, auto or int0..int7 (older Hyundai CAN CGW1); no source yet, so None.
    wiper: str | None = None
    # Tyre pressures from carState.tpms (the unit is whatever the car reports: bar or psi; the app tells them apart by size).
    # Cars without a TPMS message report 0, which is sent as None so the app hides the readout.
    tpmsFl: float | None = None
    tpmsFr: float | None = None
    tpmsRl: float | None = None
    tpmsRr: float | None = None

    def to_wire(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class CarDoors:
    """Each panel's open state from carState.bodyState (True open); None while the car does not say. The app opens the
    P studio's panels from it. Absent from the wire when no panel is known."""
    frontLeft: bool | None = None
    frontRight: bool | None = None
    rearLeft: bool | None = None
    rearRight: bool | None = None
    tailgate: bool | None = None

    def to_wire(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class LaneChange:
    """openpilot's own lane change (modelV2.meta); absent from the frame while it is off."""
    state: str  # preLaneChange, laneChangeStarting, laneChangeFinishing
    direction: str  # left, right


@dataclass(frozen=True)
class Overtake:
    """openpilot's overtake assist (modelV2.meta.overtakeState); absent from the frame unless it owns the lane change.

    signal: its lamp is on and it is checking the target lane; changing / passing: it is moving or has moved over;
    cancelled / aborted: it has just ended, [reason] says why (cancelled by steering the other way, or the gate that
    stopped it). [direction] is the lane change's side once openpilot has set it.
    """
    state: str  # signal, changing, passing, cancelled, aborted
    reason: str | None = None  # timeout, rear, front, roadClass, junction, solidLine, ..., torqueSignal, torqueMoving, torqueLate
    direction: str | None = None  # left, right

    def to_wire(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}


OVERTAKE_SHOWN_STATES = frozenset({"signal", "changing", "passing", "cancelled", "aborted"})


@dataclass(frozen=True)
class Openpilot:
    """selfdriveState: engagement state and the alert openpilot is showing, text in openpilot's language."""
    state: str  # disabled, preEnabled, enabled, softDisabling, overriding
    alertText1: str | None = None
    alertText2: str | None = None
    experimentalMode: bool | None = None
    streakDistanceM: int | None = None
    alertStatus: str | None = None  # normal, userPrompt, critical; only with text
    # selfdriveState.personality (LongitudinalPersonality), read only: the app shows it and never sets it.
    personality: str | None = None  # aggressive, standard, relaxed, moreRelaxed

    def to_wire(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class SceneFrame:
    t: float
    vEgo: float
    laneLines: tuple[Line, ...]
    laneLineProbs: tuple[float, ...]
    roadEdges: tuple[Line, ...]
    path: Line
    leads: tuple[Lead, ...]
    cars: tuple[Car, ...] = ()
    car: CarStatus = CarStatus()
    carDoors: CarDoors | None = None
    nav: Nav | None = None
    laneChange: LaneChange | None = None
    overtake: Overtake | None = None
    openpilot: Openpilot | None = None
    carStateAgeMs: int | None = None  # vehicle sample age at this frame; None means unknown or invalid
    # Which run of frames this one belongs to: the app starts afresh whenever it changes, whatever t does. Set by server.looped() and play_live().
    stream: int | None = None
    # The cluster's side zones (zones.py), on the wire as {"left": {"d": -9.2} | {} | null, "right": ...}: the nearest
    # car's d (negative behind ego in rearZones, positive ahead in frontZones), a car it cannot range, or nothing said.
    # Both absent while no fresh 0x162 / 0x1EA.
    rearZones: Zones | None = None
    frontZones: Zones | None = None
    # Cars driving towards us from the front radar's object list (radar.py); absent from the wire while there are none.
    oncoming: tuple[Oncoming, ...] = ()
    # The model's std (m) for each of roadEdges, in order; absent from the wire when the model does not give one per edge.
    roadEdgeStds: tuple[float, ...] | None = None

    def to_json(self) -> str:
        # Shallow: asdict would deep-copy every lane-line point on each frame, the costliest step of a live tick.
        body: dict[str, Any] = {"version": FRAME_VERSION, **{f.name: getattr(self, f.name) for f in fields(self)}}
        body["leads"] = [asdict(lead) for lead in self.leads]
        body["cars"] = [c.to_wire() for c in self.cars]
        body["car"] = self.car.to_wire()
        if self.carStateAgeMs is None:
            del body["carStateAgeMs"]
        if self.roadEdgeStds is None:
            del body["roadEdgeStds"]
        if self.stream is None:
            del body["stream"]
        if self.carDoors is None:
            del body["carDoors"]
        else:
            body["carDoors"] = self.carDoors.to_wire()
        if self.nav is None:
            del body["nav"]
        else:
            body["nav"] = self.nav.to_wire()
        if self.laneChange is None:
            del body["laneChange"]
        else:
            body["laneChange"] = asdict(self.laneChange)
        if self.overtake is None:
            del body["overtake"]
        else:
            body["overtake"] = self.overtake.to_wire()
        if self.openpilot is None:
            del body["openpilot"]
        else:
            body["openpilot"] = self.openpilot.to_wire()
        if self.oncoming:
            body["oncoming"] = [o.to_wire() for o in self.oncoming]
        else:
            del body["oncoming"]
        for key in ("rearZones", "frontZones"):
            zones = getattr(self, key)
            if zones is None:
                del body[key]
            else:
                body[key] = zones.to_wire()
        return json.dumps(body, allow_nan=False, separators=(",", ":"))


SERVICES = ("carState", "modelV2", "radarState", "liveTracks", "carParams", "navInstruction", "carrotNavi", "selfdriveState")


@dataclass
class TrackMotion:
    """Only carry motion evidence across consecutive, spatially continuous radar samples."""
    sample: int | None = field(default=None, init=False)
    dt: float = field(default=0, init=False)
    previous: dict[tuple[str, int], tuple[float, float, float, int]] = field(default_factory=dict, init=False)
    tracks: dict[tuple[str, int], tuple[float, float, float, int]] = field(default_factory=dict)

    def begin(self, sample: int) -> None:
        if self.sample != sample:
            self.previous = self.tracks
            self.dt = 0 if self.sample is None else (sample - self.sample) / 1e6
            self.sample = sample
            self.tracks = {}

    def observe(self, source: str, track_id: int, d: float, y: float, v: float, speed: float) -> bool:
        key = source, track_id
        count = 0
        old = self.previous.get(key)
        if old and 0 < self.dt <= 0.2:
            x0, y0, v0, n = old
            if abs(d - x0 - v0 * self.dt) < 1 and abs(y - y0) < 0.65 and abs(v - v0) < 1.5:
                count = n
        if speed >= TRACK_MIN_ABS_SPEED_MPS:
            count = min(3, count + 1)
        elif count < 3 or speed < -1:
            count = 0
        self.tracks[key] = d, y, v, count
        return count == 3


@dataclass
class LatestMessages:
    """Most recent message per service, as capnp readers."""
    carState: Any = None
    modelV2: Any = None
    radarState: Any = None
    liveTracks: Any = None
    liveTracks_ns: int | None = None  # log time of the liveTracks message above; a tick that reuses it sends it again
    carParams: Any = None
    navInstruction: Any = None
    carrotNavi: Any = None
    selfdriveState: Any = None
    can: dict[int, CanSample] = field(default_factory=dict)
    radar_history: dict[int, tuple[SlotFrame, ...]] = field(default_factory=dict)  # per front radar slot, oldest first
    # Keep the ID across empty frames, including multiple slot transitions in one CAN batch.
    _last_radar_life: dict[int, int] = field(default_factory=dict, repr=False, compare=False)
    # front_copies of the last message: one object that live's filtered views (dataclasses.replace) share
    _copies: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    motion: TrackMotion = field(default_factory=TrackMotion, repr=False, compare=False)

    def ready(self) -> bool:
        return self.carState is not None and self.modelV2 is not None

    def update(self, which: str, msg: Any) -> bool:
        if which not in SERVICES:
            return False
        setattr(self, which, msg)
        return True

    def front_copies(self) -> Mapping[int, SlotFrame]:
        """Map liveTracks IDs to their copied CAN frames. Match once per message so resends keep the same copies."""
        msg, ns = self.liveTracks, self.liveTracks_ns
        if msg is None or ns is None:
            return {}
        cache = self._copies
        if cache.get("msg") is not msg or cache.get("ns") != ns:
            copies = {}
            for p in msg.points:
                slot = _front_slot(p)
                d, y, v = float(p.dRel), float(p.yRel), float(p.vRel)
                if slot is None or not (math.isfinite(d) and math.isfinite(y) and math.isfinite(v)):
                    continue
                frame = copied_frame(self.radar_history.get(slot, ()), d, y, v, ns)
                if frame is not None:
                    copies[int(p.trackId)] = frame
            cache.update(msg=msg, ns=ns, copies=copies)
        return cache["copies"]

    def update_can(self, frames: Any, log_ns: int) -> None:
        self.can = keep_latest(frames, log_ns, self.can, on_radar_frame=self._record_radar_frame)

    def _record_radar_frame(self, slot: int, sample: CanSample) -> None:
        history = self.radar_history.get(slot, ())
        previous = history[-1] if history else None
        life = slot_life(previous, sample, last_life=self._last_radar_life.get(slot))
        if life is not None:
            self._last_radar_life[slot] = life
        self.radar_history[slot] = (*history, SlotFrame(sample, life))[-RADAR_HISTORY:]


def _finite(value: float, default: float = 0.0) -> float:
    value = float(value)
    return value if math.isfinite(value) else default


def _r(value: float) -> float:
    return round(_finite(value), 2)


def _model_line(xyz: Any) -> Line:
    isfinite = math.isfinite
    return tuple((round(x, 2), round(-y, 2)) for x, y in zip(xyz.x, xyz.y, strict=False) if isfinite(x) and isfinite(y))


def _edge_stds(model: Any) -> tuple[float, ...] | None:
    stds = [float(s) for s in getattr(model, "roadEdgeStds", ())]
    if not stds or len(stds) != len(model.roadEdges) or not all(math.isfinite(s) for s in stds):
        return None
    return tuple(round(s, 2) for s in stds)


def _lead(lead: Any) -> Lead:
    return Lead(dRel=_r(lead.dRel), yRel=_r(lead.yRel), vRel=_r(lead.vRel), status=bool(lead.status))


def _optional(value: float) -> float | None:
    value = float(value)
    return round(value, 2) if math.isfinite(value) else None


def _same_track(car: Car, track_id: int, d: float, y: float, v: float) -> bool:
    return (
        track_id >= 0 and car.id == track_id
        and abs(car.dRel - d) < SAME_TRACK_DX_M
        and abs(car.yRel - y) < SAME_TRACK_DY_M
        and abs(car.vRel - v) < SAME_TRACK_DV_MPS
    )


def _lead_cars(radar: Any) -> list[Car]:
    cars: list[Car] = []
    for lead in (radar.leadOne, radar.leadTwo):
        if not lead.status:
            continue
        track_id = int(lead.radarTrackId)
        duplicate = any(
            _same_track(c, track_id, lead.dRel, lead.yRel, lead.vRel)
            or (
                track_id < 0 and c.id == track_id
                and (c.dRel, c.yRel, c.vRel) == (_r(lead.dRel), _r(lead.yRel), _r(lead.vRel))
            )
            for c in cars
        )
        if duplicate:
            continue
        cars.append(Car(track_id, SOURCE_RADAR_LEAD, _r(lead.dRel), _r(lead.yRel), _r(lead.vRel), _optional(lead.aLeadK)))
    return cars


def _track_source(point: Any) -> str:
    return SOURCE_CORNER if str(point.radarSource).startswith("corner") else SOURCE_LIVE_TRACK


def copies_front_slots(car_params: Any) -> bool | None:
    """Whether carrot's liveTracks 32..63 are copies of the front radar slots the bridge reads (radar group 2); None while
    no carParams says (a replay cut without the event, or live before card has written them)."""
    if car_params is None:
        return None
    if str(car_params.brand) != "hyundai":
        return False
    flags, ext_flags = int(getattr(car_params, "flags", 0)), int(getattr(car_params, "extFlags", 0))
    return bool(flags & _HYUNDAI_CANFD) and not ext_flags & (_RADAR_GROUP1 | _RADAR_GROUP3)


def _front_slot(point: Any) -> int | None:
    slot = int(point.trackId) - FRONT_SLOT_TRACK_ID
    source = str(point.radarSource)
    if 0 <= slot < RADAR_SLOTS and not source.startswith("corner") and source != "scc":
        return slot
    return None


def _track_cars(
    live_tracks: Any, v_ego: float, a_ego: float, sample: int | None = None, copies: Mapping[int, SlotFrame] | None = None,
    observed_slots: Collection[int] = (), motion: TrackMotion | None = None,
) -> list[Car]:
    """liveTracks points as cars; those in [copies] (LatestMessages.front_copies) marked as their slot's copies, with the
    life and sample they copy. On the known group-2 layout, points for [observed_slots] are copies even without a match."""
    cars: list[Car] = []
    if motion is not None and sample is not None:
        motion.begin(sample)
    for p in live_tracks.points:
        d, y, v = float(p.dRel), float(p.yRel), float(p.vRel)
        if not (math.isfinite(d) and math.isfinite(y) and math.isfinite(v)):
            continue
        if not (TRACK_MIN_RANGE_M <= d <= TRACK_MAX_RANGE_M and d != 0.0 and abs(y) <= TRACK_MAX_LATERAL_M):
            continue
        track_id = int(p.trackId)
        source = _track_source(p)
        confirmed = motion is not None and sample is not None and track_id >= 0 and motion.observe(
            source, track_id, d, y, v, v_ego + v,
        )
        slow = abs(v_ego + v) < TRACK_MIN_ABS_SPEED_MPS
        if slow and (not confirmed or abs(y) > 5.0):
            continue
        # Retain observations from other sources, including the lead's own live return.
        # The Android selector uses both to confirm a handover without restarting the marker.
        if any(c.source == source and _same_track(c, track_id, d, y, v) for c in cars):
            continue
        a_rel = _optional(p.aRel)
        accel = None if a_rel is None else round(a_rel + a_ego, 2)
        copied = None if copies is None else copies.get(track_id)
        slot = _front_slot(p)
        if copied is None and slot not in observed_slots:
            slot = None
        cars.append(Car(
            track_id, source, _r(d), _r(y), _r(v), accel, sample=sample, frontSlot=slot, movingHistory=True if slow else None,
            frontLife=None if copied is None else copied.life,
            frontSample=None if copied is None else copied.sample.log_ns // 1000,
        ))
    return cars


def _lane_line_codes(
    car_state: Any, now_ns: int | None, lane_sample: CanSample | None = None,
) -> tuple[int | None, int | None, int | None]:
    """carrotpilot's leftLaneLine / rightLaneLine and their age in ms, or Nones unless the camera reported them
    within LANE_LINE_MAX_AGE_NS of now_ns, the frame's log time.

    laneLineInfoMonoTime is 0 for brands that never set the fields (capnp default 0 would read as "no line"), and for
    stock openpilot, which never decodes them: then the camera's own CAM_0x362 frame, `lane_sample`, is read instead.
    """
    info_ns = int(getattr(car_state, "laneLineInfoMonoTime", 0))
    if info_ns:
        left, right = int(car_state.leftLaneLine), int(car_state.rightLaneLine)
    elif lane_sample is not None:
        (left, right), info_ns = lane_codes(lane_sample.data), lane_sample.log_ns
    else:
        return None, None, None
    if now_ns is None or not 0 <= now_ns - info_ns <= LANE_LINE_MAX_AGE_NS:
        return None, None, None
    return left, right, (now_ns - info_ns) // 1_000_000


def _flag(body: Any, name: str) -> bool | None:
    """A carState.bodyState Flag (unknown / no / yes) as None / False / True."""
    value = str(getattr(body, name, "unknown"))
    return True if value == "yes" else False if value == "no" else None


def body_status(car_state: Any) -> dict[str, Any]:
    """CarStatus fields from carState.bodyState, only those the car reports. A cereal without bodyState (older openpilot)
    or a car openpilot does not decode it for reads all unknown, so nothing is added."""
    body = getattr(car_state, "bodyState", None)
    if body is None:
        return {}
    low, high = _flag(body, "lowBeam"), _flag(body, "highBeam")
    out: dict[str, Any] = {
        "locked": _flag(body, "locked"),
        # On if either beam is on; off only when both are known off, so one unknown beam never reads as lights off.
        "headlights": True if low or high else False if low is False and high is False else None,
        "highBeam": high,
    }
    if bool(getattr(body, "windowsKnown", False)):
        out["windowOpenFlags"] = int(body.windowOpenFlags)
    seat = float(getattr(body, "seatPosition", -1.0))
    if math.isfinite(seat) and 0.0 <= seat <= 1.0:
        out["seatPosition"] = round(seat, 3)
    return {k: v for k, v in out.items() if v is not None}


def body_doors(car_state: Any) -> CarDoors | None:
    """The panels from carState.bodyState; None while the car says nothing about them."""
    body = getattr(car_state, "bodyState", None)
    if body is None:
        return None
    doors = CarDoors(
        frontLeft=_flag(body, "frontLeftDoorOpen"), frontRight=_flag(body, "frontRightDoorOpen"),
        rearLeft=_flag(body, "rearLeftDoorOpen"), rearRight=_flag(body, "rearRightDoorOpen"),
        tailgate=_flag(body, "trunkOpen"),
    )
    return doors if doors.to_wire() else None


def _car_status(
    car_state: Any, car_params: Any, now_ns: int | None = None, lane_sample: CanSample | None = None,
    *, allow_ioniq_bsm_fallback: bool = False,
) -> CarStatus:
    gear = str(car_state.gearShifter)
    brand = str(car_params.brand) if car_params is not None else None
    reads_door_belt = brand is not None and brand not in BRANDS_WITHOUT_DOOR_SEATBELT
    reads_blinkers = brand is not None and brand not in BRANDS_WITHOUT_BLINKERS
    reads_blindspot = (
        brand is not None and brand not in BRANDS_WITHOUT_BLINDSPOT and bool(getattr(car_params, "enableBsm", False))
    )
    # Dec 20 IONIQ 9 logs report active warnings even with enableBsm unset.
    # An active carState flag is sufficient to display presence on that side.
    reported_bsm = (
        allow_ioniq_bsm_fallback and brand == "hyundai" and str(getattr(car_params, "carFingerprint", "")) == "HYUNDAI_IONIQ_9"
    )
    left_bsm = bool(getattr(car_state, "leftBlindspot", False))
    right_bsm = bool(getattr(car_state, "rightBlindspot", False))
    set_speed = _finite(float(getattr(car_state, "vCruiseCluster", 0)))
    gauge = float(car_state.fuelGauge) if brand in BRANDS_WITH_FUEL_GAUGE else None
    left_line, right_line, lane_age_ms = _lane_line_codes(car_state, now_ns, lane_sample)
    return CarStatus(
        leftLaneLine=left_line,
        rightLaneLine=right_line,
        laneLineAgeMs=lane_age_ms,
        setSpeedKmh=round(set_speed) if 1 <= set_speed <= 250 else None,
        gear=None if gear == "unknown" else gear,
        brakeLights=bool(car_state.brakeLights) if brand in BRANDS_WITH_BRAKE_LIGHTS else None,
        parkingBrake=bool(getattr(car_state, "parkingBrake", False)) if brand in BRANDS_WITH_PARKING_BRAKE else None,
        brakeHoldActive=bool(getattr(car_state, "brakeHoldActive", False)) if brand in BRANDS_WITH_BRAKE_HOLD else None,
        leftBlinker=bool(car_state.leftBlinker) if reads_blinkers else None,
        rightBlinker=bool(car_state.rightBlinker) if reads_blinkers else None,
        reverseLights=None if gear == "unknown" else gear == "reverse",
        leftBlindspot=left_bsm if reads_blindspot or (reported_bsm and left_bsm) else None,
        rightBlindspot=right_bsm if reads_blindspot or (reported_bsm and right_bsm) else None,
        # The driver's door only (the app's P scene swings the driver door on it); the other doors go in carDoors.
        doorOpen=bool(car_state.doorOpen) if reads_door_belt else None,
        seatbeltUnlatched=bool(car_state.seatbeltUnlatched) if reads_door_belt else None,
        fuelGauge=round(gauge, 3) if gauge is not None and 0.0 <= gauge <= 1.0 else None,
        steeringAngleDeg=_steering_angle(car_state),
        tpmsFl=_tpms(car_state, "fl"),
        tpmsFr=_tpms(car_state, "fr"),
        tpmsRl=_tpms(car_state, "rl"),
        tpmsRr=_tpms(car_state, "rr"),
        **body_status(car_state),
    )


def _tpms(car_state: Any, wheel: str) -> float | None:
    value = getattr(getattr(car_state, "tpms", None), wheel, None)
    if value is None or not math.isfinite(float(value)) or float(value) <= 0.0:
        return None
    return round(float(value), 2)


def _steering_angle(car_state: Any) -> float | None:
    angle = getattr(car_state, "steeringAngleDeg", None)
    if angle is None or not math.isfinite(float(angle)):
        return None
    return round(float(angle), 1)


def _lane_change(model: Any) -> LaneChange | None:
    meta = getattr(model, "meta", None)
    if meta is None:
        return None
    state, direction = str(meta.laneChangeState), str(meta.laneChangeDirection)
    if state == "off" or direction not in ("left", "right"):
        return None
    return LaneChange(state=state, direction=direction)


def _overtake(model: Any) -> Overtake | None:
    """The overtake fields read by name: a cereal without them (older openpilot) sends none."""
    meta = getattr(model, "meta", None)
    state = str(getattr(meta, "overtakeState", "off"))
    if state not in OVERTAKE_SHOWN_STATES:
        return None
    reason = str(getattr(meta, "overtakeReason", "none"))
    direction = str(getattr(meta, "laneChangeDirection", "none"))
    return Overtake(
        state=state,
        reason=None if reason == "none" else reason,
        direction=direction if direction in ("left", "right") else None,
    )


PERSONALITIES = frozenset({"aggressive", "standard", "relaxed", "moreRelaxed"})


def _personality(selfdrive: Any) -> str | None:
    """The driving personality openpilot is using; None from a cereal without it or for a value outside the known four."""
    value = getattr(selfdrive, "personality", None)
    name = str(value) if value is not None else None
    return name if name in PERSONALITIES else None


def _openpilot(selfdrive: Any) -> Openpilot | None:
    if selfdrive is None:
        return None
    text1, text2 = str(selfdrive.alertText1), str(selfdrive.alertText2)
    has_text = bool(text1 or text2)
    return Openpilot(
        state=str(selfdrive.state),
        experimentalMode=getattr(selfdrive, "experimentalMode", None),
        alertText1=text1 or None,
        alertText2=text2 or None,
        alertStatus=str(selfdrive.alertStatus) if has_text else None,
        personality=_personality(selfdrive),
    )


def build_frame(
    t: float, latest: LatestMessages, car_state_age_ms: int | None = None, now_ns: int | None = None,
    tick_ns: int | None = None, *, car_state_valid: bool = True,
) -> SceneFrame:
    if not latest.ready():
        raise ValueError("build_frame needs carState and modelV2")
    model = latest.modelV2
    raw_v_ego = float(latest.carState.vEgo)
    v_ego = _finite(raw_v_ego)
    radar = latest.radarState
    leads = () if radar is None else (_lead(radar.leadOne), _lead(radar.leadTwo))
    lead_cars = [] if radar is None else _lead_cars(radar)
    sample = None if latest.liveTracks_ns is None else latest.liveTracks_ns // 1000
    # On group 2, an observed raw slot identifies copies even when their individual frames cannot be matched.
    layout = copies_front_slots(latest.carParams)
    copies = None if layout is False else latest.front_copies()
    track_cars = [] if latest.liveTracks is None else _track_cars(
        latest.liveTracks, v_ego, _finite(latest.carState.aEgo), sample, copies,
        observed_slots=latest.radar_history if layout is True else (), motion=latest.motion,
    )
    can_ns = now_ns if tick_ns is None else tick_ns
    return SceneFrame(
        t=round(t, 3),
        vEgo=_r(v_ego),
        laneLines=tuple(_model_line(line) for line in model.laneLines),
        laneLineProbs=tuple(_r(p) for p in model.laneLineProbs),
        roadEdges=tuple(_model_line(edge) for edge in model.roadEdges),
        roadEdgeStds=_edge_stds(model),
        path=_model_line(model.position),
        leads=leads,
        cars=tuple(tag_classes(lead_cars + track_cars, ccnc_reading(latest.can.get(CCNC_ADDRESS)), can_ns, _same_track)),
        car=_car_status(
            latest.carState, latest.carParams, now_ns, latest.can.get(LANE_ADDRESS),
            allow_ioniq_bsm_fallback=(
                car_state_valid and car_state_age_ms is not None and 0 <= car_state_age_ms <= MAX_AGE_NS // 1_000_000
            ),
        ),
        carDoors=body_doors(latest.carState),
        nav=build_nav(latest.carrotNavi, latest.navInstruction, _finite(latest.carState.speedLimit)),
        laneChange=_lane_change(model),
        overtake=_overtake(model),
        openpilot=_openpilot(latest.selfdriveState),
        carStateAgeMs=car_state_age_ms,
        rearZones=side_zones(latest.can, can_ns, "rear"),
        frontZones=side_zones(latest.can, can_ns, "front"),
        oncoming=oncoming_cars(latest.radar_history, can_ns, v_ego)
        if car_state_valid and math.isfinite(raw_v_ego) else (),
    )
