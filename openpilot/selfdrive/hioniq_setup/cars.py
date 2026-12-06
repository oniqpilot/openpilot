"""The selectable cars, read the way the carrot web reads them (selfdrive/carrot/server/features/cars.py): the
SupportedCars* params the manager writes each boot from this fork's opendbc, grouped by the name's first word.

Names are never reshaped: CarSelected3 must equal the doc name exactly, so the phone writes back what it was given.
A name the car code cannot resolve to a platform is dropped, since selecting it would leave card without a car.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

IONIQ9 = "Hyundai Ioniq 9"
# Add one exact car_docs name here, plus a selection test row, to offer another model.
SELECTABLE_CARS = frozenset({
  IONIQ9,
})
IONIQ9_PLATFORM = "HYUNDAI_IONIQ_9"
# Car selection initializes HDA generation and speed source. The connection
# preset owns SCC mode and radar tracks and can override the vehicle baseline.
VEHICLE_DEFAULTS = {IONIQ9_PLATFORM: {"CanfdHDA2": 1, "SpeedFromPCM": 0}}

# Add "camera_long" here when camera-harness setup is ready.
CONNECTION_PRESETS = frozenset({"radar_long"})
CONNECTION_METHOD_PARAM = "Ioniq9ConnectionMethod"
UNKNOWN_CONNECTION_METHOD = "unknown"


def connection_method_for_preset(preset: str) -> str | None:
  return {"ioniq9_adas": "adas", "radar_long": "adas", "stock": "stock"}.get(preset)


def connection_method_available(params: Any) -> bool:
  # Native key tables can lag source files until the device is restarted.
  check_key = getattr(params, "check_key", None)
  if check_key is None:
    return True
  from openpilot.common.params import UnknownKeyName
  try:
    check_key(CONNECTION_METHOD_PARAM)
  except UnknownKeyName:
    return False
  return True


def connection_method(params: Any) -> str | None:
  if params.get("CarSelected3") != IONIQ9:
    return None
  saved = params.get(CONNECTION_METHOD_PARAM) if connection_method_available(params) else None
  # Missing records belong to installations predating method tracking. Backup
  # restore writes UNKNOWN_CONNECTION_METHOD when the source omits the method.
  if saved in (None, ""):
    return "adas"
  return saved if saved in ("adas", "stock") else None


SUPPORTED_CARS_KEYS = (
  "SupportedCars", "SupportedCars_gm", "SupportedCars_toyota", "SupportedCars_mazda",
  "SupportedCars_ford", "SupportedCars_vw", "SupportedCars_tesla",
)


def vehicle_defaults(name: str) -> dict[str, int]:
  if name not in SELECTABLE_CARS:
    return {}
  from opendbc.car.selected_car import get_selected_car_platform
  return VEHICLE_DEFAULTS.get(get_selected_car_platform(name), {}).copy()


def resolves(name: str) -> bool:
  from opendbc.car.selected_car import get_selected_car_platform
  return get_selected_car_platform(name) is not None


def selectable(name: str) -> bool:
  """Picker policy only. Saved identities continue through the full resolver."""
  return name in SELECTABLE_CARS and resolves(name)


def load_cars(params: Any, can_select: Callable[[str], bool] = selectable) -> dict[str, list[str]]:
  names: set[str] = set()
  for key in SUPPORTED_CARS_KEYS:
    for line in (params.get(key) or "").splitlines():
      line = line.strip()
      if " " in line:
        names.add(line)
  makers: dict[str, list[str]] = {}
  for name in sorted(n for n in names if can_select(n)):
    makers.setdefault(name.split(" ", 1)[0], []).append(name)
  return dict(sorted(makers.items()))


def cached(params: Any, can_select: Callable[[str], bool] = selectable) -> Callable[[], dict[str, list[str]]]:
  """The list is fixed for a boot, so it is read once, at the first request that needs it."""
  box: list[dict[str, list[str]]] = []

  def provider() -> dict[str, list[str]]:
    if not box:
      box.append(load_cars(params, can_select))
    return box[0]
  return provider
