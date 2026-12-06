import asyncio
import json
import logging
import math
import os
import time

from aiohttp import web

from openpilot.selfdrive.hioniq_setup.cars import SELECTABLE_CARS, resolves

from ..config import PARAMS_BACKUP_PATH
from ..services.param_changes import (
  append_param_change,
  count_changes_since,
  observe_param_values,
  param_fingerprint,
  read_fingerprint_baseline,
  read_param_changes,
  verify_param_changes,
  write_fingerprint_baseline,
)
from ..services.params import (
  DEVICE_ONLY_PARAMS,
  HAS_PARAMS,
  INTERNAL_SESSION_PARAMS,
  ParamKeyType,
  Params,
  build_params_qr_payload,
  clamp_numeric,
  ensure_qr_dependency,
  get_param_values,
  get_qr_dependency_status,
  parse_params_qr_payload,
  preview_param_restore_values,
  read_param_backup_values,
  restore_param_values_validated,
  restore_param_values_from_backup,
  secret_param_names,
  set_param_value,
)
from ..services.settings import get_settings_cached
from .system import is_drive_engaged


def init_car_selection_vehicle_state(app: web.Application) -> None:
  try:
    from openpilot.cereal import messaging
    app["car_selection_vehicle_state"] = messaging.SubMaster(["pandaStates", "carState", "selfdriveState", "controlsState"])
  except Exception:
    app["car_selection_vehicle_state"] = None


def _car_selection_error(request: web.Request) -> str | None:
  # This subscriber is server-only: the console's compact broker omits carState.
  # Requests poll it on the event-loop thread, so SubMaster is never concurrent.
  waiting = "차량 상태를 확인 중입니다. 잠시 후 다시 시도하세요."
  moving = "차량이 이동 중으로 인식됩니다. 정차 후 다시 시도하세요."
  try:
    from openpilot.common.vehicle_parked import car_is_unrecognized, car_state_park_status, unrecognized_speed_allows_access
    from openpilot.selfdrive.hioniq.parked_update import ignition_status

    params = Params()
    sm = request.app.get("car_selection_vehicle_state")
    if sm is None:
      return waiting
    sm.update(0)
    ignition = ignition_status(sm)
    if ignition is None:
      return waiting
    if ignition:
      return "시동이 켜져 있습니다. 시동을 끈 후 다시 시도하세요."
    if not params.get_bool("IsOffroad") or params.get_bool("IsOnroad"):
      return "주행 모드가 끝난 후 다시 시도하세요."

    now = time.monotonic_ns()
    for name in ("selfdriveState", "controlsState"):
      stamp = sm.logMonoTime[name]
      if stamp and 0 <= now - stamp <= 1_500_000_000 and sm.valid[name] and sm[name].enabled:
        return "주행 보조가 활성화되어 있습니다. 주행 보조를 끈 후 다시 시도하세요."

    if car_is_unrecognized(params):
      # MOCK has no gear signal and publishes GPS speed.
      if not unrecognized_speed_allows_access(sm, now):
        return moving
    elif car_state_park_status(sm) is False:
      speed = sm["carState"].vEgo
      if not sm.valid["carState"] or not math.isfinite(speed):
        return waiting
      if speed > 0:
        return moving
      return "기어를 주차(P)에 놓은 후 다시 시도하세요."
  except Exception:
    return waiting
  return None


async def api_params_bulk(request: web.Request) -> web.Response:
  names = request.query.get("names", "")
  if not names:
    return web.json_response({"ok": False, "error": "missing names"}, status=400)

  req_names = [n for n in names.split(",") if n]
  try:
    _, _, by_name, _ = get_settings_cached()
  except Exception:
    by_name = {}

  values = get_param_values(
    [n for n in req_names if n != "DeviceType"],
    {n: by_name.get(n, {}).get("default", 0) for n in req_names},
  )
  if "DeviceType" in req_names:
    try:
      from openpilot.system.hardware import HARDWARE
      values["DeviceType"] = HARDWARE.get_device_type()
    except Exception:
      values["DeviceType"] = "unknown"
  for n in req_names:
    if n not in values:
      try:
        values[n] = by_name.get(n, {}).get("default", 0)
      except Exception:
        values[n] = 0

  # Picks up values the driving code changed behind our back, so the history
  # can explain them. Restricted to catalog settings, so synthetic keys like
  # GitPullTime and hardware values like DeviceType -- which change on every
  # read -- never appear in the change history.
  observe_param_values(values, allowed=set(by_name))
  return web.json_response({"ok": True, "values": values})


