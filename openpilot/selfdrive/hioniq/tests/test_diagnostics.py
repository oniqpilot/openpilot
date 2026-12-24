"""diagnostics.py on stock: extrinsicsCalibration (12.16's liveCalibration) through StockAdapter into the v2 payload."""
import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from openpilot.cereal import messaging
from openpilot.oniq.navi.bump_display import BUMP_MAX_AGE_NS, BumpDisplay
from openpilot.oniq.navi.turn_display import TURN_MAX_AGE_NS
from openpilot.oniq.voice_indicator import VoiceIndicator
from openpilot.selfdrive.hioniq import diagnostics, stock
from openpilot.selfdrive.hioniq.diagnostics import CALIBRATION_TTL_MS, DiagnosticFrame, Diagnostics, DiagnosticSource
from openpilot.selfdrive.hioniq.frame_log import wire_json
from openpilot.selfdrive.hioniq.hioniq_bridge.nav import Nav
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


def next_turn_event(t_ns: int, direction: str = "right", distance: float = 187.26, valid: bool = True, shown: bool = True, error: str = ""):
  msg = messaging.new_message("oniqNavi", valid=valid, logMonoTime=t_ns)
  msg.oniqNavi.enabled = True
  msg.oniqNavi.error = error
  turn = msg.oniqNavi.turnPreview
  turn.valid, turn.direction, turn.distance = shown, direction, distance
  return messaging.log_from_bytes(msg.to_bytes())


class TestNextTurn(unittest.TestCase):
  def nav(self, held: Nav | None = None, age_ns: int = 0, **event) -> Nav | None:
    stamp = time.monotonic_ns()
    diag = Diagnostics(ListBus([next_turn_event(stamp, **event)]))
    diag.receive()
    return diag.with_next_turn(held, stamp + age_ns)

  def test_side_and_distance(self):
    self.assertEqual(self.nav(), Nav(maneuver="right", distance=187.3))
    self.assertEqual(self.nav(direction="left", distance=40.0), Nav(maneuver="left", distance=40.0))
    self.assertEqual(self.nav(distance=-8.0), Nav(maneuver="right", distance=0.0))  # in the crossing

  def test_limit_and_road_name_stay(self):
    held = Nav(speedLimit=60, roadName="road", remainingDistanceM=900)
    self.assertEqual(self.nav(held), replace(held, maneuver="right", distance=187.3))

  def test_another_source_with_a_maneuver_wins(self):
    held = Nav(maneuver="straight", distance=420.0, speedLimit=60)
    self.assertIs(self.nav(held), held)

  def test_stale_passed_withdrawn_or_broken_is_not_sent(self):
    held = Nav(speedLimit=60)
    self.assertIsNotNone(self.nav(held, age_ns=TURN_MAX_AGE_NS).maneuver)
    for event in ({"age_ns": TURN_MAX_AGE_NS + 1}, {"age_ns": -1}, {"distance": -10.1}, {"distance": 1001.0}, {"distance": float("nan")},
                  {"shown": False}, {"valid": False}, {"error": "x"}):
      with self.subTest(event):
        self.assertIs(self.nav(held, **event), held)
        self.assertIsNone(self.nav(None, **event))
    self.assertIsNone(Diagnostics(ListBus([])).with_next_turn(None, time.monotonic_ns()))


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

  def test_ticks_carry_the_next_turn_on_every_wire_and_in_the_frame_log(self):
    stock.install()
    d = Path(self.enterContext(tempfile.TemporaryDirectory()))
    bus = LiveCalibrationBus()
    receive = bus.receive
    bus.receive = lambda: receive() + bus.adapter.adapt([next_turn_event(time.monotonic_ns())])
    source = DiagnosticSource(bus=lambda addr: bus, params_dir=d, display_path=d / "display")
    ticks = source.ticks()
    try:
      frame, tick_ns = next(ticks)
    finally:
      source.stop()
      ticks.close()
    for body in (replace(frame, protocol=1).to_json(), replace(frame, protocol=2).to_json(tick_ns), wire_json(frame, tick_ns)):
      self.assertEqual(json.loads(body)["nav"], {"maneuver": "right", "distance": 187.3})

  def test_an_error_in_the_next_turn_does_not_end_the_frames(self):
    stock.install()
    d = Path(self.enterContext(tempfile.TemporaryDirectory()))
    bus = LiveCalibrationBus()
    receive = bus.receive
    bus.receive = lambda: receive() + bus.adapter.adapt([next_turn_event(time.monotonic_ns())])
    source = DiagnosticSource(bus=lambda addr: bus, params_dir=d, display_path=d / "display")
    ticks = source.ticks()
    with patch.object(diagnostics, "preview_turn", side_effect=RuntimeError("boom")) as broken, patch.object(diagnostics, "cloudlog") as cloudlog:
      try:
        frames = [next(ticks)[0] for _ in range(3)]
      finally:
        source.stop()
        ticks.close()
    self.assertEqual(broken.call_count, 3)
    cloudlog.exception.assert_called_once()
    for frame in frames:
      self.assertIsNone(frame.nav)
      self.assertIsNotNone(frame.camera_calibration)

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
