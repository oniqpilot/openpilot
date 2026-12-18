"""Pure decoders for the legacy-id (Ioniq 9) stock-navi frames, ported from the 12.16 release.

Source: oniqpilot b5f3039cd opendbc_repo/opendbc/car/hyundai/carstate.py (cited per function as 12.16 :line). The
bodies are the 12.16 code with `self`/`CarState.` removed; values and branches are unchanged. Only the legacy
0x4B9/0x4BA/0x4BE path is here: the wrapped (PV5/EV4 0x09x), 0x4B5/0x4B8/0x4DE (GV80) and 0x2A3 TBT branches belong to
other cars and never appear on the Ioniq 9 (factory-navi report, section 2a).
"""
import math

from opendbc.car.common.conversions import Conversions as CV

# 12.16 :40-44, :88-97
VEHICLE_NAVI_MAX_EVENT_DISTANCE = 2500.0
VEHICLE_NAVI_PASSED_EVENT_DISTANCE = 30.0
VEHICLE_NAVI_MAX_EVENTS = 32
VEHICLE_NAVI_CAMERA_KINDS = (0, 1, 2)
VEHICLE_NAVI_CONTROLLED_ACCESS_LINK_CLASSES = (1, 2, 3)  # Freeway, IC, JC
VEHICLE_NAVI_CONTROLLED_ACCESS_ROAD_CLASSES = (1, 2)  # Freeway, arterial/city freeway
VEHICLE_NAVI_GV80_BUMP_RECONFIRM_DELTA = 20.0
VEHICLE_NAVI_MAX_CURVES = 64
VEHICLE_NAVI_CURVE_MAX_DISTANCE = 8190.0  # 13-bit offset; 8191 is the invalid sentinel
VEHICLE_NAVI_CURVE_RADIUS_SCALE = 4.4  # Empirical Hyundai/Kia CAN-FD scale: R ~= 4.4 * |v0 - 511| m
VEHICLE_NAVI_CURVE_DISTANCE_FACTOR = 2.0
VEHICLE_NAVI_CURVE_SHORT_SPOT_MAX_DISTANCE = 10.0
VEHICLE_NAVI_CURVE_SHORT_SPOT_MAX_SPEED = 60.0
VEHICLE_NAVI_CURVE_TARGET_LAT_ACCEL = 1.9
VEHICLE_NAVI_CURVE_ALLOWED_LINK_CLASSES = (1, 2)  # Freeway and IC/JC ramp only
VEHICLE_NAVI_HDA_TIMEOUT_NS = 2_000_000_000
# Carrot a8506841a carstate.py:168. 12.16 used VEHICLE_NAVI_ROUTE_TIMEOUT_NS (2 s) here, which dropped the route
# state 2 s after every sparse 0x4B9 frame (~0.3 Hz, refreshed about every 300 s); Carrot fixed it to 600 s.
VEHICLE_NAVI_CURVE_SEGMENT_TIMEOUT_NS = 600_000_000_000


def decode_segment(values):
  """12.16 :1745-1751 _decode_vehicle_navi_segment."""
  raw = sum(int(values.get(f"BYTE_{i + 1}", 0)) << (i * 8) for i in range(8))
  return {
    "offset": raw & 0x1fff,
    "path_index": (raw >> 13) & 0x3f,
    "calculated_route": (raw >> 22) & 0x3,
    "functional_road_class": (raw >> 24) & 0x7,
  }


def is_padding(values) -> bool:
  """Carrot a8506841a carstate.py:2975-2978: an all-FF 0x4B9 neither invalidates the route nor renews its timeout."""
  return all(int(values.get(f"BYTE_{i + 1}", 0)) == 0xff for i in range(8))


def decode_profile(values):
  """12.16 :1759-1768 _decode_vehicle_navi_profile (0x4BE PROLONG)."""
  return {
    "value": int(values.get("PROLONG_VALUE", 0xffffffff)),
    "offset": int(values.get("PROLONG_OFFSET", 8191)),
    "counter": int(values.get("PROLONG_CYCLIC_COUNTER", 0)),
    "update": int(values.get("PROLONG_UPDATE", 0)),
    "path_index": int(values.get("PROLONG_PATH_INDEX", 0)),
    "profile_type": int(values.get("PROLONG_PROFILE_TYPE", 31)),
  }


def classify_profile(profile):
  """12.16 :1785-1810 _classify_vehicle_navi_profile -> (type, speed kph, kind) or None."""
  if profile["profile_type"] != 16:
    return None

  value = profile["value"]
  if 0 < value <= 0x1ff:
    kind = value & 0xf
    speed_code = value >> 4
    if kind == 7 and profile["offset"] == 0 and 1 < speed_code <= 31:
      return "speed_limit_zone", (speed_code - 1) * 5, kind

  if not 0 < profile["offset"] <= VEHICLE_NAVI_MAX_EVENT_DISTANCE:
    return None
  if value == 6:
    return "bump", 0, 6
  if value == 9:
    return "school_zone", 30, 9

  if not 0 < value <= 0x1ff:
    return None
  kind = value & 0xf
  speed_code = value >> 4
  if kind not in VEHICLE_NAVI_CAMERA_KINDS or not 1 < speed_code <= 31:
    return None
  return "camera", (speed_code - 1) * 5, kind


