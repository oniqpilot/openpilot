"""Web status and one-use confirmations for a parked connection check."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import secrets
import time

from aiohttp import web

from ..services import link_check
from ..services.param_changes import append_param_change
from ..services.params import HAS_PARAMS, Params, set_param_value
from ..services.settings import get_settings_cached
from openpilot.selfdrive.hioniq_setup.cars import IONIQ9, connection_method

COOKIE = "ioniq_link_check_session"
CONFIRM_SECONDS = 60
RETRY_SECONDS = 600
MAX_CONFIRMATIONS = 128
STALE = "점검 결과나 차량 상태가 바뀌었습니다. 정차 후 다시 점검해 주세요."


@dataclass
class Confirmation:
  session: str
  result_id: str
  name: str
  expected_old: int
  expires: float
  outcome: tuple[dict, int] | None = None


CONFIRMATIONS = web.AppKey("link_check_confirmations", dict)


def _response(payload: dict, status: int = 200) -> web.Response:
  return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _fail(message: str = STALE, status: int = 409) -> web.Response:
  return _response({"ok": False, "error": message}, status)


def _fresh(result: dict) -> bool:
  captured = result.get("capturedAtUnixMs")
  expires = result.get("expiresAtUnixMs")
  now = time.time_ns() // 1_000_000
  return (type(captured) is int and type(expires) is int
          and captured <= now < expires <= captured + link_check.FRESH_MS
          and not link_check.superseded(result))


def _recommendation(result: dict, name: str, old: int) -> int | None:
  recommended = link_check.ADAS_SETTINGS.get(name)
  if recommended is None or old == recommended or not _fresh(result):
    return None
  capture, context, health = (result.get(key) for key in ("capture", "context", "health"))
  if not all(isinstance(value, dict) for value in (capture, context, health)):
    return None
  if (capture.get("motion") != "parked" or capture.get("ignition") != "on" or capture.get("started") is not True
      or context.get("recognition") != "recognized" or context.get("platform") != "HYUNDAI_IONIQ_9"
      or context.get("selectedConnection") != "adas" or health.get("status") != "healthy"
      or health.get("expectedSafetyMatches") is not True or health.get("heartbeatLost") is not False
      or health.get("busOffDelta") != [0, 0, 0]):
    return None
  settings = context.get("settings")
  if not isinstance(settings, dict) or any(type(settings.get(key)) is not int for key in link_check.ADAS_SETTINGS) or settings[name] != old:
    return None
  # Only the broker can attest that the proposed one-key topology is supported.
  findings = result.get("findings")
  if not isinstance(findings, list):
    return None
  if any(isinstance(finding, dict) and finding.get("action") == "apply"
         and finding.get("param") == name and type(finding.get("current")) is int and finding["current"] == old
         and type(finding.get("recommended")) is int and finding["recommended"] == recommended for finding in findings):
    return recommended
  return None


def _verified_setting(result_id: str, name: str, old: int) -> tuple | None:
  if not HAS_PARAMS:
    return None
  try:
    params = Params()
    result = link_check.read_result(params)
    if result is None or result.get("resultId") != result_id:
      return None
    value = _recommendation(result, name, old)
    if value is None or params.get("CarSelected3") != IONIQ9 or connection_method(params) != "adas":
      return None
    definition = get_settings_cached()[2].get(name)
    if definition is None or not definition["min"] <= value <= definition["max"]:
      return None
    snapshot = result["context"]["settings"]
    if any(params.get(key) != snapshot[key] for key in link_check.ADAS_SETTINGS):
      return None
    if not link_check.verify_apply(result_id, name, old):
      return None
    return params, value, definition
  except (KeyError, OSError, RuntimeError, ValueError):
    return None


async def api_state(request: web.Request) -> web.Response:
  state = await asyncio.to_thread(link_check.check_state)
  result = state.get("result") or link_check.read_result()
  current = bool(result and state.get("resultId") == result.get("resultId"))
  stale = bool(result and (not current or not _fresh(result) or state.get("stale") is True))
  eligible = state.get("eligible", []) if current and not stale else []
  return _response({
    "state": state.get("state", "unavailable"),
    "progress": state.get("progress", 0),
    "retryAfterMs": state.get("retryAfterMs", 0),
    "reason": state.get("reason"),
    "result": result,
    "stale": stale,
    "eligible": [name for name in eligible if name in link_check.ADAS_SETTINGS] if isinstance(eligible, list) else [],
  })


async def api_request(request: web.Request) -> web.Response:
  origin = request.headers.get("Origin")
  if (origin and origin != f"{request.scheme}://{request.host}") or request.headers.get("Sec-Fetch-Site") == "cross-site":
    return _fail("같은 웹 콘솔에서 점검을 요청해 주세요.", 403)
  if request.content_type != "application/json":
    return _fail("JSON 요청이 필요합니다.", 415)
  try:
    if not isinstance(await request.json(), dict):
      raise ValueError
  except ValueError:
    return _fail("점검 요청을 확인할 수 없습니다.", 400)
  state = await asyncio.to_thread(link_check.request_check)
  return _response({key: state[key] for key in ("ok", "state", "reason", "retryAfterMs") if key in state})


async def api_prepare(request: web.Request) -> web.Response:
  try:
    body = await request.json()
    result_id, name, old = body["resultId"], body["name"], body["expectedOld"]
    if not isinstance(result_id, str) or not 1 <= len(result_id) <= 80 or not isinstance(name, str) or type(old) is not int:
      raise ValueError
  except (ValueError, KeyError, TypeError):
    return _fail("권장값을 확인할 수 없습니다.", 400)

  with link_check.connection_settings_lock():
    verified = _verified_setting(result_id, name, old)
  if verified is None:
    return _fail()

  pending = request.app[CONFIRMATIONS]
  now = time.monotonic()
  for token in list(pending):
    if pending[token].expires <= now:
      del pending[token]
  if len(pending) >= MAX_CONFIRMATIONS:
    return _fail("잠시 후 다시 시도해 주세요.", 429)

  token = secrets.token_urlsafe(32)
  session = request.cookies.get(COOKIE)
  if not any(entry.session == session for entry in pending.values()):
    session = secrets.token_urlsafe(32)
  pending[token] = Confirmation(session, result_id, name, old, now + CONFIRM_SECONDS)
  response = _response({"ok": True, "token": token, "value": verified[1]})
  response.set_cookie(COOKIE, session, httponly=True, samesite="Strict", path="/api")
  return response


def apply(request: web.Request, body: dict) -> web.Response:
  token = body.get("token")
  pending = request.app.get(CONFIRMATIONS, {})
  confirmation = pending.get(token) if isinstance(token, str) else None
  if (confirmation is None or confirmation.session != request.cookies.get(COOKIE)
      or time.monotonic() >= confirmation.expires):
    return _fail()
  if confirmation.outcome is not None:
    payload, status = confirmation.outcome
    return _response(payload, status)

  result_id, name, old = confirmation.result_id, confirmation.name, confirmation.expected_old
  with link_check.connection_settings_lock():
    verified = _verified_setting(result_id, name, old)
    if verified is None:
      outcome = {"ok": False, "error": STALE}, 409
    else:
      params, value, definition = verified
      with link_check.connection_settings_write((name,)):
        try:
          set_param_value(name, value, definition)
          if params.get(name) != value:
            raise OSError("Param write could not be verified")
        except Exception:
          outcome = {"ok": False, "error": "설정 저장을 확인할 수 없습니다. 다시 점검해 주세요."}, 500
        else:
          try:
            history_saved = append_param_change(name, old, value, source="link_check", engaged=False) is not None
          except Exception:
            history_saved = False
          outcome = {"ok": True, "name": name, "value": value, "historySaved": history_saved}, 200

  confirmation.outcome = outcome
  confirmation.expires = time.monotonic() + RETRY_SECONDS
  return _response(*outcome)


async def api_cancel(request: web.Request) -> web.Response:
  try:
    body = await request.json()
    token = body.get("token") if isinstance(body, dict) else None
  except ValueError:
    token = None
  pending = request.app[CONFIRMATIONS]
  entry = pending.get(token) if isinstance(token, str) else None
  if entry is not None and entry.session == request.cookies.get(COOKIE) and entry.outcome is None:
    del pending[token]
  return _response({"ok": True})


def register(app: web.Application) -> None:
  app[CONFIRMATIONS] = {}
  app.router.add_get("/api/link_check", api_state)
  app.router.add_post("/api/link_check/request", api_request)
  app.router.add_post("/api/link_check/prepare", api_prepare)
  app.router.add_post("/api/link_check/cancel", api_cancel)
