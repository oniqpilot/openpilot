"""Display-only model selection from the detected CarParams fingerprint."""
from __future__ import annotations

from collections.abc import Sequence

# Explicit families avoid matching unrelated names (for example IONIQ 6).
EGO_MODEL_FINGERPRINTS = {
    "HYUNDAI_IONIQ_5": "ioniq5",
    "HYUNDAI_IONIQ_5_PE": "ioniq5",
    "HYUNDAI_IONIQ_5_N": "ioniq5",
    "HYUNDAI_IONIQ_9": "ev9",  # no ioniq9 model yet; ev9 is the closest body
    "HYUNDAI_STARIA_4TH_GEN": "staria",
    "HYUNDAI_STARIA_EV": "staria",
    "HYUNDAI_TUCSON_4TH_GEN": "tucson",
    "KIA_CARNIVAL_4TH_GEN": "carnival",
    "KIA_EV9": "ev9",
    "KIA_SPORTAGE_5TH_GEN": "sportage",
}


def ego_model_name(car_fingerprint: str) -> str:
    return EGO_MODEL_FINGERPRINTS.get(car_fingerprint, "ev6")


VEHICLE_SHAPE_MODEL = "model"  # legacy path: the ego / cybertruck model
VEHICLE_SHAPE_MARKER = "marker"
VEHICLE_SHAPE_BOX = "box"
VEHICLE_SHAPE_CAR_MODEL = "car_model"  # generic car model for lead and side vehicles

CAR_MODEL_LIMIT = 6

# Detections carry no object class today. A future reality view adds classes
# (truck, bike, pedestrian) here, mapped to a model file stem.
OTHER_VEHICLE_MODEL_BY_CLASS: dict[str, str] = {}


def other_vehicle_model_name(object_class: str | None = None) -> str:
    return OTHER_VEHICLE_MODEL_BY_CLASS.get(object_class or "", "generic_car")


def _legacy_vehicle_shape(source: str, primary: bool, cut_in: bool, has_legacy_model: bool) -> str:
    source_marker = source.startswith("modelV2") or source in ("radarState", "radarPoint", "cornerRadar")
    if has_legacy_model and not source_marker and (not source or primary or cut_in):
        return VEHICLE_SHAPE_MODEL
    if source and (source_marker or (not primary and not cut_in)):
        return VEHICLE_SHAPE_MARKER
    return VEHICLE_SHAPE_BOX


def vehicle_shape(source: str, primary: bool, cut_in: bool, mode: int, has_legacy_model: bool = True) -> str:
    if mode == 1 and source:
        return VEHICLE_SHAPE_CAR_MODEL
    return _legacy_vehicle_shape(source, primary, cut_in, has_legacy_model)


def plan_vehicle_shapes(
    vehicles: Sequence[object], mode: int, has_legacy_model: bool = True, limit: int = CAR_MODEL_LIMIT
) -> tuple[str, ...]:
    shapes = [vehicle_shape(v.source, v.primary, v.cut_in, mode, has_legacy_model) for v in vehicles]
    wanted = [i for i, shape in enumerate(shapes) if shape == VEHICLE_SHAPE_CAR_MODEL]
    if len(wanted) <= limit:
        return tuple(shapes)

    def rank(i: int) -> tuple[bool, bool, float]:
        v = vehicles[i]
        distance = v.longitudinal_m if v.longitudinal_m is not None else v.center.y
        return (not v.primary, not v.cut_in, abs(distance))  # rear corner radar tracks are negative

    for i in sorted(wanted, key=rank)[limit:]:
        v = vehicles[i]
        shapes[i] = _legacy_vehicle_shape(v.source, v.primary, v.cut_in, has_legacy_model)
    return tuple(shapes)
