"""The phone setup API: a token-gated, offroad-only, allow-listed write path for the hioniq wizard.

make_app() is the whole server and takes everything it touches (params, car list, clock, close hook, the done record),
so the device daemon, the Mac stub and the tests build the same app. Every request goes token check, then done (410),
then IsOnroad, then routing, so an onroad device answers 409 before its body is read and nothing is ever written onroad.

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
from typing import Any, Protocol

from aiohttp import web

from openpilot.selfdrive.hioniq_setup.intro import legal_notice, preset_writes, resolve_connection_preset

IDLE_S = 15 * 60
MAX_BODY = 4096
HDA_MAKERS = frozenset({"Hyundai", "Kia", "Genesis"})
LANGUAGES = ("main_ko", "main_en")
_BEARER = re.compile(r"Bearer (.+)")

WINDOW = web.AppKey("window", "Window")
CarsProvider = Callable[[], dict[str, list[str]]]
Writer = Callable[[Any, str, Any], None]  # (params, key, value)
Write = tuple[str, Any, Writer]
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
  return [("CarSelected3", value, _put)]


def _hda(value: Any, body: dict[str, Any], cars: dict[str, list[str]]) -> list[Write]:
  car = body["car"]
  if maker_of(car) in HDA_MAKERS:
    if type(value) is not int or value not in (0, 1):
      raise Invalid("hda", "hda must be 0 or 1 for this car")
    resolved = resolve_connection_preset(car, body["preset"])
    hda = resolved[1].get("CanfdHDA2", value) if resolved else value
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

  def __init__(self, params: Any, clock: Callable[[], float], on_close: Callable[[str], Any]) -> None:
    self.params = params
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
      self.params.put_bool("HioniqSetupOpen", False)
    finally:
      self.on_close(reason)


def _json(status: int, **body: Any) -> web.Response:
  return web.json_response(body, status=status)


def make_app(params: Any, cars_provider: CarsProvider, clock: Callable[[], float], on_close: Callable[[str], Any],
             token: str, record: Record) -> web.Application:
  if not token:
    raise ValueError("an empty token would let every request in")
  window = Window(params, clock, on_close)

  @web.middleware
  async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    match = _BEARER.fullmatch(request.headers.get("Authorization", ""))
    if match is None or not hmac.compare_digest(match.group(1).encode("utf-8", "surrogateescape"), token.encode()):
      return _json(401, error="token")
    window.touch()
    if record.done():  # set up once already: the phone only pairs; changes go through the web or a device reset
      return _json(410, error="done")
    if params.get_bool("IsOnroad"):
      return _json(409, error="onroad")
    return await handler(request)

  async def state(request: web.Request) -> web.Response:
    car = params.get("CarSelected3")
    car = None if car in (None, "", "MOCK") else car
    return _json(200, offroad=True, language=params.get("LanguageSetting"), car=car,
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
    if window.closed:  # another apply finished while this body was read: its settings stand
      return _json(410, error="closed")
    written: list[str] = []
    for key, value, write in checked:
      if params.get_bool("IsOnroad"):  # before each write: the car may start between any two of them
        return _json(409, error="onroad", written=written)
      try:
        write(params, key, value)
      except Exception:
        return _json(500, error="write", written=written, bad=[key])
      written.append(key)
    # A known limit, not closed here: a write already under way when the car starts still lands, and no check per key
    # can stop that. What holds it: writes happen only offroad, only after the device's 「휴대폰으로 설정」 tap, and the
    # car reads these params at its next car init, not mid-drive. The reply stays honest: a start during the writes is a
    # 409 like the one above, never a 200.
    if params.get_bool("IsOnroad"):
      return _json(409, error="onroad", written=written, reason="onroad during apply")
    bad: list[str] = []
    for key, value, _ in checked:
      try:
        if not stored(params, key, value):
          bad.append(key)
      except Exception:
        bad.append(key)
    if bad:  # the native Params bindings drop I/O errors, so only a read-back proves a write; the window stays open for a retry
      return _json(500, error="write", written=written, bad=bad)
    # Done is recorded last, once every setting has landed, so a 409 or 500 above leaves setup open for the retry.
    if params.get_bool("IsOnroad"):
      return _json(409, error="onroad", written=written)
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
