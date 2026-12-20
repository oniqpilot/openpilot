"""Replay cluster icons from 1.0.7 route 0000001c--e3f79d2337, segment 50."""
from types import SimpleNamespace

from opendbc.car.hyundai.hyundaicanfd import CanBus, create_ccnc_copy, create_lfahda_cluster_copy, hkg_can_fd_checksum

# First 0x161 camera frame and its accepted bus-0 receipt, counter 0x36,
# monotonic 3018.567742603 and 3018.577584173 seconds.
CAMERA = bytes.fromhex('4fbd36c0000000004d131249030100400000000000204040132c030403000000')
RECEIPT = bytes.fromhex('eca536c0000000004d1312490301004000000000000060401350030402000000')
# Camera 0x1E0 at the same event. Host receipt at 3018.587669609 has
# the packer counter 5 and active HDA/LFA symbols.
LFAHDA_CAMERA = bytes.fromhex('cd5c3602008003000000000000000000')
LFAHDA_RECEIPT = bytes.fromhex('c6360582000001000000000000000000')
CAN = CanBus(None, fingerprint={0: {}, 1: {}, 2: {}})


def field(data, start, width):
  return int.from_bytes(data, 'little') >> start & ((1 << width) - 1)


def test_recorded_ccnc_active_icon_reaches_bus():
  copy = create_ccnc_copy(CAN, CAMERA, engaged=True, main_on=True, set_speed=80, lat_active=True,
                          hide_hands_off=True, hide_scc_hold=True).dat
  assert copy == RECEIPT
  assert field(copy, 224, 3) == 2
  assert copy[:2] == hkg_can_fd_checksum(0x161, None, copy).to_bytes(2, 'little')


def test_recorded_lfahda_active_symbol_and_camera_options():
  packer = SimpleNamespace(counters={0x1E0: 5})
  copy = create_lfahda_cluster_copy(packer, CAN, LFAHDA_CAMERA, True, True, True).dat
  assert copy == LFAHDA_RECEIPT
  assert field(copy, 47, 2) == 2
  assert field(copy, 30, 2) == 2
  assert field(copy, 24, 6) == field(LFAHDA_CAMERA, 24, 6)
  assert copy[:2] == hkg_can_fd_checksum(0x1E0, None, copy).to_bytes(2, 'little')
