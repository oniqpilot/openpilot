import asyncio
import struct
import time
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.carrot.server.features import road_camera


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


class CameraProcess:
  def __init__(self):
    self.stdout = asyncio.StreamReader()
    image = b"synthetic jpeg"
    self.stdout.feed_data(struct.pack(">I", len(image)) + image)
    self.stopped = asyncio.Event()

  def kill(self):
    self.stopped.set()

  async def communicate(self):
    assert self.stopped.is_set()


@pytest.mark.parametrize("action", ["denied", "shift", "stale", "close", "shutdown"])
def test_camera_websocket_lifecycle(monkeypatch, action):
  async def exercise():
    sm = VehicleState()
    monkeypatch.setattr(road_camera, "make_subscriber", lambda: sm)
    workers = []

    async def start():
      worker = CameraProcess()
      workers.append(worker)
      return worker

    monkeypatch.setattr(road_camera, "start_camera", start)
    if action == "denied":
      sm["carState"].vEgo = 1

    app = web.Application()
    road_camera.register(app)
    async with TestClient(TestServer(app)) as client, client.ws_connect("/ws/road-camera") as ws:
      assert (await ws.receive_json(timeout=2))["type"] == "status"
      if action == "denied":
        assert (await ws.receive_json(timeout=2))["message"] == road_camera.PARK_REQUIRED
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
        assert workers == []
        return

      assert (await ws.receive_json(timeout=2))["type"] == "status"
      assert (await ws.receive_json(timeout=2))["type"] == "guide"
      assert await ws.receive_bytes(timeout=2) == b"synthetic jpeg"
      assert len(workers) == 1
      assert not workers[0].stopped.is_set()
      if action in ("shift", "stale"):
        if action == "shift":
          sm["carState"].gearShifter = "drive"
        else:
          sm.car_age_ns = 300_000_000
        assert (await ws.receive_json(timeout=2))["message"] == road_camera.PARK_REQUIRED
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
      elif action == "close":
        await ws.close()
      else:
        await road_camera.stop_stream(app)
      await asyncio.wait_for(workers[0].stopped.wait(), timeout=2)
      assert not app[road_camera.ACTIVE]

  asyncio.run(exercise())
