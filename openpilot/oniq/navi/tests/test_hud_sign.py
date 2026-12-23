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
    hud_sign._can_socket.cache_clear()
    self.addCleanup(hud_sign._can_socket.cache_clear)
    with mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS):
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
    msg = event(NS, METRIC, cluster_sign(50)).as_builder().to_bytes()
    future = event(2 * NS, cluster_sign(60)).as_builder().to_bytes()
    with mock.patch.object(hud_sign.messaging, "sub_sock") as subscribe, \
         mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS):
      receive = subscribe.return_value.receive
      receive.side_effect = [msg, future, None]
      self.assertEqual(self.reader.update(), 50)
      receive.assert_called_with(non_blocking=True)
      receive.reset_mock()
      receive.side_effect = None
      receive.return_value = msg
      self.assertIsNone(self.reader.update())
      self.assertEqual(receive.call_count, hud_sign.MAX_EVENTS)
      self.assertIsNone(self.reader.limit(NS))

  def test_oversize_never_iterated(self):
    many = event(NS, *([cluster_sign(50)] * (hud_sign.MAX_FRAMES + 1))).as_builder().to_bytes()
    with mock.patch.object(hud_sign.messaging, "sub_sock") as subscribe, mock.patch.object(self.reader, "feed") as feed, \
         mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS):
      for data in (bytes(hud_sign.MAX_BYTES + 1), many):
        subscribe.return_value.receive.side_effect = [data]
        self.assertIsNone(self.reader.update())
      feed.assert_not_called()

  def test_setup_failure_abstains_for_process_lifetime(self):
    with mock.patch.object(hud_sign.messaging, "sub_sock", side_effect=hud_sign.messaging.IpcError("setup")) as subscribe, \
         mock.patch.object(hud_sign.cloudlog, "exception") as log:
      for _ in range(50):
        self.assertIsNone(hud_sign.HudSign().update())
      subscribe.assert_called_once()
      log.assert_called_once()

  def test_receive_failure_and_reentry_drop_queued_data(self):
    old = event(NS, METRIC, cluster_sign(50)).as_builder().to_bytes()
    new = event(NS + 2, METRIC, cluster_sign(60)).as_builder().to_bytes()
    with mock.patch.object(hud_sign.messaging, "sub_sock") as subscribe, \
         mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS + 1) as clock, \
         mock.patch.object(hud_sign, "report_read_failure"):
      receive = subscribe.return_value.receive
      receive.side_effect = [old, None] + [hud_sign.messaging.IpcError("read")] * 40 + [old, None, old, None, new, None]
      self.assertEqual(self.reader.update(), 50)
      for _ in range(40):
        self.assertIsNone(self.reader.update())
      self.assertIsNone(self.reader.update())
      other = hud_sign.HudSign()
      self.assertIsNone(other.update())
      clock.return_value = NS + 2
      self.assertEqual(other.update(), 60)
      subscribe.assert_called_once()

  def test_skip_empties_the_socket_and_forgets_the_sign(self):
    old = event(NS, METRIC, cluster_sign(50)).as_builder().to_bytes()
    new = event(NS + 2, METRIC, cluster_sign(60)).as_builder().to_bytes()
    with mock.patch.object(hud_sign.messaging, "sub_sock") as subscribe, \
         mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS) as clock:
      receive = subscribe.return_value.receive
      receive.side_effect = [old, None, old, None, None, old, new, None]
      self.assertEqual(self.reader.update(), 50)
      clock.return_value = NS + 1
      self.reader.skip()  # reads old and the end of the queue
      self.assertEqual(receive.call_count, 4)
      self.assertIsNone(self.reader.update())
      clock.return_value = NS + 2
      self.assertEqual(self.reader.update(), 60)
      receive.reset_mock()
      receive.side_effect, receive.return_value = None, old
      self.reader.skip()
      self.assertEqual(receive.call_count, hud_sign.MAX_EVENTS)

  def test_malformed_bytes_hide_sign_without_reopening(self):
    with mock.patch.object(hud_sign.messaging, "sub_sock") as subscribe, \
         mock.patch.object(hud_sign.time, "clock_gettime_ns", return_value=NS), \
         mock.patch.object(hud_sign, "report_read_failure") as report:
      subscribe.return_value.receive.side_effect = [b"bad", bytes(8)]
      for _ in range(2):
        self.reader.feed(event(NS, METRIC, cluster_sign(50)))
        self.assertIsNone(self.reader.update())
        self.assertIsNone(self.reader.limit(NS))
      subscribe.assert_called_once()
      self.assertEqual(report.call_count, 2)