async def api_param_set(request: web.Request) -> web.Response:
  try:
    body = await request.json()
  except Exception:
    return web.json_response({"ok": False, "error": "invalid json"}, status=400)

  name = body.get("name")
  value = body.get("value")
  source = body.get("source")

  if not name:
    return web.json_response({"ok": False, "error": "missing name"}, status=400)
  if name == "CarSelected3":
    try:
      selectable = isinstance(value, str) and value in SELECTABLE_CARS and resolves(value)
    except Exception:
      selectable = False
    if not selectable:
      return web.json_response({"ok": False, "error": "지원하는 차량 목록에서 차량을 선택하세요."}, status=400)
  if name in DEVICE_ONLY_PARAMS:
    return web.json_response({"ok": False, "error": f"{name} can only be changed on the device"}, status=403)
  if name in INTERNAL_SESSION_PARAMS:
    error = ("driver monitoring is controlled by the vehicle CANCEL gesture"
             if name == "DriverMonitoringSessionDisabled" else f"{name} is controlled internally")
    return web.json_response({"ok": False, "error": error}, status=403)

  # clamp using settings if numeric
  p = None
  try:
    _, _, by_name, _ = get_settings_cached()
    p = by_name.get(name)
  except Exception:
    pass

  # Read the old value before writing so the history can show what it replaced.
  previous = None
  try:
    previous = get_param_values([name], {name: (p or {}).get("default")}).get(name)
  except Exception:
    pass

  # If value numeric -> clamp
  try:
    if p is not None and isinstance(p.get("min"), (int, float)) and isinstance(p.get("max"), (int, float)):
      fv = float(value)
      fv = clamp_numeric(fv, p)
      # keep int if setting looks int-ish
      if isinstance(p.get("min"), int) and isinstance(p.get("max"), int) and isinstance(p.get("default"), int):
        value = int(round(fv))
      else:
        value = fv
  except Exception:
    pass

  # Resolve/catalog reads may import cold modules. Refresh the vehicle evidence
  # immediately before the synchronous identity write.
  if name == "CarSelected3" and (error := _car_selection_error(request)):
    try:
      from openpilot.common.swaglog import cloudlog
      cloudlog.warning("CarSelected3 write refused: %s", error)
    except Exception:
      logging.getLogger(__name__).warning("CarSelected3 write refused: %s", error, exc_info=True)
    return web.json_response({"ok": False, "error": error}, status=409)

  try:
    set_param_value(name, value, p)
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)

  # Changing settings while driving stays allowed on purpose; the history just
  # records that it happened. append_param_change never raises, so a log
  # problem cannot turn a successful write into a reported failure.
  if previous != value and name not in secret_param_names():  # the history is readable by every client
    append_param_change(
      name,
      previous,
      value,
      source=source,
      engaged=is_drive_engaged(request),
    )

  return web.json_response({"ok": True, "name": name, "value": value, "has_params": HAS_PARAMS})


async def api_param_changes(request: web.Request) -> web.Response:
  try:
    limit = int(request.query.get("limit", "50"))
  except Exception:
    limit = 50
  name = str(request.query.get("name", "")).strip()
  source = str(request.query.get("source", "")).strip()
  changes = await asyncio.to_thread(read_param_changes, max(0, min(limit, 500)), name, source)
  return web.json_response({"ok": True, "changes": changes})


async def api_param_changes_verify(request: web.Request) -> web.Response:
  """Re-walk the hash chain. Hashing is pointless if nothing ever checks it."""
  return web.json_response(await asyncio.to_thread(verify_param_changes))


