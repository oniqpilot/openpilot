#!/usr/bin/env python3
"""Panda checks for the Ioniq 9 (HyundaiFlags.ANGLE_CONTROL) on the camera-SCC harness.

Every test here fails on release 0086f812 (2026.12.15), which accepted LFA_ALT (0xCB) unchecked, ignored
torque violations, sent any cruise button and let a sent SCC_CONTROL (0x1A0) grant controls_allowed.
"""
import binascii
import math
import unittest

from opendbc.car.hyundai.values import HyundaiSafetyFlags
from opendbc.car.structs import CarParams
from opendbc.safety.tests.common import CANPackerPanda
from opendbc.safety.tests.libsafety import libsafety_py

# The Ioniq 9 as fingerprinted on 2026-12-13 (safetyParam 157) plus the new angle flag
TORQUE_PARAM = (HyundaiSafetyFlags.EV_GAS | HyundaiSafetyFlags.LONG | HyundaiSafetyFlags.CAMERA_SCC |
                HyundaiSafetyFlags.CANFD_LKA_STEERING | HyundaiSafetyFlags.CANFD_LKA_STEERING_ALT)
ANGLE_PARAM = TORQUE_PARAM | HyundaiSafetyFlags.CANFD_ANGLE_STEERING

# safety_hyundai_canfd.h: HYUNDAI_IONIQ_9 vehicle model and ISO 11270 limits
SLIP_FACTOR = -0.0005358728631328634
STEER_RATIO = 16.02
WHEELBASE = 3.13
MAX_LAT = 3.0 + 9.81 * 0.06


def angle_from_curvature(curvature, speed):
  curvature_factor = 1.0 / (1.0 - SLIP_FACTOR * speed ** 2) / WHEELBASE
  return math.degrees(curvature * STEER_RATIO / curvature_factor)


def limits_can(speed):
  """(max change per 10 ms frame, max angle) in 0.1 deg, as the C code computes them for a steady speed"""
  v = max(speed - 1.0, 1.0)
  rate = int(angle_from_curvature(MAX_LAT / v ** 2, v) / 100 * 10 + 1)
  angle = int(angle_from_curvature(MAX_LAT / v ** 2, v) * 10 + 1)
  return rate, angle


class Buttons:
  NONE, RESUME, SET, CANCEL = 0, 1, 2, 4


