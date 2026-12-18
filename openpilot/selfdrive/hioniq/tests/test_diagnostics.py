"""diagnostics.py on stock: extrinsicsCalibration (12.16's liveCalibration) through StockAdapter into the v2 payload."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.selfdrive.hioniq.diagnostics import CALIBRATION_TTL_MS, DiagnosticFrame, Diagnostics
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


if __name__ == "__main__":
  unittest.main()
