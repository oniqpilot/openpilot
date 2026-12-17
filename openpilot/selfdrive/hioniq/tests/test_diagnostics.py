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
# intent.control per test_live_wire_states phase: from carControl alone, whatever the signal's stop request.
INTENT_CONTROL = {"stale-control": "unknown", "red-uncontrolled": "uncontrolled", "green": "uncontrolled",
                  "mixed-controlled": "controlled", "unknown-control": "unknown", "paused": "uncontrolled",
                  "future-control": "uncontrolled"}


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
  (tmp_path / "SignalAssistMode").write_text("1")  # detector on: "unknown" means not seen (mode 0 is "off", below)
  source = DiagnosticSource(bus=lambda _: bus, params_dir=tmp_path, display_path=tmp_path / "display.json")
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
            assert new._response.headers["Hioniq-Capabilities"] == "plannerSignal.v1, cameraCalibration.v1, intent.v1"
            for sock in (old, v1):
              scene = await sock.receive_json(timeout=2)
              assert scene["version"] == 1
              assert {"plannerSignal", "cameraCalibration", "intent"}.isdisjoint(scene)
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
              intent = scene.get("intent", {})
              assert bool(intent) == bool(signal)
              if intent:
                assert intent["stop"] == "none" and intent["stopReason"] == "none"
                assert intent["control"] == INTENT_CONTROL[name]
                assert intent["stopGapM"] == 5.5 and "slowdown" not in intent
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
                  assert {"plannerSignal", "cameraCalibration", "intent"}.isdisjoint(legacy)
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


def intent_state(tmp_path, *events, gap=None):
  if gap is not None:
    (tmp_path / "StopDistanceCarrot").write_text(gap)
  state = diagnostics.Diagnostics(SimpleNamespace(receive=lambda: list(events)), tmp_path)
  state.receive()
  return state


def radar(stamp, status=True, v_lead=0.0, valid=True):
  msg = log.Event.new_message(logMonoTime=stamp, valid=valid)
  lead = msg.init("radarState").leadOne
  lead.status, lead.vLead = status, v_lead
  return msg.as_reader()


@pytest.mark.parametrize("plan, lead, stop, reason", [
  ({"xState": 2}, None, "none", "none"),
  ({"xState": 3, "trafficState": 1}, None, "stopping", "model"),
  ({"xState": 6}, None, "stopping", "model"),
  ({"xState": 5}, None, "stopped", "model"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 0.4}, "stopping", "lead"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 1.5}, "stopping", "lead"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 8.0}, "none", "none"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 0.0, "status": False}, "none", "none"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 0.0, "valid": False}, "none", "none"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 0.0, "age_ms": 1000}, "none", "none"),
  # the scene drops radar older than live.LIMITS_NS (0.5 s); so does the lead stop
  ({"xState": 0, "hasLead": True}, {"v_lead": 0.0, "age_ms": 480}, "stopping", "lead"),
  ({"xState": 0, "hasLead": True}, {"v_lead": 0.0, "age_ms": 750}, "none", "none"),
  ({"xState": 0, "hasLead": True}, None, "none", "none"),
  ({"xState": 0}, {"v_lead": 0.0}, "none", "none"),
  ({"xState": 2, "hasLead": True}, {"v_lead": 0.0}, "none", "none"),
])
def test_intent_stop_state_and_reason(tmp_path, plan, lead, stop, reason):
  now = time.monotonic_ns()
  events = [event("longitudinalPlan", now - 50_000_000, **plan), event("carControl", now - 20_000_000, longActive=True)]
  if lead is not None:
    age = lead.pop("age_ms", 30)
    events.append(radar(now - age * 1_000_000, **lead))
  state = intent_state(tmp_path, *events)
  wire = state.intent(now).to_wire(now)
  assert (wire["stop"], wire["stopReason"], wire["control"]) == (stop, reason, "controlled")
  assert wire["schemaVersion"] == 1 and 50 <= wire["ageMs"] < 1000


