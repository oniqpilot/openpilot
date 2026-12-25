"""The real diagnostic source sleeps without consumers and resumes on existing subscriptions."""
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openpilot.selfdrive.hioniq.diagnostics import DiagnosticSource
from openpilot.selfdrive.hioniq.hioniq_bridge.frame import SceneFrame
from openpilot.selfdrive.hioniq.hioniq_bridge.live import LiveSource
from openpilot.selfdrive.hioniq.stock import StockBus


class TestSourceDemand(unittest.TestCase):
  def test_idle_boot_disconnect_reconnect_and_stop(self):
    active = threading.Event()
    frames = queue.Queue()
    built = Mock()
    discarded = threading.Event()
    bus = SimpleNamespace(discard_pending=discarded.set)
    diag = SimpleNamespace(bus=bus, signal=lambda _: None, calibration=lambda _: None,
                           intent=lambda _: None, speed_bump=lambda _: None, with_next_turn=lambda nav, _: nav,
                           with_factory_limit=lambda nav, _: nav, speed_camera=lambda _: None, inputs=lambda _: {})

    def live_frames(source):
      source.diagnostics = diag
      while not source._stop.is_set():
        time.sleep(0.01)
        built()
        active.clear()  # deterministically disconnect after each frame
        yield SceneFrame(t=0, vEgo=0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=()), 1

    with tempfile.TemporaryDirectory() as directory, patch.object(LiveSource, "ticks", live_frames):
      source = DiagnosticSource(bus=Mock(), params_dir=Path(directory))
      source.active = active.is_set
      thread = threading.Thread(target=lambda: frames_from(source, frames), daemon=True)
      thread.start()
      try:
        time.sleep(0.12)
        self.assertEqual(built.call_count, 0)
        self.assertFalse(hasattr(source, "diagnostics"), "no subscriptions before the first consumer")
        active.set()
        self.assertEqual(frames.get(timeout=2).vEgo, 0)
        self.assertTrue(discarded.wait(2), "idle subscriptions are drained without building scenes")
        time.sleep(0.12)
        self.assertEqual(built.call_count, 1)
        active.set()
        frames.get(timeout=2)
        self.assertEqual(built.call_count, 2)
      finally:
        source.stop()
        thread.join(2)
      self.assertFalse(thread.is_alive(), "stop wakes the idle reader")

  def test_default_demand_keeps_recording_without_a_client(self):
    with tempfile.TemporaryDirectory() as directory:
      source = DiagnosticSource(bus=Mock(), params_dir=Path(directory))
      self.assertTrue(source.active())
      source.diagnostics = SimpleNamespace(signal=lambda _: None, calibration=lambda _: None,
                                           intent=lambda _: None, speed_bump=lambda _: None, with_next_turn=lambda nav, _: nav,
                           with_factory_limit=lambda nav, _: nav, speed_camera=lambda _: None, inputs=lambda _: {})
      frame = SceneFrame(t=0, vEgo=0, laneLines=(), laneLineProbs=(), roadEdges=(), path=(), leads=())
      with patch.object(LiveSource, "ticks", return_value=iter([(frame, 1), (frame, 2)])):
        self.assertEqual([stamp for _, stamp in source.ticks()], [1, 2])

  def test_idle_drain_reuses_all_sockets_without_decoding(self):
    bus = StockBus.__new__(StockBus)
    bus._latest, bus._can = [object(), object()], object()
    bus._messaging = SimpleNamespace(drain_sock_raw=Mock(), log_from_bytes=Mock())
    bus.road = SimpleNamespace(sockets={"video": object()}, discard=Mock())
    bus.discard_pending()
    self.assertEqual([call.args[0] for call in bus._messaging.drain_sock_raw.call_args_list],
                     [*bus._latest, bus._can, *bus.road.sockets.values()])
    bus._messaging.log_from_bytes.assert_not_called()
    bus.road.discard.assert_called_once()


def frames_from(source, frames):
  for frame, _ in source.ticks():
    frames.put(frame)
