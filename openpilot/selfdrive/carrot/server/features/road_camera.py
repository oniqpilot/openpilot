import asyncio
import contextlib
from hmac import compare_digest
import struct
import sys
import time
from urllib.parse import urlsplit

from aiohttp import web

from openpilot.common.road_camera_pairing import FAILURES_PARAM, PARAMS_PATH, RoadCameraPairing, pairing_time_ns
from openpilot.common.road_camera_preview import calibrated_rpy, guide_geometry
from openpilot.common.vehicle_parked import CAR_STATE_MAX_AGE_NS, preview_allowed

PARK_REQUIRED = "영상이 중지되었습니다. 차량을 완전히 정차하고 기어를 P에 놓은 뒤 다시 연결하세요."
CAMERA_UNAVAILABLE = "앞 카메라 영상을 받을 수 없습니다. 기기가 대기 중이라면 기기에서 앞 카메라 미리보기를 먼저 여세요."
PAIRING_REQUIRED = "기기에서 웹 앞 카메라를 허용한 뒤 PIN을 확인하세요."
PROTOCOL = "road-camera-v1"
MAX_PIN_FAILURES = 5
PRODUCER = "openpilot.selfdrive.carrot.server.services.road_camera_jpeg"
PANDA_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
ACTIVE = web.AppKey("road_camera_active", set)


def state_is_fresh(sm, service, now_ns, max_age_ns):
  return sm.seen[service] and 0 <= now_ns - sm.logMonoTime[service] <= max_age_ns


def can_stream(sm, now_ns, boot_ns, pairing=None):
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


def stream_error(sm, params, pairing):
  if (pairing != RoadCameraPairing.read(params) or not pairing.valid(pairing_time_ns(), pairing.ignition)
      or not pairing.owner_alive()):
    return PAIRING_REQUIRED
  sm.update(0)
  if not can_stream(sm, time.monotonic_ns(), time.clock_gettime_ns(PANDA_CLOCK), pairing):
    return PARK_REQUIRED
  return None


def pairing_params():
  from openpilot.common.params import Params

  try:
    return Params(PARAMS_PATH)
  except (OSError, RuntimeError):
    return None


def authorize(params, protocols):
  pairing = RoadCameraPairing.read(params)
  pin = next((value[4:] for value in protocols if value.startswith("pin-")), "")
  if (pairing is None or not pairing.valid(pairing_time_ns(), pairing.ignition) or not pairing.owner_alive()
      or PROTOCOL not in protocols or not (len(pin) == 4 and pin.isascii() and pin.isdecimal())):
    raise web.HTTPForbidden()

  failures = params.get(FAILURES_PARAM) or {}
  count = failures.get("count", 0) if failures.get("generation") == pairing.generation else 0
  if count >= MAX_PIN_FAILURES:
    raise web.HTTPForbidden()
  if not compare_digest(pin, pairing.pin):
    params.put(FAILURES_PARAM, {"generation": pairing.generation, "count": count + 1})
    raise web.HTTPForbidden()
  return pairing


async def start_camera():
  return await asyncio.create_subprocess_exec(sys.executable, "-m", PRODUCER,
                                              stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)


async def read_frame(pipe):
  length, = struct.unpack(">I", await pipe.readexactly(4))
  if not 0 < length <= 1024 * 1024:
    raise ValueError("invalid road camera JPEG size")
  return await pipe.readexactly(length)


async def status(ws, message):
  await asyncio.wait_for(ws.send_json({"type": "status", "message": message}), 0.3)


async def ws_road_camera(request):
  if request.match_info.get("camera", "road") != "road":
    raise web.HTTPNotFound()
  if origin := request.headers.get("Origin"):
    if urlsplit(origin).netloc != request.host:
      raise web.HTTPForbidden()

  params = pairing_params()
  protocols = [value.strip() for value in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
  pairing = authorize(params, protocols)
  ws = web.WebSocketResponse(protocols=(PROTOCOL,), heartbeat=3, timeout=1, max_msg_size=1024, compress=False)
  await ws.prepare(request)
  active = request.app[ACTIVE]
  if active:
    await status(ws, "다른 브라우저에서 앞 카메라를 보고 있습니다.")
    await ws.close()
    return ws
  active.add(ws)

  reader = asyncio.create_task(ws.receive())
  process = frame = None
  try:
    sm = make_subscriber()
    rpy_saved = saved_calibration(request.app.get("params"))
    await status(ws, "차량 상태를 확인 중입니다.")
    # Collect initial vehicle messages before taking the offroad idle path.
    done, _ = await asyncio.wait({reader}, timeout=0.65)
    if done:
      return ws
    if error := stream_error(sm, params, pairing):
      await status(ws, error)
      return ws
    process = await start_camera()
    last_frame = time.monotonic()
    last_guide = None
    await status(ws, "앞 카메라 영상에 연결 중입니다.")
    frame = asyncio.create_task(read_frame(process.stdout))
    while True:
      done, _ = await asyncio.wait({reader, frame}, timeout=0.08, return_when=asyncio.FIRST_COMPLETED)
      if reader in done:
        break

      if error := stream_error(sm, params, pairing):
        await status(ws, error)
        break
      if time.monotonic() - last_frame > 4:
        await status(ws, CAMERA_UNAVAILABLE)
        break
      if frame in done:
        jpeg = frame.result()
        rpy = rpy_saved
        if sm.alive["liveCalibration"] and sm.valid["liveCalibration"]:
          rpy = calibrated_rpy(sm["liveCalibration"])
        guide = guide_geometry(str(sm["roadCameraState"].sensor), rpy, str(sm["deviceState"].deviceType))
        if guide != last_guide:
          await asyncio.wait_for(ws.send_json({"type": "guide", **guide}), 0.3)
          last_guide = guide
        if error := stream_error(sm, params, pairing):
          await status(ws, error)
          break
        await asyncio.wait_for(ws.send_bytes(jpeg), 0.3)
        last_frame = time.monotonic()
        frame = asyncio.create_task(read_frame(process.stdout))
  except (ConnectionError, TimeoutError):
    pass
  except (OSError, ValueError, asyncio.IncompleteReadError):
    with contextlib.suppress(ConnectionError, TimeoutError):
      await status(ws, CAMERA_UNAVAILABLE)
  finally:
    reader.cancel()
    if frame is not None:
      frame.cancel()
    await asyncio.gather(*(task for task in (reader, frame) if task is not None), return_exceptions=True)
    try:
      if process is not None:
        with contextlib.suppress(ProcessLookupError):
          process.kill()
        await process.communicate()
    finally:
      active.discard(ws)
      await ws.close(drain=False)
  return ws


async def stop_stream(app):
  await asyncio.gather(*(ws.close(drain=False) for ws in tuple(app[ACTIVE])))


def register(app):
  app[ACTIVE] = set()
  app.on_shutdown.append(stop_stream)
  app.router.add_get("/ws/road-camera", ws_road_camera, allow_head=False)
  app.router.add_get("/ws/camera/{camera}", ws_road_camera, allow_head=False)