def decode_curvature(value):
  """12.16 :1183-1190 _decode_hyundai_navi_curvature: PROSHORT ptype=1 10-bit radius code, R ~= 4.4 * |v0 - 511| m
  (+left / -right)."""
  value = int(value)
  if not 0 <= value < 1023 or value == 511:
    return None
  coded = value - 511
  radius = abs(coded) * VEHICLE_NAVI_CURVE_RADIUS_SCALE
  return (1.0 / radius) if coded > 0 else (-1.0 / radius)


def decode_curve(values):
  """12.16 :1193-1211 _decode_vehicle_navi_curve (0x4BA PROSHORT)."""
  if int(values.get("PROSHORT_PROFILE_TYPE", 0)) != 1:
    return None
  offset = int(values.get("PROSHORT_OFFSET", 8191))
  path_index = int(values.get("PROSHORT_PATH_INDEX", 63))
  distance = int(values.get("PROSHORT_DISTANCE", 1023))
  raw_curvature = int(values.get("PROSHORT_VALUE_0", 1023))
  if not 0 <= offset <= VEHICLE_NAVI_CURVE_MAX_DISTANCE or path_index in (0, 63):
    return None
  curvature = decode_curvature(raw_curvature)
  if curvature is None:
    return None
  return {
    "offset": offset,
    "path_index": path_index,
    "span": distance * VEHICLE_NAVI_CURVE_DISTANCE_FACTOR if 0 <= distance < 1023 else 0.0,
    "curvature": curvature,
    "raw_curvature": raw_curvature,
  }


def curve_reference_speed(curvature):
  """12.16 :1214-1217 _vehicle_navi_curve_reference_speed, kph."""
  if abs(curvature) < 1e-7:
    return 250.0
  return min(250.0, max(5.0, math.sqrt(VEHICLE_NAVI_CURVE_TARGET_LAT_ACCEL / abs(curvature)) * CV.MS_TO_KPH))


def add_curve(target_list, curve, total_distance, *, is_ramp=False):
  """12.16 :1219-1238 _add_vehicle_navi_curve (self.totalDistance passed in)."""
  target = total_distance + curve["offset"]
  reference_speed = curve_reference_speed(curve["curvature"])
  # Ignore isolated sub-10 m turn-node discontinuities on main road, while keeping dense 10 m (dist=5) ramp samples on 0x098.
  short_spot = not is_ramp and 0.0 < curve["span"] < VEHICLE_NAVI_CURVE_SHORT_SPOT_MAX_DISTANCE
  if short_spot and reference_speed <= VEHICLE_NAVI_CURVE_SHORT_SPOT_MAX_SPEED:
    return
  nearest = min(target_list, key=lambda item: abs(item["target"] - target), default=None)
  if nearest is not None and abs(nearest["target"] - target) <= 2.0:
    nearest.update(target=target, span=curve["span"], curvature=curve["curvature"], speed=reference_speed)
  else:
    target_list.append({
      "target": target,
      "span": curve["span"],
      "curvature": curve["curvature"],
      "speed": reference_speed,
    })
  target_list.sort(key=lambda item: item["target"])
  del target_list[VEHICLE_NAVI_MAX_CURVES:]


def add_event(events, event_type, speed, kind, offset, total_distance, path_index):
  """12.16 :1846-1863 _add_vehicle_navi_event (self.totalDistance passed in). Each event also keeps the 0x4BE path
  it was announced on, which 12.16 read only to gate control (route-gated modes, :1770-1783). The list is re-sorted
  after an update too (12.16 sorted only on insert), so a moved event cannot leave a farther one first."""
  target = total_distance + offset
  for event in events:
    if event["type"] == event_type and event["speed"] == speed and event["kind"] == kind and abs(event["target"] - target) < 20:
      event["target"] = target
      event["path_index"] = path_index
      if event_type == "bump":
        prev_min = event.get("min_offset", offset)
        if offset < prev_min - VEHICLE_NAVI_GV80_BUMP_RECONFIRM_DELTA:
          event["reconfirmed"] = True
        event["min_offset"] = min(prev_min, offset)
      break
  else:
    new_event = {"type": event_type, "speed": speed, "kind": kind, "target": target, "path_index": path_index}
    if event_type == "bump":
      new_event["min_offset"] = offset
    events.append(new_event)
  events.sort(key=lambda event: event["target"])
  del events[VEHICLE_NAVI_MAX_EVENTS:]