class TestHyundaiCanfdAngleSafety(unittest.TestCase):
  PARAM = ANGLE_PARAM

  @classmethod
  def setUpClass(cls):
    cls.packer = CANPackerPanda("hyundai_canfd_generated")
    cls.safety = libsafety_py.libsafety

  def setUp(self):
    self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, self.PARAM)
    self.safety.init_tests()
    self.now = 1000
    self.safety.set_timer(self.now)
    self.speed_ms = 0.0
    self.meas_deg = 0.0

  # --- messages (camera-SCC harness: ECAN bus 0, camera bus 2) ---
  def _rx(self, msg):
    return self.safety.safety_rx_hook(msg)

  def _tx(self, msg):
    return self.safety.safety_tx_hook(msg)

  def _tick(self, us=10000):
    self.now += us
    self.safety.set_timer(self.now)

  def _speed(self, ms, frames=6):
    self.speed_ms = ms
    values = {f"WHEEL_SPEED_{i}": ms * 3.6 for i in range(1, 5)}
    for _ in range(frames):
      self._rx(self.packer.make_can_msg_panda("WHEEL_SPEEDS", 0, values))

  def _measured(self, deg, frames=6):
    # carstate: steeringAngleDeg = MDPS.STEERING_ANGLE_2 * -1
    self.meas_deg = deg
    for _ in range(frames):
      self._rx(self.packer.make_can_msg_panda("MDPS", 0, {"STEERING_ANGLE_2": -deg}))

  def _lfa_alt(self, deg, active=True, gain=None, bus=0):
    # hyundaicanfd.py: LKAS_ANGLE_CMD = -apply_angle, ACTIVE 2/1, MAX_TORQUE max_torque/0
    values = {"LKAS_ANGLE_ACTIVE": 2 if active else 1, "LKAS_ANGLE_CMD": -deg,
              "LKAS_ANGLE_MAX_TORQUE": (200 if active else 0) if gain is None else gain}
    return self.packer.make_can_msg_panda("LFA_ALT", bus, values)

  def _lfa_alt_raw(self, deg, byte3=0x20, gain=200, byte7=0, byte8=0):
    msg = self._lfa_alt(deg, gain=gain)
    msg[0].data[3] = byte3
    msg[0].data[7] = byte7
    msg[0].data[8] = byte8
    return msg

  def _steer(self, deg, rx=True, **kwargs):
    # both 100 Hz inputs and the camera's own LFA_ALT keep arriving between commands, as on the car; the camera
    # frame pops the camera-SCC replacement queue (test_hyundai_canfd_bfwd_trim.py covers the queue itself)
    self._tick()
    if rx:
      self._speed(self.speed_ms, frames=1)
      self._measured(self.meas_deg, frames=1)
    ok = self._tx(self._lfa_alt(deg, **kwargs))
    self.safety.safety_fwd_hook(2, 0xCB)
    return ok

  def _scc(self, accel, acc_mode=1, bus=0):
    values = {"aReqRaw": accel, "aReqValue": accel, "ACCMode": acc_mode, "MainMode_ACC": 1}
    return self.packer.make_can_msg_panda("SCC_CONTROL", bus, values)

  def _button(self, button, bus):
    return self.packer.make_can_msg_panda("CRUISE_BUTTONS", bus, {"CRUISE_BUTTONS": button})

  def _lfa(self, torque=0, steer_req=0, angle_active=0, angle_torque=0):
    values = {"TORQUE_REQUEST": torque, "STEER_REQ": steer_req, "LKAS_ANGLE_ACTIVE": angle_active,
              "LKAS_ANGLE_MAX_TORQUE": angle_torque}
    return self.packer.make_can_msg_panda("LFA", 0, values)

  # --- LFA_ALT angle ---
  def test_inactive_angle_follows_measured(self):
    self._measured(30)
    self.assertTrue(self._steer(30, active=False))
    self.assertTrue(self._steer(30.1, active=False))
    self.assertFalse(self._steer(31, active=False))
    self.assertFalse(self._steer(0, active=False))

  def test_inactive_needs_zero_gain(self):
    self.assertTrue(self._steer(0, active=False, gain=0))
    self.assertFalse(self._steer(0, active=False, gain=1))

  def test_reserved_gain_and_unrequested_interfaces(self):
    self._speed(10)
    self.assertTrue(self._steer(0.2, gain=250))
    # refused frames are never sent: an in-range angle on them must not move the baseline
    self.assertFalse(self._steer(0.3, gain=251))
    self.assertEqual(2, self.safety.get_desired_angle_last())
    for fields in ({"byte3": 0x21}, {"byte7": 1}, {"byte7": 2}, {"byte8": 1}):
      self._tick()
      self.assertFalse(self._tx(self._lfa_alt_raw(0.3, **fields)), fields)
      self.assertEqual(2, self.safety.get_desired_angle_last(), fields)
    self._tick()
    self.assertTrue(self._tx(self._lfa_alt_raw(0.3)))
    self.assertEqual(3, self.safety.get_desired_angle_last())

  def test_angle_rate_follows_iso_jerk(self):
    for speed in (5, 10, 20, 30):
      self.setUp()
      self._speed(speed)
      rate, _ = limits_can(speed)
      angle = 0
      for _ in range(5):
        angle += rate
        self.assertTrue(self._steer(angle / 10), (speed, angle))
      self.assertFalse(self._steer((angle + rate + 1) / 10), speed)
      # a violation restarts the limit from the measured angle (0)
      self.assertEqual(0, self.safety.get_desired_angle_last())
      self.assertTrue(self._steer(-rate / 10))
      self.assertFalse(self._steer(-(2 * rate + 1) / 10))

  def test_lateral_accel_limit(self):
    for speed in (10, 20, 30):
      self.setUp()
      self._speed(speed)
      _, max_angle = limits_can(speed)
      for sign in (1, -1):
        self.safety.set_desired_angle_last(sign * (max_angle - 1))
        self.assertTrue(self._steer(sign * max_angle / 10), speed)
        self.safety.set_desired_angle_last(sign * max_angle)
        self.assertFalse(self._steer(sign * (max_angle + 1) / 10), speed)

  def test_never_beyond_175_deg(self):
    self._speed(0)
    self._measured(175)
    self.safety.set_desired_angle_last(1749)
    self.assertTrue(self._steer(175.0))
    self.assertFalse(self._steer(175.1))
    self._measured(-175)
    self.safety.set_desired_angle_last(-1749)
    self.assertFalse(self._steer(-175.1))

  def test_low_speed_allows_parking_rates(self):
    # ISO limits are per lateral accel/jerk, so they open up as speed drops
    self._speed(2)
    self.assertTrue(self._steer(10))
    self.assertTrue(self._steer(25))

  def test_steering_needs_fresh_rx(self):
    self._speed(10)
    self.assertTrue(self._steer(0.1))
    # no RX for over a second: safety_tick marks the RX checks stale
    self._tick(2_000_000)
    self.safety.safety_tick_current_safety_config()
    self.assertFalse(self._steer(0.1))
    self.assertTrue(self._steer(0, active=False))

  def test_steering_without_controls_needs_current_speed_and_angle(self):
    # nothing received yet: safety_tick has not run, so only the panda's own timestamps catch this
    self.assertFalse(self._steer(0.1, rx=False))
    self._speed(10)
    self.assertFalse(self._steer(0.1, rx=False))
    self._measured(0)
    self.assertTrue(self._steer(0.1, rx=False))
    # 100 ms without either input
    self._tick(100_000)
    self.assertFalse(self._steer(0.1, rx=False))
    self._speed(10, frames=1)
    self.assertFalse(self._steer(0.1, rx=False))
    self._measured(0, frames=1)
    self.assertTrue(self._steer(0.1, rx=False))
    # engaged or not: controls_allowed does not stand in for stale inputs
    self._tick(200_000)
    self.safety.set_controls_allowed(True)
    self.assertFalse(self._steer(0.1, rx=False))

  def test_engaged_steering_before_any_rx_is_refused(self):
    # the mode reset clears safety_rx_checks_invalid and the samples read zero (175 deg allowed at 0 m/s)
    self.safety.set_controls_allowed(True)
    self.assertFalse(self._steer(30, rx=False))
    self.assertFalse(self._steer(0.1, rx=False))

  def _short(self, name, values, bus=0, dlc=11):
    # RX checks treat other lengths as unmonitored (rx valid), so the mode hook still sees the frame; dlc 11 = 20 bytes
    msg = self.packer.make_can_msg_panda(name, bus, values)
    msg[0].data_len_code = dlc
    return msg

  def test_wrong_length_speed_frame_is_not_an_input(self):
    # each guard on its own: real MDPS, only a 20-byte WHEEL_SPEEDS
    for engaged in (False, True):
      self.setUp()
      self._measured(0)
      self.assertTrue(self._rx(self._short("WHEEL_SPEEDS", {f"WHEEL_SPEED_{i}": 36.0 for i in range(1, 5)})))
      self.safety.set_controls_allowed(engaged)
      self.assertFalse(self._steer(0.1, rx=False))
      self._speed(10)
      self.assertTrue(self._steer(0.1, rx=False))

  def test_wrong_length_mdps_frame_is_not_an_input(self):
    # real WHEEL_SPEEDS, only a 20-byte MDPS
    for engaged in (False, True):
      self.setUp()
      self._speed(10)
      self.assertTrue(self._rx(self._short("MDPS", {})))
      self.safety.set_controls_allowed(engaged)
      self.assertFalse(self._steer(0.1, rx=False))
      self._measured(0)
      self.assertTrue(self._steer(0.1, rx=False))

  def test_rejected_tuple_keeps_angle_state(self):
    self._speed(10)
    self.assertTrue(self._steer(0.2))
    self.assertEqual(2, self.safety.get_desired_angle_last())
    self._tick()
    self.assertFalse(self._tx(self._lfa_alt(90, bus=1)))
    self.assertEqual(2, self.safety.get_desired_angle_last())
    self.assertTrue(self._steer(0.3))

  def test_lfa_requests_nothing_on_angle_car(self):
    self.assertTrue(self._tx(self._lfa(torque=-1024)))
    self.assertFalse(self._tx(self._lfa(torque=-1024, steer_req=1)))
    self.assertFalse(self._tx(self._lfa(torque=-1024, angle_active=2)))
    self.assertFalse(self._tx(self._lfa(torque=-1024, angle_torque=1)))

  def test_relay_malfunction_on_camera_angle_message(self):
    self.assertFalse(self.safety.get_relay_malfunction())
    self._rx(self._lfa_alt(0, active=False, bus=0))
    self.assertTrue(self.safety.get_relay_malfunction())

  # --- SCC_CONTROL: never grants controls, rejects without them ---
  def test_sent_scc_status_never_grants_controls(self):
    for acc_mode in (1, 2, 4):
      self.assertTrue(self._tx(self._scc(0, acc_mode)))
      self.assertFalse(self.safety.get_controls_allowed())
      self.assertFalse(self._tx(self._scc(-1.0, acc_mode)))
      self.assertFalse(self.safety.get_controls_allowed())
      self.assertFalse(self._tx(self._scc(-6.0, acc_mode)))
      self.assertFalse(self.safety.get_controls_allowed())

  def test_accel_with_controls(self):
    self.safety.set_controls_allowed(True)
    self.assertTrue(self._tx(self._scc(1.0)))
    self.assertTrue(self._tx(self._scc(-3.5)))
    self.assertFalse(self._tx(self._scc(3.0)))
    self.assertFalse(self._tx(self._scc(-4.5)))
    self.assertTrue(self.safety.get_controls_allowed())
    self.safety.set_gas_pressed_prev(True)
    self.assertFalse(self._tx(self._scc(1.0)))
    self.assertTrue(self._tx(self._scc(0)))

  def test_controls_from_rx_buttons_only(self):
    self._rx(self._button(Buttons.SET, 0))
    self.assertFalse(self.safety.get_controls_allowed())
    self._rx(self._button(Buttons.NONE, 0))
    self.assertTrue(self.safety.get_controls_allowed())
    self._rx(self._button(Buttons.CANCEL, 0))
    self.assertFalse(self.safety.get_controls_allowed())

  # --- camera-bound cruise buttons ---
  def test_camera_buttons(self):
    self.assertTrue(self._tx(self._button(Buttons.NONE, 2)))
    self.assertTrue(self._tx(self._button(Buttons.CANCEL, 2)))
    for button in (Buttons.RESUME, Buttons.SET):
      self.assertFalse(self._tx(self._button(button, 2)))
      # the driver's own press is passed on, but not hidden
      self._rx(self._button(button, 0))
      self.assertTrue(self._tx(self._button(button, 2)))
      self.assertFalse(self._tx(self._button(Buttons.NONE, 2)))
      self.assertTrue(self._tx(self._button(Buttons.CANCEL, 2)))
      self._rx(self._button(Buttons.NONE, 0))  # the release engages (LONG): undo it for the next button
      self.safety.set_controls_allowed(False)
    self.safety.set_controls_allowed(True)
    self.assertTrue(self._tx(self._button(Buttons.SET, 2)))
    self.assertTrue(self._tx(self._button(Buttons.RESUME, 2)))
    # engaged, the host may send NONE over a fresh press (its copy can lag the driver's frame)
    self._rx(self._button(Buttons.SET, 0))
    self.assertTrue(self._tx(self._button(Buttons.NONE, 2)))

  def test_stale_driver_press_authorizes_nothing(self):
    self._rx(self._button(Buttons.SET, 0))
    self.assertTrue(self._tx(self._button(Buttons.SET, 2)))
    # the button stream stops while SET was held
    self._tick(110_000)
    self.assertFalse(self._tx(self._button(Buttons.SET, 2)))
    self._tick(2_000_000)
    self.safety.safety_tick_current_safety_config()
    self.assertFalse(self._tx(self._button(Buttons.SET, 2)))
    self.assertTrue(self._tx(self._button(Buttons.CANCEL, 2)))

  def test_stock_cruise_engagement_after_restart(self):
    # an openpilot restart re-inits the mode while the camera's SCC is cruising (carstate._update_stock_adopt)
    self.assertFalse(self.safety.get_controls_allowed())
    self._rx(self._scc(0, acc_mode=1, bus=2))
    self.assertTrue(self.safety.get_controls_allowed())
    self.assertTrue(self._tx(self._scc(-0.5)))
    # only that first frame grants: after a brake, a still-cruising or newly cruising camera grants nothing
    self.safety.set_controls_allowed(False)
    for mode in (2, 0, 1, 2):
      self._rx(self._scc(0, acc_mode=mode, bus=2))
      self.assertFalse(self.safety.get_controls_allowed())
    # the camera leaving cruise does not clear controls (the host's SCC replaces it)
    self.safety.set_controls_allowed(True)
    self._rx(self._scc(0, acc_mode=0, bus=2))
    self.assertTrue(self.safety.get_controls_allowed())
    # the host's own SCC_CONTROL never grants
    self.safety.set_controls_allowed(False)
    self.assertFalse(self._tx(self._scc(0.5, acc_mode=1)))
    self.assertFalse(self.safety.get_controls_allowed())

  def test_stock_cruise_override_after_restart(self):
    self._rx(self._scc(0, acc_mode=2, bus=2))
    self.assertTrue(self.safety.get_controls_allowed())

  def test_camera_cruise_after_start_grants_nothing(self):
    # a normal start: the camera is not cruising when first seen. A later camera ACCMode 1 is no driver action with
    # openpilot longitudinal (2026-12-13: it went to 1 while the driver had MAIN off) and must not grant.
    self._rx(self._scc(0, acc_mode=0, bus=2))
    for mode in (1, 2, 0, 1):
      self._rx(self._scc(0, acc_mode=mode, bus=2))
      self.assertFalse(self.safety.get_controls_allowed())
    self.assertFalse(self._tx(self._scc(-0.5)))

  def test_stock_cruise_needs_main_on(self):
    msg = self.packer.make_can_msg_panda("SCC_CONTROL", 2, {"ACCMode": 1, "MainMode_ACC": 0})
    self._rx(msg)
    self.assertFalse(self.safety.get_controls_allowed())
    self._rx(self._scc(0, acc_mode=1, bus=2))
    self.assertFalse(self.safety.get_controls_allowed())


  def test_corrupt_camera_frame_does_not_use_up_the_restart_decision(self):
    bad = self._scc(0, acc_mode=0, bus=2)
    bad[0].data[0] ^= 0xFF  # checksum
    self._rx(bad)
    self.assertFalse(self.safety.get_controls_allowed())
    self._rx(self._scc(0, acc_mode=1, bus=2))
    self.assertTrue(self.safety.get_controls_allowed())
    # and a corrupt cruising frame grants nothing
    self.setUp()
    bad = self._scc(0, acc_mode=1, bus=2)
    bad[0].data[0] ^= 0xFF
    self._rx(bad)
    self.assertFalse(self.safety.get_controls_allowed())

  def test_wrong_length_camera_frame_does_not_use_up_the_restart_decision(self):
    # a 24-byte SCC_CONTROL whose checksum is right for 24 bytes: neither grants nor uses the one-shot decision
    for first_mode in (0, 1):
      self.setUp()
      msg = self._scc(0, acc_mode=first_mode, bus=2)
      msg[0].data_len_code = 12  # 24 bytes
      data = bytes(msg[0].data[i] for i in range(24))
      crc = binascii.crc_hqx(data[2:] + (0x1A0).to_bytes(2, "little"), 0) ^ 0x819D
      msg[0].data[0], msg[0].data[1] = crc & 0xFF, crc >> 8
      self._rx(msg)
      self.assertFalse(self.safety.get_controls_allowed())
      self._rx(self._scc(0, acc_mode=1, bus=2))
      self.assertTrue(self.safety.get_controls_allowed())

  def test_wrong_length_driver_frames_do_not_block_the_restart_grant(self):
    # unmonitored frames are not the driver's input; the valid frames that follow decide
    shorts = (
      self._short("TCS", {"DriverBraking": 1}),
      self._short("CRUISE_BUTTONS", {"CRUISE_BUTTONS": Buttons.CANCEL}, dlc=7),
      self._short("CRUISE_BUTTONS", {"ADAPTIVE_CRUISE_MAIN_BTN": 1}, dlc=7),
    )
    for short in shorts:
      self.setUp()
      self._rx(short)
      self._rx(self._button(Buttons.NONE, 0))
      self._rx(self.packer.make_can_msg_panda("TCS", 0, {"DriverBraking": 0}))
      self._rx(self._scc(0, acc_mode=1, bus=2))
      self.assertTrue(self.safety.get_controls_allowed())

  def test_wrong_length_button_frame_is_not_the_driver_button(self):
    # controls off: the host's camera-bound copy must match the driver's current button. A 7-byte SET is not one.
    self._rx(self._short("CRUISE_BUTTONS", {"CRUISE_BUTTONS": Buttons.SET}, dlc=7))
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertFalse(self._tx(self._button(Buttons.SET, 2)))
    # the real 8-byte SET is
    self._rx(self._button(Buttons.SET, 0))
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertTrue(self._tx(self._button(Buttons.SET, 2)))

  def test_alt_button_frame_length_decides_the_restart_block(self):
    # 0x1AA (CRUISE_BUTTONS_ALT, 16 bytes): a 12-byte CANCEL or MAIN is not the driver's input, the real one blocks
    for dlc, blocked in ((9, False), (10, True)):
      for values in ({"CRUISE_BUTTONS": Buttons.CANCEL}, {"ADAPTIVE_CRUISE_MAIN_BTN": 1}):
        self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, self.PARAM | HyundaiSafetyFlags.CANFD_ALT_BUTTONS)
        self.safety.init_tests()
        self._rx(self._short("CRUISE_BUTTONS_ALT", values, dlc=dlc))
        self._rx(self.packer.make_can_msg_panda("CRUISE_BUTTONS_ALT", 0, {"CRUISE_BUTTONS": Buttons.NONE}))
        self._rx(self._scc(0, acc_mode=1, bus=2))
        self.assertEqual(not blocked, self.safety.get_controls_allowed(), (dlc, values))

  def test_driver_off_input_before_the_first_camera_frame_blocks_the_restart_grant(self):
    offs = (
      self._button(Buttons.CANCEL, 0),
      self.packer.make_can_msg_panda("CRUISE_BUTTONS", 0, {"ADAPTIVE_CRUISE_MAIN_BTN": 1}),
      self.packer.make_can_msg_panda("TCS", 0, {"DriverBraking": 1}),
    )
    for off in offs:
      self.setUp()
      self._rx(off)
      self._rx(self._button(Buttons.NONE, 0))
      self._rx(self.packer.make_can_msg_panda("TCS", 0, {"DriverBraking": 0}))
      self._rx(self._scc(0, acc_mode=1, bus=2))
      self.assertFalse(self.safety.get_controls_allowed())
      self.assertFalse(self._tx(self._scc(0.5)))


