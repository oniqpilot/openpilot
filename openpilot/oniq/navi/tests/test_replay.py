"""replay: segments are one drive, so `can` logged after a segment's last carState reaches the next segment's first."""
import unittest
from types import SimpleNamespace
from unittest import mock

from openpilot.oniq.navi import replay
from openpilot.oniq.navi.tests.helpers import (NS, camera_value, can_event, car_state_event, hda, position, profile,
                                               segment)

PATH = 8
LIVE = [hda(), position()]


class TestReplay(unittest.TestCase):
  def test_can_after_a_segments_last_car_state_reaches_the_next_segment(self):
    t = 100 * NS
    ms = 1_000_000
    logs = {
      "a": [can_event(t, [segment(1, PATH)] + LIVE), car_state_event(t + 5 * ms),
            can_event(t + 10 * ms, [profile(camera_value(50), 300, PATH)] + LIVE), car_state_event(t + 15 * ms),
            can_event(t + 20 * ms, [segment(2, PATH)] + LIVE)],  # route reset, logged after a's last carState
      "b": [car_state_event(t + 25 * ms), car_state_event(t + 35 * ms)],
    }
    with mock.patch.object(replay, "read_log", side_effect=lambda p: SimpleNamespace(events=logs[p])):
      rows = list(replay.run(["a", "b"]))
    self.assertEqual(len(rows), 4)
    before, first_b = rows[1][2], rows[2][2]
    self.assertEqual((before.segment_state, before.camera.kph), (1, 50))
    self.assertEqual(first_b.segment_state, 2)
    self.assertIsNone(first_b.camera)


if __name__ == "__main__":
  unittest.main()
