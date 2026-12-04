"""Fleet "popular setting values" are disabled in this fork.

CarrotPilot uploaded a settings snapshot with the device id to a third-party
server to build them. Nothing is uploaded or downloaded now; the settings API
keeps its shape and returns an empty result.
"""
from __future__ import annotations

from typing import Any

from .params import HAS_PARAMS, Params


def read_popular_values_memory() -> dict[str, Any]:
  car_key = ""
  if HAS_PARAMS:
    car_key = str(Params().get("CarSelected3") or "")
  return {
    "ok": True,
    "source": "disabled",
    "updated_at": 0,
    "fetched_at": 0,
    "car_key_type": "CarSelected3",
    "car_key": car_key,
    "settings_hash": "",
    "popular_values": {},
  }


def get_popular_value_detail(_name: str) -> dict[str, Any]:
  return {"top_values": []}