@pytest.mark.parametrize("source, target, expected", [
  ("vturn", 45, {"reason": "curve", "targetKmh": 45}),
  ("hda_curve", 60, {"reason": "curve", "targetKmh": 60}),
  ("curve:v", 50, {"reason": "curve", "targetKmh": 50}),
  ("hda_section", 80, {"reason": "section", "targetKmh": 80}),
  ("section", 100, {"reason": "section", "targetKmh": 100}),
  ("cam", 50, {"reason": "camera", "targetKmh": 50}),
  ("road", 60, {"reason": "road", "targetKmh": 60}),
  ("bump", 30, {"reason": "bump", "targetKmh": 30}),
  ("hda_bump:n", 30, {"reason": "bump", "targetKmh": 30}),
  ("school", 30, {"reason": "school", "targetKmh": 30}),
  ("atc", 40, {"reason": "turn", "targetKmh": 40}),
  ("atc2", 35, {"reason": "turn", "targetKmh": 35}),
  ("turn:c", 25, {"reason": "turn", "targetKmh": 25}),
  ("atc", 250, None),
  ("road", 0, None),
  ("gas", 70, None),
  ("model", 30, None),
])
def test_intent_slowdown_from_carrot(tmp_path, source, target, expected):
  now = time.monotonic_ns()
  state = intent_state(tmp_path, event("longitudinalPlan", now, xState=2),
                       event("carrotMan", now - 100_000_000, desiredSource=source, desiredSpeed=target))
  slowdown = state.intent(now).to_wire(now).get("slowdown")
  if expected is None:
    assert slowdown is None
  else:
    assert {k: slowdown[k] for k in ("reason", "targetKmh")} == expected and 100 <= slowdown["ageMs"] < 1000


def test_intent_expires_and_drops_stale_parts(tmp_path):
  now = time.monotonic_ns()
  state = intent_state(tmp_path, event("longitudinalPlan", now, xState=3),
                       event("carControl", now, longActive=False),
                       event("carrotMan", now, desiredSource="vturn", desiredSpeed=40))
  intent = state.intent(now)
  assert intent.to_wire(now)["control"] == "uncontrolled"
  later = now + 1_000_000_000
  assert intent.to_wire(later) is None
  # a fresh plan with a stale controller and navi sample: control unknown, no slowdown
  state.samples["longitudinalPlan"] = event("longitudinalPlan", later, xState=3)
  wire = state.intent(later).to_wire(later)
  assert wire["control"] == "unknown" and "slowdown" not in wire
  assert intent_state(tmp_path, event("longitudinalPlan", now, valid=False)).intent(now) is None


@pytest.mark.parametrize("gap, adjust, expected_gap, expected_adjust", [
  (None, None, 5.5, None), ("600", "-150", 6.0, -1.5), ("450\n", "250", 4.5, 2.5),
  ("5000", "-900", 5.5, None), ("x", "y", 5.5, None),
])
def test_intent_stop_params_from_params(tmp_path, gap, adjust, expected_gap, expected_adjust):
  if adjust is not None:
    (tmp_path / "TrafficStopDistanceAdjust").write_text(adjust)
  now = time.monotonic_ns()
  wire = intent_state(tmp_path, event("longitudinalPlan", now, xState=3), gap=gap).intent(now).to_wire(now)
  assert wire["stopGapM"] == expected_gap
  assert wire.get("stopAdjustM") == expected_adjust


def test_intent_stop_params_are_reread_at_most_every_five_seconds(tmp_path):
  now = time.monotonic_ns()
  state = intent_state(tmp_path, event("longitudinalPlan", now, xState=3), gap="600")
  assert state.stop_params(now) == (6.0, None)
  (tmp_path / "StopDistanceCarrot").write_text("700")
  (tmp_path / "TrafficStopDistanceAdjust").write_text("-150")
  assert state.stop_params(now + 4_000_000_000) == (6.0, None)
  assert state.stop_params(now + 5_000_000_000) == (7.0, -1.5)


@pytest.mark.parametrize("plan, hold, age_ms, stop, reason", [
  ({"xState": 5}, 1, 30, "stopped", "hold"),
  ({"xState": 5}, 2, 30, "stopped", "hold"),
  ({"xState": 5}, 0, 30, "stopped", "model"),
  # a carState the scene no longer uses (over 1 s) says nothing about the hold
  ({"xState": 5}, 1, 1100, "stopped", "model"),
  # the red-signal guard owns the stop (planner publishes e2eStopped with trafficState red): not a hold
  ({"xState": 5, "trafficState": 1}, 1, 30, "stopped", "model"),
  ({"xState": 5, "trafficState": 2}, 1, 30, "stopped", "hold"),
  # soft hold only renames a standstill; a planned approach stays the model's
  ({"xState": 3}, 1, 30, "stopping", "model"),
])
def test_intent_soft_hold_is_not_a_model_stop(tmp_path, plan, hold, age_ms, stop, reason):
  now = time.monotonic_ns()
  state = intent_state(tmp_path, event("longitudinalPlan", now - 50_000_000, **plan),
                       event("carState", now - age_ms * 1_000_000, softHoldActive=hold))
  wire = state.intent(now).to_wire(now)
  assert (wire["stop"], wire["stopReason"]) == (stop, reason)


