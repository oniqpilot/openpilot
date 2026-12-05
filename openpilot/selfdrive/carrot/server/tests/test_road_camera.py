import asyncio
import errno
import os
from dataclasses import asdict
import hmac
import math
import struct
import time
from textwrap import dedent
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.cereal import car
from openpilot.common.road_camera_pairing import FAILURES_PARAM, PAIRING_PARAM, RoadCameraPairing, pairing_time_ns
from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.selfdrive.carrot.server.features import road_camera
from openpilot.selfdrive.carrot.server.services.params import set_param_value
from openpilot.selfdrive.carrot.server.services.road_camera_jpeg import encode_frame


class VehicleState:
  def __init__(self):
    self.seen = dict.fromkeys(("carState", "pandaStates", "deviceState"), True)
    self.valid = {**self.seen, "liveCalibration": False}
    self.alive = {"liveCalibration": False}
    self.values = {
      "carState": SimpleNamespace(vEgo=0.0, gearShifter="park"),
      "deviceState": SimpleNamespace(started=True, deviceType="mici"),
      "pandaStates": [SimpleNamespace(pandaType="tres", ignitionLine=True, ignitionCan=False)],
      "roadCameraState": SimpleNamespace(sensor="os04c10"),
    }
    self.car_age_ns = 0
    self.update(0)

  def __getitem__(self, key):
    return self.values[key]

  def update(self, _timeout):
    self.logMonoTime = dict.fromkeys(self.seen, time.monotonic_ns())
    self.logMonoTime["carState"] -= self.car_age_ns
    self.logMonoTime["pandaStates"] = time.clock_gettime_ns(road_camera.PANDA_CLOCK)


@pytest.mark.parametrize("speed,gear,valid,age,allowed", [
  (0, "park", True, 0, True),
  (0.01, "park", True, 0, False),
  (0, "drive", True, 0, False),
  (0, "park", False, 0, False),
  (0, "park", True, 300_000_000, False),
  (0, "park", True, -1, False),
  (float("-inf"), "park", True, 0, False),
])
def test_gate(speed, gear, valid, age, allowed):
  sm = VehicleState()
  now = sm.logMonoTime["carState"]
  sm["carState"].vEgo = speed
  sm["carState"].gearShifter = gear
  sm.valid["carState"] = valid
  sm.logMonoTime["carState"] -= age
  assert road_camera.can_stream(sm, now, sm.logMonoTime["pandaStates"]) is allowed


@pytest.mark.parametrize("speed,valid,age,allowed", [
  (0.5, True, 0, True),
  (0.51, True, 0, False),
  (1., False, 0, True),
  (1., True, 300_000_000, True),
])
def test_mock_gate(speed, valid, age, allowed):
  sm = VehicleState()
  sm["carState"].gearShifter = "unknown"
  sm["carState"].vEgo = speed
  sm.valid["carState"] = valid
  sm.car_age_ns = age
  sm.update(0)
  assert road_camera.can_stream(sm, sm.logMonoTime["deviceState"], sm.logMonoTime["pandaStates"], unrecognized=True) is allowed
  assert not road_camera.can_stream(sm, sm.logMonoTime["deviceState"], sm.logMonoTime["pandaStates"] + 600_000_000, unrecognized=True)


def test_idle_needs_current_device_and_ignition_evidence():
  sm = VehicleState()
  now = sm.logMonoTime["deviceState"]
  boot = sm.logMonoTime["pandaStates"]
  sm.seen["carState"] = False
  assert not road_camera.can_stream(sm, now, sm.logMonoTime["pandaStates"])
  sm["pandaStates"][0].ignitionLine = False
  assert not road_camera.can_stream(sm, now, sm.logMonoTime["pandaStates"])
  sm["deviceState"].started = False
  assert road_camera.can_stream(sm, now, sm.logMonoTime["pandaStates"])
  assert not road_camera.can_stream(sm, now, boot + 600_000_000)
  sm.seen["pandaStates"] = False
  assert not road_camera.can_stream(sm, now, sm.logMonoTime["pandaStates"])


