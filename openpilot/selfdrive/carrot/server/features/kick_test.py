"""Kick lamp test page API (overtake assist T1).

The page beats every 250 ms. The sampler renews the short-lease request file
card reads only while that beat is fresh, so a closed tab, a dead phone or a
stopped server releases the lamp within about two seconds. Stopping is always
allowed from any same-origin client; keeping a lamp lit needs the token of the
client that started it.

The web console has no login by design (LAN/Tailscale). Starting a trial
therefore rests on the physical state of the car: every start needs a fresh
sample showing D + standstill + brake held (parked) or 30-50 km/h (moving),
plus a single-use nonce from a recent heartbeat of a page that is open now.
OvertakeKickVerified is bound to the car fingerprint it was granted for.
"""
from __future__ import annotations

import logging
import os
import secrets
import threading
import time

from aiohttp import web

from openpilot.selfdrive.car import kick_lamp_test
from ..config import CARROT_STATE_DIR
from ..services import kick_test
from ..services.param_changes import append_param_change
from ..services.params import HAS_PARAMS, Params

PARAM = "OvertakeKickVerified"
STORE_PATH = os.path.join(CARROT_STATE_DIR, "kick_lamp_test.json")
RENEW = .2
TICK = .05
SNAP_MAX_AGE = .3
NONCE_SECONDS = 10.
NONCE_MAX = 8
GUARD_PERIOD = 5.
log = logging.getLogger(__name__)