class TestHyundaiCanfdTorqueCarSafety(TestHyundaiCanfdAngleSafety):
  """Without the angle flag LFA_ALT is refused and LFA's torque limits apply."""
  PARAM = TORQUE_PARAM

  def test_lfa_alt_refused(self):
    self.assertFalse(self._steer(0, active=False, gain=0))

  def test_torque_violation_blocks_tx(self):
    self.safety.set_controls_allowed(True)
    self.assertTrue(self._tx(self._lfa(torque=0, steer_req=1)))
    self.assertTrue(self._tx(self._lfa(torque=2, steer_req=1)))
    self.assertFalse(self._tx(self._lfa(torque=10, steer_req=1)))
    self.safety.set_desired_torque_last(268)
    self.safety.set_rt_torque_last(268)
    self.assertFalse(self._tx(self._lfa(torque=271, steer_req=1)))

  # the angle-car tests do not apply
  test_inactive_angle_follows_measured = test_inactive_needs_zero_gain = None
  test_reserved_gain_and_unrequested_interfaces = test_angle_rate_follows_iso_jerk = None
  test_lateral_accel_limit = test_never_beyond_175_deg = test_low_speed_allows_parking_rates = None
  test_steering_needs_fresh_rx = test_rejected_tuple_keeps_angle_state = None
  test_steering_without_controls_needs_current_speed_and_angle = test_engaged_steering_before_any_rx_is_refused = None
  test_lfa_requests_nothing_on_angle_car = test_relay_malfunction_on_camera_angle_message = None
  test_wrong_length_speed_frame_is_not_an_input = test_wrong_length_mdps_frame_is_not_an_input = None


if __name__ == "__main__":
  unittest.main()
