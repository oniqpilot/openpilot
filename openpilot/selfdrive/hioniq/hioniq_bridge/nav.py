"""Next turn and speed limit, from carrot's carrotNavi or upstream navInstruction.

Both are absent from the public demo route, so the frame's `nav` is usually missing.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any

# carrotNavi turnType codes, as carrotpilot's cluster_renderer.py draws them.
CARROT_LEFT_TYPES = frozenset((7, 12, 16, 17, 44, 75, 76, 102, 105, 112, 115, 118, 1000, 1002, 1006))
CARROT_RIGHT_TYPES = frozenset((6, 13, 19, 43, 73, 74, 101, 104, 111, 114, 117, 123, 124, 1001, 1003, 1007))
CARROT_ROUNDABOUT_TYPES = frozenset(range(131, 143))
CARROT_UTURN_TYPE = 14


@dataclass(frozen=True)
class Nav:
    maneuver: str | None = None  # left, right, straight, uturn, roundabout
    distance: float | None = None  # m
    speedLimit: int | None = None  # km/h
    roadName: str | None = None
    remainingDistanceM: int | None = None
    remainingTimeSec: int | None = None
    movedDistanceM: int | None = None

    def to_wire(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def empty(self) -> bool:
        return not self.to_wire()


def carrot_maneuver(turn_type: int) -> str:
    if turn_type == CARROT_UTURN_TYPE:
        return "uturn"
    if turn_type in CARROT_ROUNDABOUT_TYPES:
        return "roundabout"
    if turn_type in CARROT_LEFT_TYPES:
        return "left"
    if turn_type in CARROT_RIGHT_TYPES:
        return "right"
    return "straight"


def nav_instruction_maneuver(maneuver_type: str, modifier: str) -> str:
    modifier, maneuver_type = modifier.lower(), maneuver_type.lower()
    if "uturn" in modifier:
        return "uturn"
    if maneuver_type in ("roundabout", "rotary", "exit roundabout", "exit rotary"):
        return "roundabout"
    if "left" in modifier:
        return "left"
    if "right" in modifier:
        return "right"
    return "straight"


def nav_instruction_speed_limit_kph(value: float) -> int | None:
    """navInstruction says m/s, but carrot's integrations send km/h; ported from carrotpilot
    cluster_route_replay._speed_limit_kph_from_nav_instruction."""
    if not math.isfinite(value) or value <= 0.1:
        return None
    rounded = int(round(value))
    kph_like = value >= 45.0 or (value >= 30.0 and abs(value - rounded) < 0.05 and rounded % 5 == 0)
    return rounded if kph_like else int(round(value * 3.6))


def _positive_int(message: Any, field: str, maximum: int) -> int | None:
    value = float(getattr(message, field, 0))
    return round(value) if math.isfinite(value) and 0 < value <= maximum else None


def _label(message: Any, field: str) -> str | None:
    return str(getattr(message, field, "")).strip()[:160] or None


def _from_carrot_navi(navi: Any) -> Nav:
    guidance = navi.guidanceCurrent
    turn = guidance.meta.present and guidance.distanceM > 0
    speed = navi.speed
    limit = int(speed.roadLimitKph) if speed.meta.present and speed.roadLimitValid and speed.roadLimitKph > 0 else None
    route = getattr(navi, "route", None)
    status = getattr(navi, "navigationStatus", None)
    has_route = route is not None and route.meta.present and (
        status is None or (status.routePresent and not status.offRoute)
    )
    return Nav(
        maneuver=carrot_maneuver(int(guidance.turnType)) if turn else None,
        distance=float(guidance.distanceM) if turn else None,
        speedLimit=limit,
        roadName=(_label(guidance, "roadName") or _label(guidance, "mainText")) if turn else None,
        remainingDistanceM=_positive_int(route, "remainingDistanceM", 2_000_000) if has_route else None,
        remainingTimeSec=_positive_int(route, "remainingTimeSec", 604_800) if has_route else None,
        movedDistanceM=_positive_int(route, "movedDistanceM", 2_000_000) if has_route else None,
    )


def _from_nav_instruction(instr: Any) -> Nav:
    distance = float(instr.maneuverDistance)
    turn = math.isfinite(distance) and distance > 0
    return Nav(
        maneuver=nav_instruction_maneuver(str(instr.maneuverType), str(instr.maneuverModifier)) if turn else None,
        distance=round(distance, 1) if turn else None,
        speedLimit=nav_instruction_speed_limit_kph(float(instr.speedLimit)),
        roadName=_label(instr, "maneuverPrimaryText") if turn else None,
        remainingDistanceM=_positive_int(instr, "distanceRemaining", 2_000_000),
        remainingTimeSec=_positive_int(instr, "timeRemaining", 604_800),
    )


def build_nav(carrot_navi: Any, nav_instruction: Any, car_speed_limit: float) -> Nav | None:
    """carrotNavi first, then navInstruction, each filling only what the one before is missing (the turn
    and the limit separately); carState.speedLimit (km/h, Hyundai HDA) fills a still missing limit.
    None when nothing is known."""
    nav = Nav()
    if carrot_navi is not None and carrot_navi.connected:
        nav = _from_carrot_navi(carrot_navi)
    if nav_instruction is not None and (nav.maneuver is None or nav.speedLimit is None):
        fallback = _from_nav_instruction(nav_instruction)
        if nav.maneuver is None:
            nav = replace(nav, maneuver=fallback.maneuver, distance=fallback.distance, roadName=fallback.roadName)
        if nav.speedLimit is None:
            nav = replace(nav, speedLimit=fallback.speedLimit)
        if carrot_navi is None or not carrot_navi.connected:
            nav = replace(nav, remainingDistanceM=fallback.remainingDistanceM, remainingTimeSec=fallback.remainingTimeSec)
    if nav.speedLimit is None and car_speed_limit > 0:
        nav = replace(nav, speedLimit=int(round(car_speed_limit)))
    return None if nav.empty() else nav
