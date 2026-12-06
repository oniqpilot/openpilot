import asyncio
import json
import os
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from openpilot.cereal import log
from openpilot.selfdrive.hioniq import diagnostics
from openpilot.selfdrive.hioniq.diagnostics import DiagnosticBroadcaster, DiagnosticSource
from openpilot.selfdrive.hioniq.hioniq_bridge import live
from openpilot.selfdrive.hioniq.hioniq_bridge.server import play_live

CAPTURES = os.environ.get("HIONIQ_SIGNAL_CAPTURES")
HEADERS = {"Hioniq-Protocol-Min": "1", "Hioniq-Protocol-Max": "2"}


def event(service, stamp, valid=True, **values):
  msg = log.Event.new_message(logMonoTime=stamp, valid=valid)
  payload = msg.init(service)
  for key, value in values.items():
    setattr(payload, key, value)
  return msg.as_reader()


class Bus:
  def __init__(self):
    self.phase = None

  def receive(self):
    now = time.monotonic_ns()
    events = [event(service, now) for service in ("modelV2", "carState")]
    if self.phase is None:
      return events
    plan, control, calibration = self.phase
    self.phase = None
    for service, data in zip(("longitudinalPlan", "carControl", "liveCalibration"), (plan, control, calibration), strict=True):
      age_ms = data.get("age", 0)
      events.append(event(service, now - age_ms * 1_000_000, **{k: v for k, v in data.items() if k != "age"}))
    return events


def test_live_wire_states(tmp_path, monkeypatch):
  monkeypatch.setattr(live, "read_car_params", lambda _: None)
  bus = Bus()
  source = DiagnosticSource(bus=lambda _: bus, params_dir=tmp_path)
  broadcaster = DiagnosticBroadcaster("test-token")
  app = web.Application()
  app.router.add_get("/", broadcaster.handle)

  def capture(name, scene):
    if CAPTURES:
      path = Path(CAPTURES)
      path.mkdir(parents=True, exist_ok=True)
      (path / f"{name}.json").write_text(json.dumps(scene, indent=2, ensure_ascii=False) + "\n")

  async def scenario():
    async with AsyncExitStack() as stack:
      runner = web.AppRunner(app, shutdown_timeout=0.1)
      await runner.setup()
      stack.push_async_callback(runner.cleanup)
      await web.TCPSite(runner, "127.0.0.1", 0).start()
      port = runner.addresses[0][1]
      streaming = asyncio.create_task(play_live(source, broadcaster))
      try:
        async with aiohttp.ClientSession() as client:
          base = f"http://127.0.0.1:{port}/"
          url = base + "?token=test-token"
          for endpoint, headers, expected in (
            (base, HEADERS, 401),
            (url, {"Hioniq-Protocol-Min": "1"}, 400),
            (url, {"Hioniq-Protocol-Min": "3", "Hioniq-Protocol-Max": "4"}, 426),
          ):
            with pytest.raises(aiohttp.WSServerHandshakeError) as error:
              await client.ws_connect(endpoint, headers=headers)
            assert error.value.status == expected
          async with (
            client.ws_connect(url) as old,
            client.ws_connect(url, headers=HEADERS) as new,
            client.ws_connect(url, headers={**HEADERS, "Hioniq-Protocol-Max": "1"}) as v1,
          ):
            assert broadcaster.count == 3
            assert "Hioniq-Protocol" not in old._response.headers
            assert v1._response.headers["Hioniq-Protocol"] == "1"
            assert "Hioniq-Capabilities" not in v1._response.headers
            assert new._response.headers["Hioniq-Protocol"] == "2"
            assert new._response.headers["Hioniq-Capabilities"] == "plannerSignal.v1, cameraCalibration.v1"
            for sock in (old, v1):
              scene = await sock.receive_json(timeout=2)
              assert scene["version"] == 1
              assert {"plannerSignal", "cameraCalibration"}.isdisjoint(scene)
            assert (await new.receive_json(timeout=2))["version"] == 2

            first_tick = (await new.receive_json(timeout=2))["t"]
            for name, plan, control, calibration, observation, request, cal_state, percent in (
              ("stale", {"age": 1100}, {"age": 1200}, {"age": 3100}, None, None, None, None),
              ("stale-control", {"trafficState": 1, "age": 250}, {"age": 1100},
               {"calPerc": 30, "age": 500}, "unknown", "unknown", "uncalibrated", 30),
              ("red-uncontrolled", {"signalObservationColor": 1, "trafficState": 1, "age": 120}, {"age": 200},
               {"calPerc": 42, "age": 360}, "red", "uncontrolled", "uncalibrated", 42),
              ("green", {"signalObservationColor": 2}, {},
               {"calStatus": "calibrated", "calPerc": 100}, "green", "none", "calibrated", 100),
              ("mixed-controlled", {"signalObservationColor": 3, "trafficState": 1}, {"longActive": True},
               {"calStatus": "recalibrating", "calPerc": 25}, "mixed", "controlled", "recalibrating", 25),
              ("unknown-control", {"signalObservationColor": 9, "trafficState": 1}, {"valid": False},
               {"calStatus": "invalid", "calPerc": 100}, "unknown", "unknown", "invalid", None),
              ("paused", {"signalDetectionSuspended": True, "signalObservationColor": 1, "trafficState": 1}, {},
               {"calPerc": 0}, "paused", "none", "uncalibrated", 0),
              ("future-control", {"signalObservationColor": 1, "trafficState": 1}, {"age": -300, "longActive": True},
               {"calPerc": 55}, "red", "uncontrolled", "uncalibrated", 55),
              ("invalid", {"valid": False}, {}, {"calPerc": -1}, None, None, None, None),
            ):
              bus.phase = (plan, control, calibration)
              async with asyncio.timeout(2):
                while True:
                  scene = await new.receive_json()
                  signal, camera = scene.get("plannerSignal", {}), scene.get("cameraCalibration", {})
                  state = (signal.get("observation"), signal.get("stopRequest"), camera.get("status"), camera.get("percent"))
                  if bus.phase is None and scene["t"] > first_tick and state == (observation, request, cal_state, percent):
                    break
              first_tick = scene["t"]
              assert {"target", "distanceM", "direction"}.isdisjoint(signal)
              assert ("controlAgeMs" in signal) == (request in ("controlled", "uncontrolled"))
              if signal:
                assert plan.get("age", 0) <= signal["ageMs"] < 1000
              if camera:
                assert calibration.get("age", 0) <= camera["ageMs"] < 3000
              if name == "red-uncontrolled":
                assert signal["controlAgeMs"] == signal["ageMs"] + 80
                assert camera["ageMs"] == signal["ageMs"] + 240
              capture(name, scene)
              if name == "red-uncontrolled":
                async with asyncio.timeout(2):
                  legacy = await old.receive_json()
                  while legacy["t"] < scene["t"]:
                    legacy = await old.receive_json()
                  assert legacy["version"] == 1
                  assert {"plannerSignal", "cameraCalibration"}.isdisjoint(legacy)
                  capture("legacy", legacy)
      finally:
        source.stop()
        await streaming
        await broadcaster.close()

  asyncio.run(scenario())