async def api_param_fingerprint(request: web.Request) -> web.Response:
  """One short digest of every setting, plus how it compares to the saved
  reference, so the user does not have to remember or write the code down."""
  def build() -> dict:
    _data, _groups, by_name, _groups_list = get_settings_cached()
    values = get_param_values(
      list(by_name),
      {name: meta.get("default", 0) for name, meta in by_name.items()},
    )
    result = param_fingerprint(values)

    baseline = read_fingerprint_baseline()
    if baseline is None:
      # First look: adopt the current state as the reference so future visits
      # can say "changed since / unchanged" without the user setting it up.
      baseline = write_fingerprint_baseline(result["fingerprint"])
    result["baseline"] = baseline
    result["changed"] = result["fingerprint"] != baseline.get("fingerprint")
    result["changed_count"] = (
      count_changes_since(int(baseline.get("ts") or 0), allowed=set(by_name))
      if result["changed"] else 0
    )
    return {"ok": True, **result}

  try:
    return web.json_response(await asyncio.to_thread(build))
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_param_fingerprint_baseline(request: web.Request) -> web.Response:
  """Set the current settings as the reference to compare against from now on."""
  def build() -> dict:
    _data, _groups, by_name, _groups_list = get_settings_cached()
    values = get_param_values(
      list(by_name),
      {name: meta.get("default", 0) for name, meta in by_name.items()},
    )
    fingerprint = param_fingerprint(values)["fingerprint"]
    return {"ok": True, "baseline": write_fingerprint_baseline(fingerprint)}

  try:
    return web.json_response(await asyncio.to_thread(build))
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_download_params_backup(request: web.Request) -> web.Response:
  path = PARAMS_BACKUP_PATH
  if not os.path.exists(path):
    return web.json_response({"ok": False, "error": "file not found"}, status=404)

  try:
    values = await asyncio.to_thread(read_param_backup_values, path)
    return web.json_response(
      values,
      headers={
        "Content-Disposition": "attachment; filename=params_backup.json",
        "Cache-Control": "no-store",
      },
    )
  except FileNotFoundError:
    return web.json_response({"ok": False, "error": "file not found"}, status=404)
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_params_restore(request: web.Request) -> web.Response:
  if not HAS_PARAMS or ParamKeyType is None:
    return web.json_response({"ok": False, "error": "Params/ParamKeyType not available"}, status=500)

  try:
    reader = await request.multipart()
    part = await reader.next()
    if part is None or part.name != "file":
      return web.json_response({"ok": False, "error": "missing file field"}, status=400)

    data = await part.read(decode=False)
    text = data.decode("utf-8", errors="replace")
    j = json.loads(text)

    if not isinstance(j, dict):
      return web.json_response({"ok": False, "error": "bad json format (must be object)"}, status=400)

    values = j
    res = restore_param_values_from_backup(values)
    return web.json_response({"ok": True, "result": res})

  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_params_qr_backup(request: web.Request) -> web.Response:
  if not HAS_PARAMS or ParamKeyType is None:
    return web.json_response({"ok": False, "error": "Params/ParamKeyType not available"}, status=500)

  try:
    payload = build_params_qr_payload()
    return web.json_response({"ok": True, **payload}, headers={"Cache-Control": "no-store"})
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_params_qr_dependency(request: web.Request) -> web.Response:
  try:
    return web.json_response(get_qr_dependency_status())
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_params_qr_dependency_ensure(request: web.Request) -> web.Response:
  try:
    result = await asyncio.to_thread(ensure_qr_dependency)
    status = 200 if result.get("ok") else 500
    return web.json_response(result, status=status)
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_params_restore_preview(request: web.Request) -> web.Response:
  if not HAS_PARAMS or ParamKeyType is None:
    return web.json_response({"ok": False, "error": "Params/ParamKeyType not available"}, status=500)

  try:
    body = await request.json()
    payload = body.get("payload")
    values = body.get("values")
    selected_keys = body.get("keys")
    restore_values = parse_params_qr_payload(values if isinstance(values, dict) else payload)
    preview = preview_param_restore_values(
      restore_values,
      selected_keys if isinstance(selected_keys, list) else None,
    )
    return web.json_response({"ok": True, "preview": preview})
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=400)


async def api_params_restore_json(request: web.Request) -> web.Response:
  if not HAS_PARAMS or ParamKeyType is None:
    return web.json_response({"ok": False, "error": "Params/ParamKeyType not available"}, status=500)

  try:
    body = await request.json()
    payload = body.get("payload")
    values = body.get("values")
    selected_keys = body.get("keys")
    restore_values = parse_params_qr_payload(values if isinstance(values, dict) else payload)
    restored = restore_param_values_validated(
      restore_values,
      selected_keys if isinstance(selected_keys, list) else None,
    )
    return web.json_response({"ok": True, **restored})
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=400)


def register(app: web.Application) -> None:
  app.router.add_get("/api/params_bulk", api_params_bulk)
  app.router.add_post("/api/param_set", api_param_set)
  app.router.add_get("/api/param_changes", api_param_changes)
  app.router.add_get("/api/param_changes/verify", api_param_changes_verify)
  app.router.add_get("/api/param_fingerprint", api_param_fingerprint)
  app.router.add_post("/api/param_fingerprint/baseline", api_param_fingerprint_baseline)
  app.router.add_post("/api/params_restore", api_params_restore)
  app.router.add_get("/api/params_qr_dependency", api_params_qr_dependency)
  app.router.add_post("/api/params_qr_dependency/ensure", api_params_qr_dependency_ensure)
  app.router.add_get("/api/params_qr_backup", api_params_qr_backup)
  app.router.add_post("/api/params_restore_preview", api_params_restore_preview)
  app.router.add_post("/api/params_restore_json", api_params_restore_json)
  app.router.add_get("/download/params_backup.json", handle_download_params_backup)
