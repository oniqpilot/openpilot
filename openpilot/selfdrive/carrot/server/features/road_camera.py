import asyncio
import contextlib
import math
import struct
import sys
import time
from urllib.parse import urlsplit

from aiohttp import web

from openpilot.common.road_camera_preview import calibrated_rpy, guide_geometry
from openpilot.common.vehicle_parked import preview_allowed

PARK_REQUIRED = "영상이 중지되었습니다. 차량을 완전히 정차하고 기어를 P에 놓은 뒤 다시 연결하세요."
CAMERA_UNAVAILABLE = "앞 카메라 영상을 받을 수 없습니다. 기기가 대기 중이라면 기기에서 앞 카메라 미리보기를 먼저 여세요."
PRODUCER = "openpilot.selfdrive.carrot.server.services.road_camera_jpeg"
PANDA_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
ACTIVE = web.AppKey("road_camera_active", set)


def state_is_fresh(sm, service, now_ns, max_age_ns):
  return sm.seen[service] and 0 <= now_ns - sm.logMonoTime[service] <= max_age_ns


def can_stream(sm, now_ns, boot_ns):
  # pandad publishes in boot time; hardwared and card use Python monotonic time.
  for service, clock, age in (("pandaStates", boot_ns, 500_000_000), ("deviceState", now_ns, 1_500_000_000)):
    if not state_is_fresh(sm, service, clock, age) or not sm.valid[service]:
      return False
  pandas = sm["pandaStates"]
  if not any(panda.pandaType != "unknown" for panda in pandas):
    return False

  ignition = any(panda.ignitionLine or panda.ignitionCan for panda in pandas)
  car = sm["carState"]
  if state_is_fresh(sm, "carState", now_ns, 250_000_000):
    return preview_allowed(ignition, True, sm.valid["carState"] and math.isfinite(car.vEgo), car.vEgo, car.gearShifter)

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


def refresh_gate(sm):
  sm.update(0)
  return can_stream(sm, time.monotonic_ns(), time.clock_gettime_ns(PANDA_CLOCK))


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

  ws = web.WebSocketResponse(heartbeat=3, timeout=1, max_msg_size=1024, compress=False)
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
    if not refresh_gate(sm):
      await status(ws, PARK_REQUIRED)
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

      if not refresh_gate(sm):
        await status(ws, PARK_REQUIRED)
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
        if not refresh_gate(sm):
          await status(ws, PARK_REQUIRED)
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
