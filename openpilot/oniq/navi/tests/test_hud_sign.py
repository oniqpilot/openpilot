"""Ioniq 9 sign fallback on the HUD. No navigation publisher or vehicle required."""
from unittest import TestCase, mock

from openpilot.oniq.navi import hud_sign
from openpilot.oniq.navi.tests.helpers import NS, can_event, cluster_sign, hda, status_sign

METRIC = (0x1AA, bytes(16), 0)
IMPERIAL = (0x1AA, bytes(3) + b"\x40" + bytes(12), 0)


def event(t, *frames, valid=True):
  msg = can_event(t, frames).as_builder()
  msg.valid = valid
  return msg.as_reader()


class TestHudSign(TestCase):
  def setUp(self):
    with mock.patch.object(hud_sign.messaging, "sub_sock"):
      self.reader = hud_sign.HudSign()

  def test_loss_and_expiry_without_can(self):
    self.reader.feed(event(NS, METRIC, cluster_sign(50)))
    self.reader.feed(event(NS + NS // 2, METRIC, status_sign(60)))
    self.assertEqual(self.reader.limit(2 * NS), 50)
    self.assertEqual(self.reader.limit(2 * NS + 1), 60)
    self.reader.feed(event(3 * NS, METRIC))
    self.assertIsNone(self.reader.limit(3 * NS))

  def test_clear_and_sentinels(self):
    for blank in (0, 127):
      self.reader.feed(event(NS, METRIC, status_sign(60), cluster_sign(50)))
      self.reader.feed(event(NS, cluster_sign(blank)))
      self.assertIsNone(self.reader.limit(NS))
    self.reader.feed(event(3 * NS, METRIC, status_sign(255)))
    self.assertIsNone(self.reader.limit(3 * NS))

  def test_wrong_bus_length_hda_and_invalid_event(self):
    addr, data, _ = cluster_sign(50)
    self.reader.feed(event(NS, METRIC, (addr, data, 130), (addr, data, 2), (addr, data[:-1], 0),
                           status_sign(60, bus=0), status_sign(60, size=8), hda(limit=50)))
    self.assertIsNone(self.reader.limit(NS))
    self.reader.feed(event(NS, cluster_sign(60), valid=False))
    self.assertIsNone(self.reader.limit(NS))

  def test_units_future_rollback_and_expiry(self):
    self.reader.feed(event(NS, cluster_sign(50)))
    self.assertIsNone(self.reader.limit(NS))
    self.reader.feed(event(NS, IMPERIAL))
    self.assertIsNone(self.reader.limit(NS))
    self.reader.feed(event(2 * NS, METRIC, cluster_sign(60)))
    self.assertIsNone(self.reader.limit(NS))
    self.reader.feed(event(NS, cluster_sign(50)))
    self.assertEqual(self.reader.limit(2 * NS), 60)
    self.reader.feed(event(4 * NS, cluster_sign(50)))
    self.assertIsNone(self.reader.limit(4 * NS))

  def test_bounded_nonblocking_receive(self):
    msg = event(NS, METRIC, cluster_sign(50))
    with mock.patch.object(hud_sign.messaging, "recv_one_or_none", side_effect=[msg, event(2 * NS, cluster_sign(60)), None]), \
         mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS):
      self.assertEqual(self.reader.update(), 50)
    with mock.patch.object(hud_sign.messaging, "recv_one_or_none", return_value=msg) as receive:
      self.assertIsNone(self.reader.update())
      self.assertEqual(receive.call_count, 24)