@pytest.mark.parametrize("fault", ["device-stale", "device-invalid", "panda-unknown", "panda-invalid"])
def test_vehicle_evidence_rejects_unsafe_state(fault):
  sm = VehicleState()
  now = sm.logMonoTime["deviceState"]
  boot = sm.logMonoTime["pandaStates"]
  assert road_camera.can_stream(sm, now, boot)
  if fault == "device-stale":
    sm.logMonoTime["deviceState"] -= 1_600_000_000
  elif fault == "device-invalid":
    sm.valid["deviceState"] = False
  elif fault == "panda-unknown":
    sm["pandaStates"][0].pandaType = "unknown"
  else:
    sm.valid["pandaStates"] = False
  assert not road_camera.can_stream(sm, now, boot)


def test_encode_padded_nv12():
  width, height, stride = 1344, 760, 1408
  uv_offset = stride * 768
  pixels = bytearray(uv_offset + stride * (height // 2))
  y = np.ndarray((height, stride), dtype=np.uint8, buffer=pixels)
  y[:, :width // 2] = 64
  y[:, width // 2:width] = 192
  uv = np.ndarray((height // 2, stride), dtype=np.uint8, buffer=pixels, offset=uv_offset)
  uv[:, :width] = 128
  jpeg = encode_frame(SimpleNamespace(width=width, height=height, stride=stride, uv_offset=uv_offset, data=pixels))
  img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
  assert img.shape == (434, 768, 3)
  assert np.allclose(img[217, 100], 56, atol=4)
  assert np.allclose(img[217, 700], 205, atol=4)


class MemoryParams(dict):
  def put(self, key, value):
    self[key] = value


@pytest.fixture
def pairing_store(monkeypatch):
  params = MemoryParams()
  monkeypatch.setattr(road_camera, "pairing_params", lambda: params)
  return params


def enable_pairing(params, now_ns=None):
  now_ns = pairing_time_ns() if now_ns is None else now_ns
  pairing = RoadCameraPairing.issue(now_ns, True)
  params.put(PAIRING_PARAM, asdict(pairing))
  return pairing


async def read_challenge(ws):
  challenge = await ws.receive_json(timeout=2)
  assert challenge["type"] == "challenge"
  nonce = challenge["nonce"]
  assert len(bytes.fromhex(nonce)) == 32
  return nonce


async def send_proof(ws, pin, nonce):
  proof = hmac.digest(pin.encode("ascii"), nonce.encode("ascii"), "sha256").hex()
  await ws.send_json({"type": "proof", "proof": proof})


def test_no_opt_in_expiry_wrong_pin_and_lockout(pairing_store, monkeypatch):
  async def exercise():
    app = web.Application()
    road_camera.register(app)
    protocols = (road_camera.PROTOCOL,)
    async with TestClient(TestServer(app)) as client:
      async def forbidden(offered=protocols, path="/ws/road-camera"):
        with pytest.raises(WSServerHandshakeError) as exc:
          await client.ws_connect(path, protocols=offered)
        assert exc.value.status == 403

      await forbidden()
      await forbidden(path="/ws/camera/road")
      await forbidden(path="/ws/camera/wide")
      enable_pairing(pairing_store, now_ns=pairing_time_ns() - 601_000_000_000)
      await forbidden()
      correct = enable_pairing(pairing_store)
      with monkeypatch.context() as patch:
        patch.setattr(RoadCameraPairing, "owner_alive", lambda _: False)
        await forbidden()
      await forbidden(())
      await forbidden(("road-camera-v1", "pin-0000"))
      assert FAILURES_PARAM not in pairing_store
      wrong_pin = "0001" if correct.pin == "0000" else "0000"
      for attempt in range(1, 6):
        async with client.ws_connect("/ws/road-camera", protocols=protocols) as ws:
          await send_proof(ws, wrong_pin, await read_challenge(ws))
          assert (await ws.receive_json(timeout=2))["message"] == road_camera.PAIRING_REQUIRED
        assert pairing_store[FAILURES_PARAM]["count"] == attempt
      await forbidden()
      assert road_camera.available_pairing(pairing_store) is None
      new_pairing = enable_pairing(pairing_store)
      assert road_camera.available_pairing(pairing_store) == new_pairing

  asyncio.run(exercise())


def test_replayed_proof_is_rejected_and_viewer_consumes_pin(monkeypatch, pairing_store):
  async def exercise():
    pairing = enable_pairing(pairing_store)
    monkeypatch.setattr(road_camera, "make_subscriber", VehicleState)
    monkeypatch.setattr(road_camera, "start_camera", start_fake_camera)
    app = web.Application()
    road_camera.register(app)
    protocols = (road_camera.PROTOCOL,)
    async with TestClient(TestServer(app)) as client:
      async with client.ws_connect("/ws/road-camera", protocols=protocols) as ws:
        captured_nonce = await read_challenge(ws)
      # The grant is still available, but the same response cannot authenticate a new connection.
      async with client.ws_connect("/ws/road-camera", protocols=protocols) as ws:
        assert await read_challenge(ws) != captured_nonce
        await send_proof(ws, pairing.pin, captured_nonce)
        assert (await ws.receive_json(timeout=2))["message"] == road_camera.PAIRING_REQUIRED
      async with client.ws_connect("/ws/road-camera", protocols=protocols) as ws:
        nonce = await read_challenge(ws)
        await send_proof(ws, pairing.pin, nonce)
        assert (await ws.receive_json(timeout=2))["type"] == "status"
        assert pairing_store[FAILURES_PARAM]["session"] == "viewing"
        # A second proof on the same connection ends it instead of authenticating again.
        await send_proof(ws, pairing.pin, nonce)
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
      assert pairing_store[FAILURES_PARAM]["session"] == "finished"
      with pytest.raises(WSServerHandshakeError) as exc:
        await client.ws_connect("/ws/road-camera", protocols=protocols)
      assert exc.value.status == 403
      rotated = pairing.after_session(pairing_store)
      assert rotated.pin != pairing.pin and rotated.generation != pairing.generation
      assert rotated.expires_ns == pairing.expires_ns
      pairing_store.put(PAIRING_PARAM, asdict(rotated))
      async with client.ws_connect("/ws/road-camera", protocols=protocols) as ws:
        await send_proof(ws, pairing.pin, await read_challenge(ws))
        assert (await ws.receive_json(timeout=2))["message"] == road_camera.PAIRING_REQUIRED
      async with client.ws_connect("/ws/road-camera", protocols=protocols) as ws:
        await send_proof(ws, rotated.pin, await read_challenge(ws))
        assert (await ws.receive_json(timeout=2))["type"] == "status"

  asyncio.run(exercise())


def test_waiting_for_proof_does_not_reserve_viewer(monkeypatch, pairing_store):
  async def exercise():
    pairing = enable_pairing(pairing_store)
    monkeypatch.setattr(road_camera, "make_subscriber", VehicleState)
    monkeypatch.setattr(road_camera, "start_camera", start_fake_camera)
    app = web.Application()
    road_camera.register(app)
    protocols = (road_camera.PROTOCOL,)
    async with TestClient(TestServer(app)) as client, client.ws_connect("/ws/road-camera", protocols=protocols) as waiting:
      waiting_nonce = await read_challenge(waiting)
      assert not app[road_camera.ACTIVE]
      async with client.ws_connect("/ws/road-camera", protocols=protocols) as viewer:
        await send_proof(viewer, pairing.pin, await read_challenge(viewer))
        assert (await viewer.receive_json(timeout=2))["type"] == "status"
        assert (await viewer.receive_json(timeout=2))["type"] == "status"
        assert (await viewer.receive_json(timeout=2))["type"] == "guide"
        assert await viewer.receive_bytes(timeout=2) == b"synthetic jpeg"
        assert len(app[road_camera.ACTIVE]) == 1

        await send_proof(waiting, pairing.pin, waiting_nonce)
        assert (await waiting.receive_json(timeout=2))["message"] == road_camera.PAIRING_REQUIRED
        assert (await waiting.receive(timeout=2)).type == WSMsgType.CLOSE
        assert len(app[road_camera.ACTIVE]) == 1

  asyncio.run(exercise())


@pytest.mark.parametrize("interrupted", [True, False])
def test_restart_finishes_interrupted_session_but_preserves_lockout(pairing_store, interrupted):
  async def exercise():
    pairing = enable_pairing(pairing_store)
    record = {"generation": pairing.generation, **({"session": "viewing"} if interrupted else {"count": 5})}
    pairing_store.put(FAILURES_PARAM, record)
    # Restart without calling the previous application's socket cleanup.
    app = web.Application()
    road_camera.register(app)
    async with TestClient(TestServer(app)) as client:
      assert road_camera.available_pairing(pairing_store) is None
      renewed = pairing.after_session(pairing_store)
      if interrupted:
        assert pairing_store[FAILURES_PARAM]["session"] == "finished"
        assert renewed.pin != pairing.pin
        assert renewed.expires_ns == pairing.expires_ns
        pairing_store.put(PAIRING_PARAM, asdict(renewed))
        async with client.ws_connect("/ws/road-camera", protocols=(road_camera.PROTOCOL,)) as ws:
          assert await read_challenge(ws)
      else:
        assert pairing_store[FAILURES_PARAM] == record
        assert renewed is pairing

  asyncio.run(exercise())


class CameraProcess:
  def __init__(self):
    self.stdout = asyncio.StreamReader()
    image = b"synthetic jpeg"
    self.stdout.feed_data(struct.pack(">I", len(image)) + image)
    self.stopped = asyncio.Event()
    self.reaped = False

  def kill(self):
    self.stopped.set()

  async def communicate(self):
    assert self.stopped.is_set()
    self.reaped = True


async def start_fake_camera(_camera):
  return CameraProcess()


@pytest.mark.parametrize("camera", ["road", "wide"])
@pytest.mark.parametrize("action", ["denied", "shift", "stale", "ignition", "revoked", "expiry", "close", "shutdown"])
def test_camera_websocket_lifecycle(monkeypatch, pairing_store, action, camera):
  async def exercise():
    sm = VehicleState()
    sm.valid["liveCalibration"] = sm.alive["liveCalibration"] = True
    sm.values["liveCalibration"] = SimpleNamespace(calStatus="calibrated", rpyCalib=(0, 0.08, 0))
    pairing = enable_pairing(pairing_store)
    protocols = (road_camera.PROTOCOL,)
    monkeypatch.setattr(road_camera, "make_subscriber", lambda: sm)
    workers = []

    async def start(_camera):
      worker = CameraProcess()
      workers.append(worker)
      return worker

    monkeypatch.setattr(road_camera, "start_camera", start)
    if action == "denied":
      sm["carState"].vEgo = 1

    app = web.Application()
    road_camera.register(app)
    async with TestClient(TestServer(app)) as client, client.ws_connect(f"/ws/camera/{camera}", protocols=protocols) as ws:
      await send_proof(ws, pairing.pin, await read_challenge(ws))
      assert (await ws.receive_json(timeout=2))["type"] == "status"
      if action == "denied":
        assert (await ws.receive_json(timeout=2))["message"] == road_camera.PARK_REQUIRED
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
        assert workers == []
        return

      assert (await ws.receive_json(timeout=2))["type"] == "status"
      guide = await ws.receive_json(timeout=2)
      assert guide["type"] == "guide"
      assert guide["camera"] == camera
      if camera == "road":
        assert guide["top"] < guide["target"] < guide["bottom"]
        intrinsics = DEVICE_CAMERAS["mici", "os04c10"].fcam
        horizon = 0.5 - (intrinsics.focal_length / intrinsics.height) * math.tan(0.08)
        assert guide["horizon"] == pytest.approx([horizon, horizon])
      assert await ws.receive_bytes(timeout=2) == b"synthetic jpeg"
      assert len(workers) == 1
      assert not workers[0].stopped.is_set()
      if action in ("shift", "stale", "ignition", "revoked", "expiry"):
        if action == "shift":
          sm["carState"].gearShifter = "drive"
        elif action == "stale":
          sm.car_age_ns = 300_000_000
        elif action == "ignition":
          sm["pandaStates"][0].ignitionLine = False
        elif action == "revoked":
          pairing_store.pop(PAIRING_PARAM)
        else:
          current_clock = pairing_time_ns()
          monkeypatch.setattr(road_camera, "pairing_time_ns", lambda: current_clock + 601_000_000_000)
        expected = road_camera.PAIRING_REQUIRED if action in ("revoked", "expiry") else road_camera.PARK_REQUIRED
        assert (await ws.receive_json(timeout=2))["message"] == expected
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
      elif action == "close":
        await ws.close()
      else:
        await road_camera.stop_stream(app)
      await asyncio.wait_for(workers[0].stopped.wait(), timeout=2)
      assert not app[road_camera.ACTIVE]

  asyncio.run(exercise())


@pytest.mark.parametrize("camera", ["road", "wide"])
@pytest.mark.parametrize("moving_at_start", [False, True])
def test_mock_stream_warns_and_stops_on_movement(monkeypatch, pairing_store, camera, moving_at_start):
  async def exercise():
    sm = VehicleState()
    sm["carState"].gearShifter = "unknown"
    sm.valid["carState"] = moving_at_start
    sm["carState"].vEgo = 0.51
    pairing = enable_pairing(pairing_store)
    monkeypatch.setattr(road_camera, "make_subscriber", lambda: sm)
    monkeypatch.setattr(road_camera, "start_camera", start_fake_camera)
    app = web.Application()
    with pytest.warns(web.NotAppKeyWarning):
      app["params"] = {"CarParams": car.CarParams.new_message(brand="mock").to_bytes()}
    road_camera.register(app)
    async with TestClient(TestServer(app)) as client, client.ws_connect(f"/ws/camera/{camera}", protocols=(road_camera.PROTOCOL,)) as ws:
      await send_proof(ws, pairing.pin, await read_challenge(ws))
      assert (await ws.receive_json(timeout=2))["unrecognized"] is True
      if moving_at_start:
        denied = await ws.receive_json(timeout=2)
        assert (denied["message"], denied["unrecognized"]) == (road_camera.STOP_REQUIRED, True)
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
        return
      assert (await ws.receive_json(timeout=2))["unrecognized"] is True
      assert (await ws.receive_json(timeout=2))["unrecognized"] is True
      assert await ws.receive_bytes(timeout=2) == b"synthetic jpeg"
      sm.valid["carState"] = True
      sm["carState"].vEgo = 0.51
      assert (await ws.receive_json(timeout=2))["message"] == road_camera.STOP_REQUIRED
      assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE

  asyncio.run(exercise())


@pytest.mark.parametrize("key", [PAIRING_PARAM, FAILURES_PARAM])
def test_generic_web_params_cannot_write_pairing(key):
  with pytest.raises(ValueError, match="controlled internally"):
    set_param_value(key, {})


@pytest.mark.parametrize("wide_state", ["streaming", "timeout", "launch-error"])
def test_switch_camera_keeps_pairing_and_reaps_previous_worker(monkeypatch, pairing_store, wide_state):
  async def exercise():
    sm = VehicleState()
    monkeypatch.setattr(road_camera, "make_subscriber", lambda: sm)
    monkeypatch.setattr(road_camera, "FRAME_TIMEOUT", 0.25)
    pairing = enable_pairing(pairing_store)
    workers = []

    async def start(camera):
      if workers:
        assert workers[-1][1].reaped
      if camera == road_camera.Camera.WIDE and wide_state == "launch-error":
        raise OSError(errno.EAGAIN, "temporary producer launch failure")
      worker = CameraProcess()
      if camera == road_camera.Camera.WIDE and wide_state == "timeout":
        worker.stdout = asyncio.StreamReader()
      workers.append((camera, worker))
      return worker

    monkeypatch.setattr(road_camera, "start_camera", start)
    app = web.Application()
    road_camera.register(app)
    async with TestClient(TestServer(app)) as client:
      with pytest.raises(WSServerHandshakeError) as bad_path:
        await client.ws_connect("/ws/camera/driver", protocols=(road_camera.PROTOCOL,))
      assert bad_path.value.status == 404
      async with client.ws_connect("/ws/road-camera", protocols=(road_camera.PROTOCOL,)) as ws:
        await send_proof(ws, pairing.pin, await read_challenge(ws))
        assert (await ws.receive_json(timeout=2))["type"] == "status"
        assert (await ws.receive_json(timeout=2))["camera"] == "road"
        assert (await ws.receive_json(timeout=2))["camera"] == "road"
        assert await ws.receive_bytes(timeout=2)

        await ws.send_json({"type": "switch", "camera": "wide"})
        assert (await ws.receive_json(timeout=2))["camera"] == "wide"
        if wide_state != "streaming":
          assert await ws.receive_json(timeout=2) == {
            "type": "status", "message": road_camera.WIDE_UNAVAILABLE, "camera": "wide", "state": "unavailable",
          }
          assert workers[-1][1].reaped
          assert pairing_store[FAILURES_PARAM]["session"] == "viewing"
          assert len(app[road_camera.ACTIVE]) == 1
        else:
          assert await ws.receive_json(timeout=2) == {"type": "guide", "camera": "wide", "unrecognized": False}
          assert await ws.receive_bytes(timeout=2)

        await ws.send_json({"type": "switch", "camera": "road"})
        assert (await ws.receive_json(timeout=2))["camera"] == "road"
        assert (await ws.receive_json(timeout=2))["camera"] == "road"
        assert await ws.receive_bytes(timeout=2)
        await ws.send_json({"type": "switch", "camera": ["driver"]})
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
        expected = ["road", "road"] if wide_state == "launch-error" else ["road", "wide", "road"]
        assert [camera for camera, _ in workers] == expected
        assert all(worker.reaped for _, worker in workers)
        assert pairing_store[FAILURES_PARAM]["session"] == "finished"

  asyncio.run(exercise())


@pytest.mark.parametrize(("camera", "stream"), [
  (road_camera.Camera.ROAD, "VISION_STREAM_ROAD"),
  (road_camera.Camera.WIDE, "VISION_STREAM_WIDE_ROAD"),
])
def test_producer_subscribes_to_requested_vision_stream(monkeypatch, tmp_path, camera, stream):
  # Inject only at the VisionIPC boundary inside the real producer subprocess.
  (tmp_path / "sitecustomize.py").write_text(
    dedent("""\
      import msgq.visionipc

      def record_subscription(name, stream, conflate):
        print(name, stream.name, conflate)
        raise SystemExit(0)

      msgq.visionipc.VisionIpcClient = record_subscription
    """),
    encoding="utf-8",
  )
  paths = [str(tmp_path), os.environ.get("PYTHONPATH", "")]
  monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, paths)))

  async def exercise():
    process = await road_camera.start_camera(camera)
    try:
      stdout, _ = await asyncio.wait_for(process.communicate(), timeout=10)
      assert process.returncode == 0
      assert stdout.decode().strip() == f"camerad {stream} True"
    finally:
      if process.returncode is None:
        await road_camera.stop_camera(process, None)

  asyncio.run(exercise())