class Runtime:
  """Owns the controller, the device sampler thread and the request file."""
  def __init__(self, *, clock=time.monotonic, store=None, read=None, write=None, remove=None, params=None, subscriber=None):
    self.clock = clock
    self.store = store or kick_test.Store(STORE_PATH)
    self.read = read or kick_lamp_test.read_json
    self.write = write or kick_lamp_test.atomic_json
    self.remove = remove or (lambda path: path.unlink(missing_ok=True))
    self.params = params
    self.subscriber = subscriber
    self.lock = threading.Lock()
    self.controller = kick_test.Controller(self.store.load())
    self.snap: dict = {}
    self.snap_at = -1e9
    self.vehicle = {"onroad": False, "kick_param": False, "configured": False, "fingerprint": ""}
    self.vehicle_at = -1e9
    self.written_at = -1e9
    self.written_lamp = None
    self.file_live = False
    self.thread: threading.Thread | None = None
    self.nonces: dict[str, float] = {}
    self.guarded_at = -1e9
    self.generation = 0                 # bumped by reset; a save copied before it is dropped
    self.save_lock = threading.Lock()   # orders the generation check with the store write
    self.verify_lock = threading.Lock()  # held across /verify's flag and grant writes; guard() waits for both

  def ensure_running(self) -> None:
    with self.lock:
      if self.thread is None or not self.thread.is_alive():
        self.thread = threading.Thread(target=self._loop, name="kick-lamp-test", daemon=True)
        self.thread.start()

  def _loop(self) -> None:
    sm = None
    while True:
      try:
        now = self.clock()
        with self.lock:
          watched = self.controller.watched(now)
        if not watched:
          self._release_file()
          if now - self.guarded_at >= GUARD_PERIOD:
            self.guarded_at = now
            self.guard()
          time.sleep(.25)
          continue
        if sm is None:
          sm = self.subscriber() if self.subscriber else _make_subscriber()
        self.tick(sm)
      except Exception:
        log.exception("kick lamp test sampler")
        with self.lock:
          self.controller.stop(self.clock(), "signals")
        self._release_file()
        time.sleep(1.)
      time.sleep(TICK)

  def _vehicle(self, now: float) -> dict:
    if now - self.vehicle_at >= 1.:
      self.vehicle_at = now
      self.vehicle = read_vehicle(self.params)
    return self.vehicle

  def tick(self, sm) -> None:
    sm.update(0)
    now = self.clock()
    vehicle = self._vehicle(now)
    status = self.read(kick_lamp_test.STATUS_PATH, None)
    snap = kick_test.snapshot(sm, now, kick_status=status, onroad=vehicle["onroad"],
                              kick_param=vehicle["kick_param"], configured=vehicle["configured"])
    with self.lock:
      self.controller.fingerprint = vehicle["fingerprint"]
      self.snap, self.snap_at = snap, now
      lamp = self.controller.step(now, snap)
      watched = self.controller.watched(now)
      changed, revoke = self.controller.changed, self.controller.revoke
      results, generation, version = dict(self.controller.results), self.generation, self.controller.version
    # A result recorded while the save below runs is newer than `results`: the flags stay up for it (version check),
    # so the next tick writes it instead of a restart reloading the older snapshot.
    if revoke:
      # A real failure withdraws verification. The flag drops first and regardless of the
      # store; both steps retry on the next tick until both succeed.
      cleared = _write_verified(self.params, False)
      if self._persist(results, verified="", generation=generation) and cleared:
        with self.lock:
          if self.controller.version == version:
            self.controller.revoke = self.controller.changed = False
    elif changed and self._persist(results, generation=generation):
      with self.lock:
        if self.controller.version == version:
          self.controller.changed = False   # a failed save retries on the next tick
    if now - self.guarded_at >= GUARD_PERIOD:
      self.guarded_at = now
      self.guard()
    if watched and (lamp != self.written_lamp or now - self.written_at >= RENEW):
      self.write(kick_lamp_test.REQUEST_PATH, kick_lamp_test.request_payload(now, lamp))
      self.written_at, self.written_lamp, self.file_live = now, lamp, True
    elif not watched:
      self._release_file()

  def _persist(self, results: dict, verified: str | None = None, generation: int | None = None) -> bool:
    """Save; with generation, only if no reset happened since the results were copied."""
    with self.save_lock:
      with self.lock:
        stale = generation is not None and generation != self.generation
      if stale:
        return False
      try:
        self.store.save(results, verified)
        return True
      except OSError:
        log.exception("kick lamp test store")
        return False

  def guard(self) -> None:
    """Withdraw OvertakeKickVerified when it was granted for another car (or for none). Never between /verify's flag
    and grant writes: that would read a first verification as 'flag without grant' and clear it. The car is read
    inside the lock: a guard that waited across a car swap and a verification compares against the car now."""
    with self.verify_lock:
      fingerprint = read_vehicle(self.params).get("fingerprint") or ""
      if not fingerprint or not read_verified(self.params):
        return  # identity unknown yet: report unverified, but do not rewrite on a guess
      if self.store.verified_fingerprint() != fingerprint:
        log.warning("kick lamp test: verification belongs to another car; clearing")
        _write_verified(self.params, False)

  def verified(self, vehicle: dict) -> bool:
    fingerprint = vehicle.get("fingerprint") or ""
    return bool(fingerprint and read_verified(self.params) and self.store.verified_fingerprint() == fingerprint)

  def issue_nonce(self, now: float) -> str:
    self.nonces = {k: v for k, v in self.nonces.items() if 0 <= now - v < NONCE_SECONDS}
    while len(self.nonces) >= NONCE_MAX:
      self.nonces.pop(min(self.nonces, key=self.nonces.get))
    nonce = secrets.token_urlsafe(18)
    self.nonces[nonce] = now
    return nonce

  def take_nonce(self, nonce, now: float) -> bool:
    issued = self.nonces.pop(nonce, None) if isinstance(nonce, str) else None
    return issued is not None and 0 <= now - issued < NONCE_SECONDS

  def _release_file(self) -> None:
    if self.file_live:
      try:
        self.remove(kick_lamp_test.REQUEST_PATH)
      except OSError:
        pass
      self.file_live, self.written_lamp = False, None

  def state(self, *, nonce: bool = False) -> dict:
    now = self.clock()
    vehicle = self._vehicle(now)
    with self.lock:
      self.controller.fingerprint = vehicle["fingerprint"]
      payload = self.controller.public(now)
      snap = dict(self.snap) if now - self.snap_at < SNAP_MAX_AGE else {}
      parked_ok = self.controller.parked_ok()
      if nonce:
        payload["nonce"] = self.issue_nonce(now)
    payload["preflight"] = {name: kick_test.preflight(name, snap, parked_ok) for name in kick_test.STAGES}
    payload["vehicle"] = {key: snap.get(key) for key in ("v", "gear", "left", "right", "drv_dir", "brake")}
    # Read CarParams fresh: the 1 s vehicle cache must never show one car's grant on another.
    payload["verified"] = self.verified(read_vehicle(self.params))
    return payload


