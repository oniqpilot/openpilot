"""diagnostics.py on stock: extrinsicsCalibration (12.16's liveCalibration) through StockAdapter into the v2 payload."""
import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.oniq.navi.bump_display import BUMP_MAX_AGE_NS, BumpDisplay
from openpilot.oniq.voice_indicator import VoiceIndicator
from openpilot.selfdrive.hioniq import stock
from openpilot.selfdrive.hioniq.diagnostics import CALIBRATION_TTL_MS, DiagnosticFrame, Diagnostics, DiagnosticSource
from openpilot.selfdrive.hioniq.stock import StockAdapter

MS = 1_000_000


def calibration_event(t_ns: int, status: str = "calibrated", percent: int = 100, valid: bool = True):
  msg = messaging.new_message("extrinsicsCalibration", valid=valid, logMonoTime=t_ns)
  msg.extrinsicsCalibration.calStatus = status
  msg.extrinsicsCalibration.calPerc = percent
  return messaging.log_from_bytes(msg.to_bytes())


class ListBus:
  def __init__(self, events):
    self.events = events

  def receive(self):
    events, self.events = self.events, []
    return StockAdapter().adapt(events)


def v2_payload(calibration, now_ns: int) -> dict:
  frame = DiagnosticFrame(t=1.0, vEgo=10.0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=(),
                          camera_calibration=calibration, protocol=2)
  return json.loads(frame.to_json(now_ns))


class TestCalibration(unittest.TestCase):
  def setUp(self):
    self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

  def diagnostics(self, *events):
    diag = Diagnostics(ListBus(list(events)), self.dir, self.dir / "display")
    diag.receive()
    return diag

  def test_valid_stock_calibration_reaches_the_v2_payload(self):
    t = time.monotonic_ns() - 10 * MS
    diag = self.diagnostics(calibration_event(t, "recalibrating", 42))
    body = v2_payload(diag.calibration(t + 10 * MS), t + 500 * MS)
    self.assertEqual(body["version"], 2)
    self.assertEqual(body["cameraCalibration"], {"schemaVersion": 1, "ageMs": 500, "status": "recalibrating", "percent": 42})

  def test_it_expires_when_stale(self):
    t = time.monotonic_ns() - 10 * MS
    calibration = self.diagnostics(calibration_event(t)).calibration(t + 10 * MS)
    self.assertIn("cameraCalibration", v2_payload(calibration, t + (CALIBRATION_TTL_MS - 1) * MS))
    self.assertNotIn("cameraCalibration", v2_payload(calibration, t + CALIBRATION_TTL_MS * MS))

  def test_an_invalid_message_or_none_sends_nothing(self):
    t = time.monotonic_ns() - 10 * MS
    self.assertIsNone(self.diagnostics(calibration_event(t, valid=False)).calibration(t + 10 * MS))
    self.assertIsNone(self.diagnostics().calibration(t + 10 * MS))
    self.assertNotIn("cameraCalibration", v2_payload(None, t))

  def test_invalid_status_carries_no_percent(self):
    t = time.monotonic_ns() - 10 * MS
    calibration = self.diagnostics(calibration_event(t, "invalid", 80)).calibration(t + 10 * MS)
    self.assertEqual(v2_payload(calibration, t + 20 * MS)["cameraCalibration"]["percent"], None)


class TestSpeedBump(unittest.TestCase):
  def test_stock_navi_to_v2_wire(self):
    stamp = time.monotonic_ns()
    for valid, on_path, distance, recognized in (
      (True, True, 26.5, True), (False, True, 26.5, False), (True, False, 26.5, False),
      (True, True, -1, False), (True, True, 301, False), (True, True, float("nan"), False),
    ):
      with self.subTest(valid=valid, on_path=on_path, distance=distance):
        msg = messaging.new_message("oniqNavi", valid=valid, logMonoTime=stamp)
        nav = msg.oniqNavi
        nav.enabled = True
        nav.guidance.valid, nav.guidance.state = True, 1
        nav.bump.valid, nav.bump.distance, nav.bump.onPath = True, distance, on_path
        diag = Diagnostics(ListBus([messaging.log_from_bytes(msg.to_bytes())]))
        self.assertEqual(diag.receive(), [])
        self.assertIsNone(diag.speed_bump(stamp - 1))
        self.assertIsNone(diag.speed_bump(stamp + BUMP_MAX_AGE_NS + 1))

        frame = DiagnosticFrame(t=1.0, vEgo=10.0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=(),
                                speed_bump=diag.speed_bump(stamp), protocol=2)
        expected = {"distance": distance, "state": "recognized", "source": "map"} if recognized else None
        self.assertEqual(json.loads(frame.to_json(stamp)).get("speedBump"), expected)
        self.assertNotIn("speedBump", json.loads(frame.to_json(stamp + BUMP_MAX_AGE_NS + 1)))
        self.assertNotIn("speedBump", json.loads(replace(frame, protocol=1).to_json(stamp)))
        if recognized:
          slowing = replace(frame, speed_bump=(stamp, BumpDisplay(distance, slowing=True)))
          self.assertEqual(json.loads(slowing.to_json(stamp))["speedBump"]["state"], "slowing")
          camera = replace(frame, speed_bump=(stamp, BumpDisplay(distance, source="camera")))
          self.assertEqual(json.loads(camera.to_json(stamp))["speedBump"]["source"], "camera")