def test_live_source_reads_stop_params_from_its_params_dir(tmp_path, monkeypatch):
  monkeypatch.setattr(live, "read_car_params", lambda _: None)
  (tmp_path / "StopDistanceCarrot").write_text("700")
  (tmp_path / "TrafficStopDistanceAdjust").write_text("-200")
  now = time.monotonic_ns()
  plan = event("longitudinalPlan", now, xState=3)
  source = DiagnosticSource(bus=lambda _: SimpleNamespace(receive=lambda: [plan]), params_dir=tmp_path)
  source._bus(source.addr).receive()
  wire = source.diagnostics.intent(now).to_wire(now)
  assert (wire["stopGapM"], wire["stopAdjustM"]) == (7.0, -2.0)


def test_radar_samples_still_reach_the_scene(tmp_path):
  now = time.monotonic_ns()
  lead = radar(now)
  state = diagnostics.Diagnostics(SimpleNamespace(receive=lambda: [lead, event("longitudinalPlan", now)]), tmp_path)
  assert state.receive() == [lead]
  assert state.samples["radarState"] is lead


INTENT_PHASES = {
  # name: (plan, control, lead, carrot)
  "intent-model-stopping": ({"xState": 3, "trafficState": 1}, True, None, None),
  "intent-red-stopping": ({"xState": 3, "trafficState": 1, "signalObservationColor": 1}, True, None, None),
  "intent-model-stopped": ({"xState": 5, "trafficState": 1}, True, None, None),
  "intent-uncontrolled-stopping": ({"xState": 3, "trafficState": 1}, False, None, None),
  "intent-lead-stopping": ({"xState": 0, "hasLead": True}, True, 0.2, None),
  "intent-curve": ({"xState": 2}, True, None, ("vturn", 45)),
  "intent-section": ({"xState": 2}, True, None, ("hda_section", 80)),
  "intent-cruise": ({"xState": 2}, True, None, ("road", 250)),
  "intent-soft-hold": ({"xState": 5}, True, None, None),
  # The 2026-12-10 20:55 stop: no detector (SignalAssistMode 0), carrot's model stop at standstill.
  "intent-off-model-stopped": ({"xState": 5, "trafficState": 1}, True, None, None),
  # Display-only detector (SignalAssistMode 3) sees red; the planner has no colour of its own in this mode.
  "intent-display-red-stopped": ({"xState": 5, "trafficState": 1}, True, None, None),
}
# phases where the driver's soft hold is on (carState.softHoldActive)
SOFT_HOLD_PHASES = {"intent-soft-hold"}
# SignalAssistMode per phase; the rest run with the detector on (1).
SIGNAL_MODE_PHASES = {"intent-off-model-stopped": "0", "intent-display-red-stopped": "3"}


