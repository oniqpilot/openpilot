import asyncio
import contextlib
import hmac
import json
import re
import secrets
import struct
import sys
import time
from enum import StrEnum
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from openpilot.common.road_camera_pairing import FAILURES_PARAM, PARAMS_PATH, RoadCameraPairing, pairing_attempts, pairing_time_ns
from openpilot.common.road_camera_preview import FRAME_TIMEOUT, WIDE_UNAVAILABLE, calibrated_rpy, guide_geometry
from openpilot.common.vehicle_parked import CAR_STATE_MAX_AGE_NS, car_is_unrecognized, preview_allowed, unrecognized_speed_allows_access

PARK_REQUIRED = "영상이 중지되었습니다. 차량을 완전히 정차하고 기어를 P에 놓은 뒤 다시 연결하세요."
STOP_REQUIRED = "영상이 중지되었습니다. 차량을 완전히 정차한 뒤 다시 연결하세요."
CAMERA_UNAVAILABLE = "앞 카메라 영상을 받을 수 없습니다. 기기가 대기 중이라면 기기에서 앞 카메라 미리보기를 먼저 여세요."
PAIRING_REQUIRED = "기기에서 웹 앞 카메라를 허용한 뒤 PIN을 확인하세요."
PROTOCOL = "road-camera-v2"
MAX_PIN_FAILURES = 5
PRODUCER = "openpilot.selfdrive.carrot.server.services.road_camera_jpeg"
PANDA_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
ACTIVE = web.AppKey("road_camera_active", set)


class Camera(StrEnum):
  ROAD = "road"
  WIDE = "wide"


def requested_camera(message):
  if message.type == WSMsgType.TEXT:
    try:
      data = json.loads(message.data)
      if isinstance(data, dict) and data.get("type") == "switch":
        return Camera(data.get("camera"))
    except ValueError:
      pass
  return None


def state_is_fresh(sm, service, now_ns, max_age_ns):
  return sm.seen[service] and 0 <= now_ns - sm.logMonoTime[service] <= max_age_ns


def can_stream(sm, now_ns, boot_ns, pairing=None, *, unrecognized=False):
  # pandad publishes in boot time; hardwared and card use Python monotonic time.
  for service, clock, age in (("pandaStates", boot_ns, 500_000_000), ("deviceState", now_ns, 1_500_000_000)):
    if not state_is_fresh(sm, service, clock, age) or not sm.valid[service]:
      return False
  pandas = sm["pandaStates"]
  if not any(panda.pandaType != "unknown" for panda in pandas):
    return False

  ignition = any(panda.ignitionLine or panda.ignitionCan for panda in pandas)
  if pairing is not None and pairing.ignition is not ignition:
    return False
  if unrecognized:
    return unrecognized_speed_allows_access(sm, now_ns)
  car = sm["carState"]
  if state_is_fresh(sm, "carState", now_ns, CAR_STATE_MAX_AGE_NS):
    return preview_allowed(ignition, True, sm.valid["carState"], car.vEgo, car.gearShifter)

  # After receiving any carState, losing that signal always ends this session.
  return preview_allowed(ignition or sm["deviceState"].started or sm.seen["carState"],
                         False, False, 0, "")


def make_subscriber():
  from openpilot.cereal import messaging
  return messaging.SubMaster(["carState", "deviceState", "pandaStates", "liveCalibration", "roadCameraState"])


def saved_calibration(params):
  import capnp
  from openpilot.cereal import log

  if params is not None and (saved := params.get("CalibrationParams")):
    try:
      with log.Event.from_bytes(saved) as event:
        if event.which() == "liveCalibration":
          return calibrated_rpy(event.liveCalibration)
    except capnp.KjException:
      pass
  return None


def stream_error(sm, params, pairing, vehicle_params):
  if (pairing != RoadCameraPairing.read(params) or not pairing.valid(pairing_time_ns(), pairing.ignition)
      or not pairing.owner_alive()):
    return PAIRING_REQUIRED
  sm.update(0)
  unrecognized = car_is_unrecognized(vehicle_params)
  if not can_stream(sm, time.monotonic_ns(), time.clock_gettime_ns(PANDA_CLOCK), pairing, unrecognized=unrecognized):
    return STOP_REQUIRED if unrecognized else PARK_REQUIRED
  return None