def test_diagnostics_expire_at_serialization():
  from openpilot.selfdrive.hioniq.diagnostics import CameraCalibration, DiagnosticFrame, PlannerSignal

  tick = time.monotonic_ns()
  frame = DiagnosticFrame(0, 0, (), (), (), (), (),
                          planner_signal=PlannerSignal(tick - 1_000_000_000, "red", True, (tick, True)),
                          camera_calibration=CameraCalibration(tick - 3_000_000_000, "calibrated", 100))
  assert json.loads(frame.to_json())["version"] == 1
  expired = json.loads(replace(frame, protocol=2).to_json())
  assert expired["version"] == 2
  assert {"plannerSignal", "cameraCalibration"}.isdisjoint(expired)


def test_future_control_does_not_block_current_samples_or_mature(monkeypatch):
  start = 10_000_000_000
  now = start
  monkeypatch.setattr(diagnostics, "time", SimpleNamespace(monotonic_ns=lambda: now))
  batches = iter([
    [event("longitudinalPlan", start, trafficState=1), event("carControl", start + 300_000_000, longActive=True)],
    [event("carControl", start + 50_000_000, longActive=False)],
  ])
  state = diagnostics.Diagnostics(SimpleNamespace(receive=lambda: next(batches)))
  state.receive()
  assert state.signal(now).to_wire(now)["stopRequest"] == "unknown"
  now = start + 50_000_000
  state.receive()
  assert state.signal(now).to_wire(now)["stopRequest"] == "uncontrolled"
  now = start + 300_000_000
  assert state.signal(now).to_wire(now)["stopRequest"] == "uncontrolled"