@pytest.mark.parametrize("name", INTENT_PHASES)
def test_intent_wire_captures(tmp_path, name):
  """Whole v2 frames as the device serializes them; HIONIQ_SIGNAL_CAPTURES saves them as the app's parser fixtures."""
  from openpilot.selfdrive.hioniq.diagnostics import DiagnosticFrame

  plan, long_active, lead, carrot = INTENT_PHASES[name]
  now = time.monotonic_ns()
  events = [event("longitudinalPlan", now - 40_000_000, **plan), event("carControl", now - 20_000_000, longActive=long_active)]
  if lead is not None:
    events.append(radar(now - 30_000_000, v_lead=lead))
  if carrot is not None:
    events.append(event("carrotMan", now - 60_000_000, desiredSource=carrot[0], desiredSpeed=carrot[1]))
  if name in SOFT_HOLD_PHASES:
    events.append(event("carState", now - 25_000_000, softHoldActive=1))
  (tmp_path / "StopDistanceCarrot").write_text("550")
  (tmp_path / "TrafficStopDistanceAdjust").write_text("-150")
  (tmp_path / "SignalAssistMode").write_text(SIGNAL_MODE_PHASES.get(name, "1"))
  if name == "intent-display-red-stopped":
    write_display(tmp_path / "display.json", now - 300_000_000, "red")
  state = diagnostics.Diagnostics(SimpleNamespace(receive=lambda: events), tmp_path, tmp_path / "display.json")
  state.receive()
  frame = DiagnosticFrame(0, 0, (), (), (), (), (), planner_signal=state.signal(now), intent=state.intent(now), protocol=2)
  scene = json.loads(frame.to_json())
  intent = scene["intent"]
  expected = {"intent-off-model-stopped": "off", "intent-red-stopping": "red", "intent-display-red-stopped": "red"}
  assert scene["plannerSignal"]["observation"] == expected.get(name, "unknown")
  assert scene["version"] == 2 and intent["schemaVersion"] == 1
  assert intent["stopGapM"] == 5.5 and intent["stopAdjustM"] == -1.5
  assert ("slowdown" in intent) == (name in ("intent-curve", "intent-section"))
  assert (intent["stopReason"] == "hold") == (name in SOFT_HOLD_PHASES)
  if CAPTURES:
    path = Path(CAPTURES)
    path.mkdir(parents=True, exist_ok=True)
    (path / f"{name}.json").write_text(json.dumps(scene, indent=2, ensure_ascii=False) + "\n")


FRONT_BOX = [640, 250, 680, 270]  # inside signal_start_guard.SignalStartGuard.front
SIDE_BOX = [20, 250, 60, 270]  # a lamp at the image edge, not ahead


def write_display(path, stamp_ns, *states, box=FRONT_BOX, session="observer"):
  """A packet as signal_display.publish_display writes it."""
  tracks = [{"id": i + 1, "box": [box[0] + 60 * i, box[1], box[2] + 60 * i, box[3]], "state": s, "age": 0, "raw": s}
            for i, s in enumerate(states)]
  path.write_text(json.dumps({"version": 1, "stream": "road", "size": [1344, 760], "frame_id": 100,
                              "timestamp": stamp_ns / 1e9, "session": session, "engine": "legacy", "tracks": tracks}))


def signal_state(tmp_path, mode, now, display=None, **plan):
  if mode is not None:
    (tmp_path / "SignalAssistMode").write_text(mode)
  if display is not None:
    write_display(tmp_path / "display.json", now - display[0], *display[1:])
  events = [event("longitudinalPlan", now - 40_000_000, **plan), event("carControl", now - 20_000_000, longActive=True)]
  state = diagnostics.Diagnostics(SimpleNamespace(receive=lambda: events), tmp_path, tmp_path / "display.json")
  state.receive()
  return state


@pytest.mark.parametrize("mode", [None, "0", "4", "-1", "x", ""])
def test_no_detector_sends_off_with_the_model_stop(tmp_path, mode):
  now = time.monotonic_ns()
  state = signal_state(tmp_path, mode, now, display=(100_000_000, "red"), trafficState=1, signalObservationColor=1,
                       signalDetectionSuspended=True)
  wire = state.signal(now).to_wire(now)
  # off wins over paused and over any colour: nothing looked at the signal. The stop request stays the planner's.
  assert (wire["observation"], wire["stopRequest"]) == ("off", "controlled")


def test_no_detector_never_opens_the_display_file(tmp_path, monkeypatch):
  def fail(*_):
    raise AssertionError("display endpoint read with the detector off")
  monkeypatch.setattr(diagnostics.DisplayColour, "read", fail)
  now = time.monotonic_ns()
  assert signal_state(tmp_path, "0", now, trafficState=1).signal(now).observation == "off"


@pytest.mark.parametrize("display,expected", [
  (None, "unknown"),  # detector on, no packet: not seen
  ((100_000_000, "red"), "red"),
  ((600_000_000, "green"), "green"),
  ((100_000_000, "red", "green"), "mixed"),
  ((100_000_000, "unknown"), "unknown"),
  ((700_000_000, "red"), "unknown"),  # older than the planner's own observation limit: no current colour
  ((-100_000_000, "red"), "unknown"),  # from the future
])
def test_display_only_mode_reports_the_detector_colour(tmp_path, display, expected):
  now = time.monotonic_ns()
  state = signal_state(tmp_path, "3", now, display=display, trafficState=1)
  wire = state.signal(now).to_wire(now)
  assert (wire["observation"], wire["stopRequest"]) == (expected, "controlled")