def pairing_params():
  from openpilot.common.params import Params

  try:
    return Params(PARAMS_PATH)
  except (OSError, RuntimeError):
    return None


def available_pairing(params):
  pairing = RoadCameraPairing.read(params)
  if pairing is None or not pairing.valid(pairing_time_ns(), pairing.ignition) or not pairing.owner_alive():
    return None
  attempts = pairing_attempts(params, pairing)
  if attempts.get("session") or attempts.get("count", 0) >= MAX_PIN_FAILURES:
    return None
  return pairing


async def authenticate(ws, params, pairing):
  nonce = secrets.token_hex(32)
  await asyncio.wait_for(ws.send_json({"type": "challenge", "nonce": nonce}), 0.3)
  message = await ws.receive(timeout=3)
  if message.type != WSMsgType.TEXT:
    return False
  try:
    response = json.loads(message.data)
  except ValueError:
    return False
  if not isinstance(response, dict) or response.get("type") != "proof" or pairing != available_pairing(params):
    return False
  proof = response.get("proof")
  if not isinstance(proof, str) or not re.fullmatch(r"[0-9a-f]{64}", proof):
    return False
  expected = hmac.digest(pairing.pin.encode("ascii"), nonce.encode("ascii"), "sha256").hex()
  if not hmac.compare_digest(proof, expected):
    count = pairing_attempts(params, pairing).get("count", 0)
    params.put(FAILURES_PARAM, {"generation": pairing.generation, "count": count + 1})
    return False

  return True


async def start_camera(camera):
  return await asyncio.create_subprocess_exec(sys.executable, "-m", PRODUCER, camera.value,
                                              stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)


async def stop_camera(process, frame):
  if frame is not None:
    frame.cancel()
    await asyncio.gather(frame, return_exceptions=True)
  if process is not None:
    with contextlib.suppress(ProcessLookupError):
      process.kill()
    await process.communicate()


async def read_frame(pipe):
  length, = struct.unpack(">I", await pipe.readexactly(4))
  if not 0 < length <= 1024 * 1024:
    raise ValueError("invalid road camera JPEG size")
  return await pipe.readexactly(length)


async def status(ws, message, **fields):
  await asyncio.wait_for(ws.send_json({"type": "status", "message": message, **fields}), 0.3)