class LiveCalibrationBus:
  """Stock carState, modelV2 and extrinsicsCalibration stamped now on every receive, through the adapter (StockBus's shape)."""

  def __init__(self) -> None:
    self.adapter = StockAdapter()

  def receive(self):
    now = time.monotonic_ns()
    events = []
    for which in ("carState", "modelV2", "extrinsicsCalibration"):
      msg = messaging.new_message(which, valid=True, logMonoTime=now)
      if which == "extrinsicsCalibration":
        msg.extrinsicsCalibration.calStatus = "calibrated"
        msg.extrinsicsCalibration.calPerc = 100
      events.append(messaging.log_from_bytes(msg.to_bytes()))
    return self.adapter.adapt(events)


class TestLiveSource(unittest.TestCase):
  """The live path, not a hand-built frame: DiagnosticSource.ticks puts the calibration on each frame it yields."""

  def test_ticks_carry_the_stock_calibration_to_the_v2_payload(self):
    stock.install()
    d = Path(self.enterContext(tempfile.TemporaryDirectory()))
    source = DiagnosticSource(bus=lambda addr: LiveCalibrationBus(), params_dir=d, display_path=d / "display")
    ticks = source.ticks()
    try:
      frame, tick_ns = next(ticks)
    finally:
      source.stop()
      ticks.close()
    self.assertIsInstance(frame, DiagnosticFrame)
    self.assertIsNotNone(frame.camera_calibration)
    body = json.loads(replace(frame, protocol=2).to_json(tick_ns + 100 * MS))
    self.assertEqual(body["cameraCalibration"]["status"], "calibrated")
    self.assertEqual(body["cameraCalibration"]["percent"], 100)
    self.assertNotIn("cameraCalibration", json.loads(replace(frame, protocol=2).to_json(tick_ns + CALIBRATION_TTL_MS * MS + MS)))

  def test_ticks_carry_voice_relay_only_on_the_v2_wire(self):
    stock.install()
    d = Path(self.enterContext(tempfile.TemporaryDirectory()))
    status = d / "voice"
    status.write_text(f"P {time.monotonic_ns()} 0\n")
    source = DiagnosticSource(bus=lambda addr: LiveCalibrationBus(), params_dir=d, display_path=d / "display")
    source.voice_indicator = VoiceIndicator(status)
    ticks = source.ticks()
    try:
      frame, _ = next(ticks)
    finally:
      source.stop()
      ticks.close()
    self.assertNotIn("voiceRelayPulse", json.loads(frame.to_json()))
    self.assertNotIn("voiceRelay", json.loads(frame.to_json()))
    self.assertEqual(json.loads(replace(frame, protocol=2).to_json())["voiceRelay"], "paused")
    self.assertFalse(json.loads(replace(frame, protocol=2).to_json())["voiceRelayPulse"])
    awake = json.loads(replace(frame, protocol=2, voice_relay="awake", voice_relay_pulse=True).to_json())
    self.assertEqual(awake["voiceRelay"], "awake")
    self.assertTrue(awake["voiceRelayPulse"])
    hidden = json.loads(replace(frame, protocol=2, voice_relay="", voice_relay_pulse=True).to_json())
    self.assertNotIn("voiceRelay", hidden)
    self.assertNotIn("voiceRelayPulse", hidden)


if __name__ == "__main__":
  unittest.main()
