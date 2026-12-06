"""Carrot intro HTTP routes.

  GET  /api/intro/state          is the intro due? (also exposed via bootstrap)
  POST /api/intro/complete       record completion
  POST /api/intro/apply_preset   apply driving settings and save the selected car
  POST /api/intro/reset          clear the flag (debug / "show intro again")

Everything else the intro needs already exists:
  GET  /api/cars                 features/cars.py
  POST /api/web_settings         features/web_settings.py (language)
  POST /api/params_restore       features/params.py      (backup restore)
  POST /api/reboot               features/system.py
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from aiohttp import web

from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_PRESETS, selectable

from ...services.param_changes import append_param_change
from ...services.params import HAS_PARAMS, Params, put_typed
from ...services.settings import get_settings_cached
from ..params import _car_selection_error
from .presets import HDA_PARAM, resolve_connection_preset
from .state import (
  REASON_FINISHED,
  intro_bootstrap,
  mark_completed,
  read_intro_state,
)


def _apply_selection(request: web.Request, params: Any, values: dict[str, int], car: str | None) -> str | None:
  _, _, settings, _ = get_settings_cached()
  for key, value in values.items():
    setting = settings.get(key)
    if setting is None or not setting["min"] <= value <= setting["max"]:
      raise ValueError(f"Invalid preset value for {key}")

  # Write the car last. It is the marker the next page load uses to decide
  # whether to prompt for setup. Verify each native write, including rollback.
  changes: dict[str, int | str] = dict(values)
  if car is not None:
    changes["CarSelected3"] = car
  previous = {}
  for key in changes:
    value = params.get(key)
    if value is None or value == "":
      # Native Params returns None for a zero-byte value as well as a missing key.
      try:
        if Path(params.get_param_path(key)).stat().st_size:
          raise ValueError(f"Cannot snapshot {key}")
      except FileNotFoundError:
        pass
      value = None
    previous[key] = value
  if car is not None and (error := _car_selection_error(request)):
    return error

  attempted = []
  try:
    for key, value in changes.items():
      attempted.append(key)
      put_typed(params, key, value, settings.get(key))
      if params.get(key) != value:
        raise OSError(f"Could not save {key}")
  except Exception as exc:
    rollback_failed = []
    for key in reversed(attempted):
      value = previous[key]
      try:
        if params.get(key) != value:
          if value is None:
            params.remove(key)
          else:
            put_typed(params, key, value, settings.get(key))
          if params.get(key) != value:
            raise OSError(f"Could not restore {key}")
      except Exception:
        rollback_failed.append(key)
    if rollback_failed:
      raise OSError(f"{exc}; rollback failed: {', '.join(rollback_failed)}") from exc
    raise

  if car is not None and previous["CarSelected3"] != car:
    append_param_change("CarSelected3", previous["CarSelected3"], car)
  return None


async def api_state(_request: web.Request) -> web.Response:
  return web.json_response({"ok": True, **intro_bootstrap(), "state": read_intro_state()})


async def api_complete(request: web.Request) -> web.Response:
  try:
    body = await request.json()
  except Exception:
    body = {}
  reason = str((body or {}).get("reason") or REASON_FINISHED)
  return web.json_response({"ok": True, "state": mark_completed(reason)})


async def api_reset(_request: web.Request) -> web.Response:
  """Clear the flag so the intro runs again. Used by the settings entry point
  and while developing — without it a device can only ever see the intro once."""
  from .state import CARROT_INTRO_STATE_PATH
  import os

  try:
    if os.path.exists(CARROT_INTRO_STATE_PATH):
      os.remove(CARROT_INTRO_STATE_PATH)
  except Exception as exc:
    return web.json_response({"ok": False, "error": str(exc)}, status=500)
  return web.json_response({"ok": True, **intro_bootstrap()})


async def api_apply_preset(request: web.Request) -> web.Response:
  if not HAS_PARAMS:
    return web.json_response({"ok": False, "error": "Params not available"}, status=500)

  try:
    body = await request.json()
  except Exception:
    return web.json_response({"ok": False, "error": "invalid json"}, status=400)

  if not isinstance(body, dict):
    return web.json_response({"ok": False, "error": "invalid json"}, status=400)
  requested = str(body.get("preset") or "").strip()
  has_car = "car" in body
  try:
    car = body.get("car")
    if has_car and (not isinstance(car, str) or not selectable(car)):
      return web.json_response({"ok": False, "error": "지원하는 차량 목록에서 차량을 선택하세요."}, status=400)
    params = Params()
    selection = resolve_connection_preset(car if has_car else params.get("CarSelected3"), requested, allow_stock=not has_car)
    if selection is None:
      message = "카메라 연결은 준비 중입니다." if requested == "camera_long" else "지원하는 연결 방식을 선택하세요."
      return web.json_response({"ok": False, "error": message, "known": sorted(CONNECTION_PRESETS)}, status=400)

    preset, values = selection
    hda = body.get("hda")
    if hda is not None and HDA_PARAM not in values:
      if not has_car or car.split(" ", 1)[0] not in ("Hyundai", "Kia", "Genesis") or type(hda) is not int or hda not in (0, 1):
        return web.json_response({"ok": False, "error": "지원하는 주행 보조 세대를 선택하세요."}, status=400)
      values[HDA_PARAM] = hda

    # Keep the transaction on the event loop alongside the other web Param
    # writers so another request cannot interleave with this snapshot/rollback.
    error = _apply_selection(request, params, values, car if has_car else None)
    if error:
      return web.json_response({"ok": False, "error": error}, status=409)
  except Exception as exc:
    return web.json_response({"ok": False, "error": str(exc)}, status=500)
  return web.json_response({"ok": True, "preset": preset, "applied": values, "failed": {}})


def register(app: web.Application) -> None:
  app.router.add_get("/api/intro/state", api_state)
  app.router.add_post("/api/intro/complete", api_complete)
  app.router.add_post("/api/intro/reset", api_reset)
  app.router.add_post("/api/intro/apply_preset", api_apply_preset)