def test_detector_colour_carries_its_own_age_and_expires(tmp_path):
  """A display colour is as old as its camera frame, not the 40 ms-old plan, and expires on the wire."""
  now = time.monotonic_ns()
  state = signal_state(tmp_path, "3", now, display=(600_000_000, "red"), trafficState=1)
  signal = state.signal(now)
  fresh = signal.to_wire(now)
  assert (fresh["observation"], fresh["ageMs"]) == ("red", 600)
  assert fresh["controlAgeMs"] >= 600
  stale = signal.to_wire(now + 100_000_000)  # the same frame serialized later: the packet is now 700 ms old
  assert (stale["observation"], stale["ageMs"], stale["stopRequest"]) == ("unknown", 140, "controlled")
  # The planner's own colour keeps the plan's age.
  planned = signal_state(tmp_path, "1", now, display=(600_000_000, "red"), signalObservationColor=2).signal(now)
  assert (planned.to_wire(now)["observation"], planned.to_wire(now)["ageMs"]) == ("green", 40)
  assert planned.to_wire(now + 100_000_000)["observation"] == "green"


def test_display_colour_counts_only_lamps_ahead(tmp_path):
  now = time.monotonic_ns()
  state = signal_state(tmp_path, "3", now)
  write_display(tmp_path / "display.json", now - 100_000_000, "red", box=SIDE_BOX)
  assert state.signal(now).observation == "unknown"


def test_planner_colour_wins_and_paused_still_shows_with_a_detector(tmp_path):
  now = time.monotonic_ns()
  green = signal_state(tmp_path, "1", now, display=(100_000_000, "red"), signalObservationColor=2)
  assert green.signal(now).observation == "green"
  # Modes 1/2 publish no colour while not engaged; the display endpoint fills that gap as in mode 3.
  disengaged = signal_state(tmp_path, "1", now, display=(100_000_000, "red"))
  assert disengaged.signal(now).observation == "red"
  paused = signal_state(tmp_path, "3", now, display=(100_000_000, "red"), signalDetectionSuspended=True)
  assert paused.signal(now).observation == "paused"


def test_signal_mode_is_reread_at_most_every_second(tmp_path):
  now = time.monotonic_ns()
  state = signal_state(tmp_path, "0", now, trafficState=1)
  assert state.signal(now).observation == "off"
  (tmp_path / "SignalAssistMode").write_text("3")
  assert state.signal(now + 900_000_000).observation == "off"
  assert state.signal(now + 1_000_000_000).observation == "unknown"


def test_bridge_frame_carries_off_signal_and_intent_together(tmp_path, monkeypatch):
  """The 20:55 case through the bridge's own source: the model stop travels as intent, the signal as off."""
  from openpilot.selfdrive.hioniq import bridged

  monkeypatch.setattr(live, "read_car_params", lambda _: None)
  (tmp_path / "SignalAssistMode").write_text("0")

  class StoppedBus:
    def receive(self):
      now = time.monotonic_ns()
      return [event("modelV2", now), event("carState", now),
              event("longitudinalPlan", now - 40_000_000, xState=5, trafficState=1),
              event("carControl", now - 20_000_000, longActive=True)]

  source = DiagnosticSource(bus=lambda _: StoppedBus(), params_dir=tmp_path, display_path=tmp_path / "display.json")
  assert "DiagnosticSource(params_dir=params_dir" in Path(bridged.__file__).read_text()  # what the device runs
  frames = source.ticks()
  try:
    frame, _ = next(frames)
    frame, _ = next(frames)
  finally:
    source.stop()
  v2 = json.loads(replace(frame, protocol=2).to_json())
  assert v2["version"] == 2
  assert (v2["plannerSignal"]["observation"], v2["plannerSignal"]["stopRequest"]) == ("off", "controlled")
  assert (v2["intent"]["stop"], v2["intent"]["stopReason"], v2["intent"]["control"]) == ("stopped", "model", "controlled")
  v1 = json.loads(frame.to_json())
  assert v1["version"] == 1 and {"plannerSignal", "cameraCalibration", "intent"}.isdisjoint(v1)
