"""The phone setup API: a token-gated, allow-listed write path for the hioniq wizard.

make_app() is the whole server and takes everything it touches (params, car list, clock, close hook, the done record),
so the device daemon, the Mac stub and the tests build the same app. The Settings pairing window serves only the
authenticated pairing handshake. First-run setup writes take effect through their normal consumers.

First setup happens once per device: a successful apply writes the done record (the web intro's own file, intro.py), and
from then on every request is a 410, so the phone only pairs. A device wipe clears the record and setup is open again.

What the phone may write is one table, FIELDS: body field -> validator giving the (param, value, writer) writes. A new
setting is one entry there.
"""
from __future__ import annotations

import hmac
import os
import re
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any, Protocol

from aiohttp import web

from openpilot.selfdrive.carrot.server.services.link_check import connection_settings_lock
from openpilot.selfdrive.carrot.server.services.param_changes import append_param_change
from openpilot.selfdrive.carrot.server.services.settings import get_settings_cached
from openpilot.selfdrive.hioniq_setup.cars import (
  CONNECTION_METHOD_PARAM, IONIQ9, connection_method_available, connection_method_for_preset, vehicle_defaults,
)
from openpilot.selfdrive.hioniq_setup.intro import legal_notice, preset_writes, resolve_connection_preset
from openpilot.selfdrive.hioniq_setup.selection import Write, write_selection
from openpilot.selfdrive.hioniq_setup.setupd import bridge_state_lock

IDLE_S = 15 * 60
MAX_BODY = 4096
HDA_MAKERS = frozenset({"Hyundai", "Kia", "Genesis"})
LANGUAGES = ("main_ko", "main_en")
_BEARER = re.compile(r"Bearer (.+)")

WINDOW = web.AppKey("window", "Window")
CarsProvider = Callable[[], dict[str, list[str]]]
DONE = "setup_done"  # how a failed done record is named in a 500's `bad`


class Invalid(Exception):
  def __init__(self, field: str, message: str) -> None:
    super().__init__(message)
    self.field = field
    self.message = message


class Record(Protocol):
  def done(self) -> bool: ...
  def mark(self) -> None: ...


def _put(params: Any, key: str, value: Any) -> None:
  params.put(key, value)


def _put_int(params: Any, key: str, value: Any) -> None:
  params.put_int(key, value)


def maker_of(car: str) -> str:
  return car.split(" ", 1)[0]


def _language(value: Any, body: dict[str, Any], cars: dict[str, list[str]]) -> list[Write]:
  if value not in LANGUAGES:
    raise Invalid("language", f"language must be one of {', '.join(LANGUAGES)}")
  return [("LanguageSetting", value, _put)]


def _car(value: Any, body: dict[str, Any], cars: dict[str, list[str]]) -> list[Write]:
  if not isinstance(value, str) or value not in {name for names in cars.values() for name in names}:
    raise Invalid("car", "car is not in /setup/cars")
  return [(key, default, _put_int) for key, default in vehicle_defaults(value).items()] + [("CarSelected3", value, _put)]


def _hda(value: Any, body: dict[str, Any], cars: dict[str, list[str]]) -> list[Write]:
  car = body["car"]
  if maker_of(car) in HDA_MAKERS:
    if type(value) is not int or value not in (0, 1):
      raise Invalid("hda", "hda must be 0 or 1 for this car")
    resolved = resolve_connection_preset(car, body["preset"])
    default = vehicle_defaults(car).get("CanfdHDA2", value)
    hda = resolved[1].get("CanfdHDA2", default) if resolved else default
    return [("CanfdHDA2", hda, _put_int)]
  if value is not None:
    raise Invalid("hda", "hda must be null for this car")
  return []


def _preset(value: Any, body: dict[str, Any], cars: dict[str, list[str]]) -> list[Write]:
  """A preset NAME, for every car as on the web; its values come from the web's presets.py (intro.py)."""
  resolved = resolve_connection_preset(body["car"], value)
  if resolved is None:
    raise Invalid("preset", "지원하는 연결 방법을 선택하세요.")
  return [write for write in preset_writes(resolved[0]) if write[0] != "CanfdHDA2"]


FIELDS: dict[str, Callable[[Any, dict[str, Any], dict[str, list[str]]], list[Write]]] = {
  "language": _language,
  "car": _car,
  "hda": _hda,
  "preset": _preset,
}


def _stored_hda(params: Any) -> int | None:
  """CanfdHDA2 as the car code reads it: no file is its default 0 (as native getInt gives), 0 and 1 as stored, anything
  else None. Read with `params.get`, never native getInt (see `stored`); `get` gives None for bytes that are not a
  number as well as for no file, so the file is looked for to tell the two apart."""
  value = params.get("CanfdHDA2")
  if value is None:
    return None if os.path.exists(params.get_param_path("CanfdHDA2")) else 0
  return value if type(value) is int and value in (0, 1) else None


def stored(params: Any, key: str, value: Any) -> bool:
  """Whether `key` now holds exactly `value`. Only `params.get`: native getInt reads a missing key as 0 and aborts the
  process on nonnumeric bytes, while `get` (no default) returns None for both, which never matches."""
  got = params.get(key)
  return type(got) is type(value) and got == value



def validate(body: Any, cars: dict[str, list[str]]) -> list[Write]:
  """The whole body checked before anything is written: the writes in FIELDS order."""
  if not isinstance(body, dict):
    raise Invalid("body", "body must be a JSON object")
  for name in body:
    if name not in FIELDS:
      raise Invalid(name, f"{name} is not a setup field")
  for name in FIELDS:
    if name not in body:
      raise Invalid(name, f"{name} is missing")
  return [write for name, check in FIELDS.items() for write in check(body[name], body, cars)]