async def ws_road_camera(request):
  try:
    camera = Camera(request.match_info.get("camera", Camera.ROAD))
  except ValueError:
    raise web.HTTPNotFound() from None
  if origin := request.headers.get("Origin"):
    if urlsplit(origin).netloc != request.host:
      raise web.HTTPForbidden()

  params = pairing_params()
  pairing = available_pairing(params)
  if request.headers.get("Sec-WebSocket-Protocol", "").strip() != PROTOCOL or pairing is None:
    raise web.HTTPForbidden()
  ws = web.WebSocketResponse(protocols=(PROTOCOL,), heartbeat=3, timeout=1, max_msg_size=1024, compress=False)
  await ws.prepare(request)
  active = request.app[ACTIVE]
  reader = process = frame = None
  authenticated = False
  try:
    if not await authenticate(ws, params, pairing):
      await status(ws, PAIRING_REQUIRED)
      return ws
    if active:
      await status(ws, "다른 브라우저에서 앞 카메라를 보고 있습니다.")
      return ws

    # Validate the proof and consume the generation in the same event-loop turn.
    params.put(FAILURES_PARAM, {"generation": pairing.generation, "session": "viewing"})
    authenticated = pairing_attempts(params, pairing).get("session") == "viewing"
    if not authenticated:
      await status(ws, PAIRING_REQUIRED)
      return ws
    active.add(ws)
    reader = asyncio.create_task(ws.receive())
    sm = make_subscriber()
    vehicle_params = request.app.get("params")
    rpy_saved = saved_calibration(vehicle_params)
    await status(ws, "차량 상태를 확인 중입니다.", unrecognized=car_is_unrecognized(vehicle_params))
    # Collect initial vehicle messages before taking the offroad idle path.
    done, _ = await asyncio.wait({reader}, timeout=0.65)
    if done:
      return ws
    if error := stream_error(sm, params, pairing, vehicle_params):
      await status(ws, error, unrecognized=car_is_unrecognized(vehicle_params))
      return ws
    last_guide = None
    pending_camera = camera
    while True:
      if error := stream_error(sm, params, pairing, vehicle_params):
        await status(ws, error)
        break
      if pending_camera is not None:
        camera, pending_camera = pending_camera, None
        await status(ws, "앞 카메라 영상에 연결 중입니다.", camera=camera, state="connecting",
                     unrecognized=car_is_unrecognized(vehicle_params))
        try:
          process = await start_camera(camera)
        except OSError:
          if camera == Camera.ROAD:
            raise
          await status(ws, WIDE_UNAVAILABLE, camera=camera, state="unavailable")
          continue
        last_frame = time.monotonic()
        last_guide = None
        frame = asyncio.create_task(read_frame(process.stdout))

      waiting = {reader, frame} if frame is not None else {reader}
      done, _ = await asyncio.wait(waiting, timeout=0.08, return_when=asyncio.FIRST_COMPLETED)
      if reader in done:
        selected = requested_camera(reader.result())
        if selected is None:
          break
        reader = asyncio.create_task(ws.receive())
        if selected != camera or process is None:
          await stop_camera(process, frame)
          process = frame = None
          pending_camera = selected
          continue
      if error := stream_error(sm, params, pairing, vehicle_params):
        await status(ws, error)
        break
      if frame is not None and (time.monotonic() - last_frame > FRAME_TIMEOUT or
                                (frame in done and frame.exception() is not None)):
        await stop_camera(process, frame)
        process = frame = None
        if camera == Camera.ROAD:
          await status(ws, CAMERA_UNAVAILABLE)
          break
        await status(ws, WIDE_UNAVAILABLE, camera=camera, state="unavailable")
        continue
      if frame in done:
        jpeg = frame.result()
        rpy = rpy_saved
        if sm.alive["liveCalibration"] and sm.valid["liveCalibration"]:
          rpy = calibrated_rpy(sm["liveCalibration"])
        guide = {"camera": camera, "unrecognized": car_is_unrecognized(vehicle_params)}
        if camera == Camera.ROAD:
          guide.update(guide_geometry(str(sm["roadCameraState"].sensor), rpy, str(sm["deviceState"].deviceType)))
        if guide != last_guide:
          await asyncio.wait_for(ws.send_json({"type": "guide", **guide}), 0.3)
          last_guide = guide
        if error := stream_error(sm, params, pairing, vehicle_params):
          await status(ws, error)
          break
        await asyncio.wait_for(ws.send_bytes(jpeg), 0.3)
        last_frame = time.monotonic()
        frame = asyncio.create_task(read_frame(process.stdout))
  except (ConnectionError, TimeoutError):
    pass
  except (OSError, ValueError, asyncio.IncompleteReadError):
    with contextlib.suppress(ConnectionError, TimeoutError):
      await status(ws, WIDE_UNAVAILABLE if camera == Camera.WIDE else CAMERA_UNAVAILABLE)
  finally:
    if reader is not None:
      reader.cancel()
      await asyncio.gather(reader, return_exceptions=True)
    try:
      await stop_camera(process, frame)
    finally:
      try:
        if authenticated:
          params.put(FAILURES_PARAM, {"generation": pairing.generation, "session": "finished"})
      finally:
        active.discard(ws)
        await ws.close(drain=False)
  return ws


async def finish_interrupted_session(_app):
  params = pairing_params()
  pairing = RoadCameraPairing.read(params)
  if pairing is not None and pairing_attempts(params, pairing).get("session") == "viewing":
    params.put(FAILURES_PARAM, {"generation": pairing.generation, "session": "finished"})


async def stop_stream(app):
  await asyncio.gather(*(ws.close(drain=False) for ws in tuple(app[ACTIVE])))


def register(app):
  app[ACTIVE] = set()
  app.on_startup.append(finish_interrupted_session)
  app.on_shutdown.append(stop_stream)
  app.router.add_get("/ws/road-camera", ws_road_camera, allow_head=False)
  app.router.add_get("/ws/camera/{camera}", ws_road_camera, allow_head=False)