def _make_subscriber():
  from openpilot.cereal import messaging
  return messaging.SubMaster(["carState", "modelV2", "pandaStates"])


def _params(params):
  if params is not None:
    return params
  if not HAS_PARAMS:
    return None
  return Params()


def read_vehicle(params=None) -> dict:
  vehicle = {"onroad": False, "kick_param": False, "configured": False, "fingerprint": ""}
  params = _params(params)
  if params is None:
    return vehicle
  try:
    vehicle["onroad"] = bool(params.get_bool("IsOnroad"))
    vehicle["kick_param"] = bool(params.get_bool("CanfdBlinkerKick"))
    raw = params.get("CarParams")
    if raw:
      from openpilot.cereal import car
      with car.CarParams.from_bytes(raw) as cp:
        vehicle["configured"] = kick_test.kick_configured(cp)
        vehicle["fingerprint"] = str(cp.carFingerprint)
  except Exception:
    log.exception("kick lamp test vehicle")
  return vehicle


def read_verified(params=None) -> bool:
  params = _params(params)
  try:
    return bool(params is not None and params.get_bool(PARAM))
  except Exception:
    return False


RUNTIME = web.AppKey("kick_lamp_test", Runtime)


def _response(payload: dict, status: int = 200) -> web.Response:
  return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


async def _body(request: web.Request) -> dict | web.Response:
  origin = request.headers.get("Origin")
  if (origin and origin != f"{request.scheme}://{request.host}") or request.headers.get("Sec-Fetch-Site") == "cross-site":
    return _response({"ok": False, "error": "같은 웹 콘솔에서 요청해 주세요."}, 403)
  if request.content_type != "application/json":
    return _response({"ok": False, "error": "JSON 요청이 필요합니다."}, 415)
  try:
    body = await request.json()
  except ValueError:
    body = None
  if not isinstance(body, dict):
    return _response({"ok": False, "error": "요청을 확인할 수 없습니다."}, 400)
  return body


async def api_state(request: web.Request) -> web.Response:
  return _response(request.app[RUNTIME].state())


async def api_heartbeat(request: web.Request) -> web.Response:
  body = await _body(request)
  if isinstance(body, web.Response):
    return body
  runtime = request.app[RUNTIME]
  token = body.get("token")
  with runtime.lock:
    runtime.controller.heartbeat(runtime.clock(), token if isinstance(token, str) else None)
  runtime.ensure_running()
  return _response(runtime.state(nonce=True))


async def api_start(request: web.Request) -> web.Response:
  body = await _body(request)
  if isinstance(body, web.Response):
    return body
  runtime = request.app[RUNTIME]
  stage = body.get("stage")
  runtime.ensure_running()
  with runtime.lock:
    now = runtime.clock()
    if not runtime.take_nonce(body.get("nonce"), now):
      return _response({"ok": False, "error": "페이지를 새로 고친 뒤 다시 눌러 주세요."}, 409)
    # Judge preconditions on a live sample only; an old one may predate a brake release.
    snap = dict(runtime.snap) if now - runtime.snap_at < SNAP_MAX_AGE else {}
    ok, error, token = runtime.controller.start(now, stage if isinstance(stage, str) else "", snap)
  if not ok:
    return _response({"ok": False, "error": error}, 409)
  return _response({"ok": True, "token": token, **runtime.state()})


