"""Carrot intro driving-control presets.

This module is the ONLY place the preset values live. The browser sends a
preset name; the server decides what that means.

Why not let the client write them?
  There is no bulk param write API, so the client would have to call
  POST /api/param_set once per param. A failure partway through leaves the
  vehicle control settings half-applied — the browser would have set, say,
  HyundaiCameraSCC but not SpeedFromPCM. These are driving control params;
  a partial state is not acceptable. Applying them here keeps it one request.

Preset table (confirmed 2026-07-17):

                        HyundaiCameraSCC  SpeedFromPCM  EnableCornerRadar  AutoCruiseControl
  radar_long   (ADAS)          1               0               1                  1
  camera_long  (camera)        1               0               0                  1
  stock        (stock SCC)     0               2               0                  0

  DriverMonitoringMode / EnableRadarTracks are 0 for all three; AutoEngage is 2 for all three.

EnableCornerRadar is the ONLY axis separating radar_long from camera_long.
Changing it makes the two presets identical — do not "tidy" it away.

The generic presets leave CanfdHDA2 to the HDA step. The Ioniq 9 ADAS
preset includes HDA2 because that platform uses HDA II with LFA2.
"""
from __future__ import annotations

from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_PRESETS, IONIQ9, IONIQ9_PLATFORM, VEHICLE_DEFAULTS

# Param -> value. Keys must exist in selfdrive/carrot_settings.json so the
# clamp in services.params can validate them.
PRESETS: dict[str, dict[str, int]] = {
  "radar_long": {
    "HyundaiCameraSCC": 1,   # 1: long-con vehicle (interface.py forces OP long)
    "SpeedFromPCM": 0,       # 0: curve/camera decel + long
    "DriverMonitoringMode": 0,          # driver monitoring stays ON
    "EnableRadarTracks": 0,  # 0: use SCC radar
    "EnableCornerRadar": 1,  # harness is on ADAS/radar, so corner radar is reachable
    "AutoCruiseControl": 1,
    "AutoEngage": 2,         # 2: steering ON + cruise standby
  },
  "camera_long": {
    "HyundaiCameraSCC": 1,
    "SpeedFromPCM": 0,
    "DriverMonitoringMode": 0,
    "EnableRadarTracks": 0,
    "EnableCornerRadar": 0,  # harness is on the camera only
    "AutoCruiseControl": 1,
    "AutoEngage": 2,
  },
  "stock": {
    "HyundaiCameraSCC": 0,   # 0: no CAMERA_SCC flag -> stock SCC keeps longitudinal
    "SpeedFromPCM": 2,       # 2: curve/camera decel only (button spam)
    "DriverMonitoringMode": 0,
    "EnableRadarTracks": 0,
    "EnableCornerRadar": 0,
    "AutoCruiseControl": 0,
    "AutoEngage": 2,
  },
}

PRESET_NAMES = tuple(PRESETS.keys())

# Ioniq 9 on the ADAS harness sees SCC_CONTROL on the camera bus. Mode 1
# reads it there and uses openpilot longitudinal control. Keep the standard
# SCC lead source and leave corner radar and automatic engagement independent.
IONIQ9_ADAS_PRESET = "ioniq9_adas"
IONIQ9_ADAS = {
  "HyundaiCameraSCC": 1,
  **VEHICLE_DEFAULTS[IONIQ9_PLATFORM],
  "EnableRadarTracks": 0,
}

# Set separately for other Hyundai/Kia/Genesis vehicles.
HDA_PARAM = "CanfdHDA2"


def get_preset(name: str) -> dict[str, int] | None:
  """Return a copy of the preset, or None when the name is unknown."""
  key = str(name or "").strip()
  values = IONIQ9_ADAS if key == IONIQ9_ADAS_PRESET else PRESETS.get(key)
  return dict(values) if values else None


def resolve_connection_preset(
  car: str | None, name: object, *, allow_stock: bool = False,
) -> tuple[str, dict[str, int]] | None:
  """Resolve an offered connection to its vehicle-specific values."""
  if not isinstance(name, str) or (name not in CONNECTION_PRESETS and not (allow_stock and name == "stock")):
    return None
  resolved = IONIQ9_ADAS_PRESET if car == IONIQ9 and name == "radar_long" else name
  values = get_preset(resolved)
  return (resolved, values) if values is not None else None