class Window:
  """The setup window: open until an apply succeeds or IDLE_S passes with no authenticated request."""

  def __init__(self, params: Any, clock: Callable[[], float], on_close: Callable[[str], Any],
               close: Callable[[], None] | None = None) -> None:
    self.close_param = close or (lambda: params.put_bool("HioniqSetupOpen", False))
    self.clock = clock
    self.on_close = on_close
    self.last_seen = clock()
    self.closed = False

  def touch(self) -> None:
    self.last_seen = self.clock()

  def tick(self) -> None:
    if not self.closed and self.clock() - self.last_seen >= IDLE_S:
      self.close("idle")

  def close(self, reason: str) -> None:
    if self.closed:
      return
    self.closed = True
    try:
      self.close_param()
    finally:
      self.on_close(reason)


def _json(status: int, **body: Any) -> web.Response:
  return web.json_response(body, status=status)


def make_app(params: Any, cars_provider: CarsProvider, clock: Callable[[], float], on_close: Callable[[str], Any],
             token: str | Callable[[], str | None], record: Record, *, pairing_only: bool = False,
             window_open: Callable[[], bool] | None = None, close: Callable[[], None] | None = None) -> web.Application:
  if not token:
    raise ValueError("an empty token would let every request in")
  window = Window(params, clock, on_close, close)

  def authorize(request: web.Request) -> web.Response | None:
    match = _BEARER.fullmatch(request.headers.get("Authorization", ""))
    current_token = token() if callable(token) else token
    if not current_token or match is None or not hmac.compare_digest(
        match.group(1).encode("utf-8", "surrogateescape"), current_token.encode()):
      return _json(401, error="token")
    if window_open is not None and not window_open():
      return _json(410, error="closed")
    if pairing_only:
      # The phone treats authenticated GET /setup/state with 410 as the pair-only handshake.
      if request.method == "GET" and request.path == "/setup/state":
        window.touch()
        return _json(410, error="done")
      return _json(403, error="pairing_only")
    if record.done():
      return _json(410, error="done")
    return None

  @web.middleware
  async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    if (error := authorize(request)) is not None:
      return error
    window.touch()
    return await handler(request)

  async def state(request: web.Request) -> web.Response:
    car = params.get("CarSelected3")
    car = None if car in (None, "", "MOCK") else car
    return _json(200, offroad=not params.get_bool("IsOnroad"), language=params.get("LanguageSetting"), car=car,
                 hda=_stored_hda(params) if car is not None and maker_of(car) in HDA_MAKERS else None)

  async def cars(request: web.Request) -> web.Response:
    return _json(200, makers=cars_provider(), legal=legal_notice())

  async def apply(request: web.Request) -> web.StreamResponse:
    try:
      body = await request.json()
    except ValueError:
      return _json(400, error="invalid", field="body", message="body is not valid JSON")
    try:
      checked = validate(body, cars_provider())
    except Invalid as e:
      return _json(400, error="invalid", field=e.field, message=e.message)
    with connection_settings_lock(), (bridge_state_lock(params) if window_open is not None else nullcontext()):
      if window.closed:
        return _json(410, error="closed")
      if (error := authorize(request)) is not None:
        return error
      return apply_checked(body["car"], body["preset"], checked)

  def apply_checked(car: str, requested_preset: str, checked: list[Write]) -> web.StreamResponse:
    defaults = vehicle_defaults(car)
    written: list[str] = []
    if defaults:
      # Connection writes can override defaults. Publish the selected car last.
      writes = {key: (key, value, write) for key, value, write in checked}
      car_write = writes.pop("CarSelected3")
      transaction = list(writes.values())
      if car == IONIQ9 and connection_method_available(params):
        resolved = resolve_connection_preset(car, requested_preset)
        if resolved is not None:
          transaction.append((CONNECTION_METHOD_PARAM, connection_method_for_preset(resolved[0]), _put))
      transaction.append(car_write)
      try:
        previous = write_selection(params, transaction)
      except Exception as exc:
        return _json(500, error="write", written=[], bad=list(writes) + ["CarSelected3"], message=str(exc))
      written = [*writes, "CarSelected3"]
      settings = get_settings_cached()[2]
      for key, value, _ in [*writes.values(), car_write]:
        old = previous[key]
        if old is None:
          old = settings.get(key, {}).get("default")
        if key != "LanguageSetting" and old != value:
          append_param_change(key, old, value, source="intro")

    else:
      for key, value, write in checked:
        try:
          write(params, key, value)
        except Exception:
          return _json(500, error="write", written=written, bad=[key])
        written.append(key)
      bad: list[str] = []
      for key, value, _ in checked:
        try:
          if not stored(params, key, value):
            bad.append(key)
        except Exception:
          bad.append(key)
      if bad:  # the native Params bindings drop I/O errors, so only a read-back proves a write; the window stays open for a retry
        return _json(500, error="write", written=written, bad=bad)
    # Record completion only after every setting has landed. Failed writes leave setup open for retry.
    try:
      record.mark()
      recorded = record.done()
    except Exception:
      recorded = False
    if not recorded:
      return _json(500, error="write", written=written, bad=[DONE])
    window.close("applied")  # before the response is sent: a transport error must not leave the window open
    return _json(200, ok=True, written=written)

  app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
  app[WINDOW] = window
  app.router.add_get("/setup/state", state)
  app.router.add_get("/setup/cars", cars)
  app.router.add_post("/setup/apply", apply)
  return app