async def api_stop(request: web.Request) -> web.Response:
  body = await _body(request)
  if isinstance(body, web.Response):
    return body
  runtime = request.app[RUNTIME]
  with runtime.lock:
    runtime.controller.stop(runtime.clock(), "user")
  return _response({"ok": True, **runtime.state()})


async def api_verify(request: web.Request) -> web.Response:
  body = await _body(request)
  if isinstance(body, web.Response):
    return body
  runtime = request.app[RUNTIME]
  confirmations = body.get("confirmations")
  if not isinstance(confirmations, dict) or any(confirmations.get(key) is not True for key in kick_test.CONFIRMATIONS):
    return _response({"ok": False, "error": "계기판 확인 항목을 모두 체크해 주세요."}, 400)
  # Refresh the car identity now; a stale fingerprint must not certify another car.
  vehicle = read_vehicle(runtime.params)
  runtime.vehicle, runtime.vehicle_at = vehicle, runtime.clock()
  with runtime.lock:
    runtime.controller.fingerprint = vehicle["fingerprint"]
    verification = runtime.controller.verification()
    results, generation = dict(runtime.controller.results), runtime.generation
    busy = runtime.controller.trial is not None
  # The stored record must agree too: the flag never outlives what a restart would reload.
  stored = runtime.controller.verification(runtime.store.load())
  if busy or not verification["complete"] or not stored["complete"] or not vehicle["configured"]:
    return _response({"ok": False, "error": "모든 시험을 이 차에서 통과해야 합니다.", **verification}, 409)
  # Raise the flag first and write the car-bound grant last. Every reader (settings, modeld) needs both, so a failed
  # flag write never leaves a grant behind for a legacy true flag, and a failed grant write leaves the flag locked
  # (no grant for this car); the flag is dropped again on a best-effort basis. The sampler's guard waits for both.
  with runtime.verify_lock:
    if not _write_verified(runtime.params, True):
      return _response({"ok": False, "error": "설정 저장을 확인할 수 없습니다."}, 500)
    if not runtime._persist(results, verified=vehicle["fingerprint"], generation=generation):
      _write_verified(runtime.params, False)
      return _response({"ok": False, "error": "설정 저장을 확인할 수 없습니다."}, 500)
  return _response({"ok": True, **runtime.state()})


async def api_reset(request: web.Request) -> web.Response:
  body = await _body(request)
  if isinstance(body, web.Response):
    return body
  runtime = request.app[RUNTIME]
  with runtime.lock:
    runtime.controller.cancel()     # also during settling: nothing may recreate a result
    runtime.controller.results.clear()
    runtime.controller.changed = runtime.controller.revoke = False
    runtime.generation += 1         # any save copied before this point is now stale
  cleared = _write_verified(runtime.params, False)   # the flag drops even when the store write fails
  if not runtime._persist({}, verified="") or not cleared:
    return _response({"ok": False, "error": "설정 저장을 확인할 수 없습니다."}, 500)
  return _response({"ok": True, **runtime.state()})


def _write_verified(params, value: bool) -> bool:
  params = _params(params)
  if params is None:
    return False
  try:
    previous = bool(params.get_bool(PARAM))
    params.put_bool(PARAM, value)
    if bool(params.get_bool(PARAM)) is not value:
      return False
  except Exception:
    log.exception("kick lamp test param")
    return False
  if previous is not value:
    append_param_change(PARAM, int(previous), int(value), source="kick_test", engaged=False)
  return True


async def _startup(app: web.Application) -> None:
  # The sampler also runs the fingerprint guard while no page is open.
  app[RUNTIME].ensure_running()


def register(app: web.Application, runtime: Runtime | None = None) -> None:
  app[RUNTIME] = runtime or Runtime()
  app.on_startup.append(_startup)
  app.router.add_get("/api/kick_test", api_state)
  app.router.add_post("/api/kick_test/heartbeat", api_heartbeat)
  app.router.add_post("/api/kick_test/start", api_start)
  app.router.add_post("/api/kick_test/stop", api_stop)
  app.router.add_post("/api/kick_test/verify", api_verify)
  app.router.add_post("/api/kick_test/reset", api_reset)
