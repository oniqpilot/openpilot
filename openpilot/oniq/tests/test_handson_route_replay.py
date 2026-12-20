"""Replay the 2026-12-20 cluster warning through host and Panda safety code."""
import unittest

from opendbc.car.hyundai.hyundaicanfd import CanBus, create_ccnc_copy, hkg_can_fd_checksum
from opendbc.safety.tests import test_hyundai_canfd_angle as angle
from opendbc.safety.tests.libsafety import libsafety_py

# Route 0000001b--f694f17e79, segment 10, monotonic 677.712846889.
# Camera frame and rejected host copy share counter 0x54.
CAMERA = bytes.fromhex('436754c0000000006d0ff2c82301004080000000300040421337030402000000')
RECORDED_COPY = bytes.fromhex('974454c0000000006d0ff2c82301004000000000000060421341030402000000')


def checksum(data):
  data = bytearray(data)
  data[:2] = hkg_can_fd_checksum(0x161, None, data).to_bytes(2, 'little')
  return bytes(data)


def field(data, start, mask):
  return (int.from_bytes(data, 'little') >> start) & mask


class TestHandsOnRouteReplay(unittest.TestCase):
  def setUp(self):
    # Reuse the normal angle/longitudinal fixture to initialize the complete
    # safety hooks with live camera MAIN and engaged controls.
    self.fixture = angle.TestHyundaiCanfdAngleSteeringLong('test_cluster_copy')
    self.fixture.setUp()
    self.addCleanup(self.fixture.tearDown)
    self.fixture._engage()

  def copy(self, camera):
    return create_ccnc_copy(CanBus(None, fingerprint={0: {}, 1: {}, 2: {}}), camera, engaged=True, main_on=True,
                            set_speed=65, lat_active=True, hide_hands_off=True).dat

  def tx(self, data):
    return self.fixture._tx(libsafety_py.make_CANPacket(0x161, 0, data))

  def test_recorded_copy_is_valid_and_accepted(self):
    self.assertEqual(checksum(CAMERA), CAMERA)
    self.assertEqual(checksum(RECORDED_COPY), RECORDED_COPY)
    self.assertEqual(self.copy(CAMERA), RECORDED_COPY)
    angle.deliver_cluster(self.fixture.safety, CAMERA)
    self.assertTrue(self.tx(RECORDED_COPY))

  def test_collision_warning_keeps_its_chime(self):
    camera = bytearray(CAMERA)
    camera[3] |= 1  # FCA warning at DBC bit 24, alongside the red hands-on prompt.
    camera = checksum(camera)
    copy = self.copy(camera)
    self.assertEqual(field(copy, 24, 7), 1)
    self.assertEqual(field(copy, 134, 31), 0)
    self.assertEqual(field(copy, 164, 15), 3)
    angle.deliver_cluster(self.fixture.safety, camera)

    muted = bytearray(copy)
    muted[20] &= 0x0F
    self.assertFalse(self.tx(checksum(muted)))
    self.assertTrue(self.tx(copy))

  def test_107_mixed_hold_prompt_chime(self):
    # Installed 1.0.7 route 0000001c--e3f79d2337 segment42, monotonic2578.260573900.
    camera = bytes.fromhex('0b10cdc0000000000d14f2c8030000408000000530004042132c030402000000')
    recorded = bytes.fromhex('31b2cdc0000000000d14f2c80300004000000000300060421350030402000000')
    self.assertEqual(checksum(camera), camera)
    self.assertEqual(checksum(recorded), recorded)
    bus = CanBus(None, fingerprint={0: {}, 1: {}, 2: {}})
    for hold in (False, True):
      for collision_bit in (None, 24, 27, 42, 51, 54, 57, 60):
        with self.subTest(hold=hold, collision_bit=collision_bit):
          source = bytearray(camera)
          if collision_bit is not None:
            source[collision_bit // 8] |= 1 << (collision_bit % 8)
          source = checksum(source)
          copy = create_ccnc_copy(bus, source, engaged=True, main_on=True, set_speed=80, lat_active=True,
                                  hide_hands_off=True, hide_scc_hold=hold).dat
          self.assertEqual(field(copy, 164, 15), 0 if hold and collision_bit is None else 3)
          self.assertEqual(field(copy, 152, 31), 0 if hold else 5)
          angle.deliver_cluster(self.fixture.safety, source)
          self.assertTrue(self.tx(copy))
          if collision_bit is not None or not hold:
            forged = bytearray(copy)
            forged[20] &= 15
            angle.deliver_cluster(self.fixture.safety, source)
            self.assertFalse(self.tx(checksum(forged)))
          if hold and collision_bit is None:
            retained_hold = bytearray(copy)
            retained_hold[19] = (retained_hold[19] & 0xE0) | 5
            angle.deliver_cluster(self.fixture.safety, source)
            self.assertFalse(self.tx(checksum(retained_hold)))

  def test_invalid_checksum_is_rejected(self):
    angle.deliver_cluster(self.fixture.safety, CAMERA)
    corrupt = bytearray(RECORDED_COPY)
    corrupt[0] ^= 1
    self.assertFalse(self.tx(bytes(corrupt)))
