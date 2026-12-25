"""SPAS2 blinker piggyback, host side: the setting, the panda flag, the one-shot test request and what the Ioniq 9
controller sends for it (checked against the panda safety library)."""
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import opendbc
from opendbc.car import gen_empty_fingerprint
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
from opendbc.car.structs import car

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker import piggyback
from openpilot.oniq.blinker.piggyback import LEFT, RIGHT, BlinkerPiggyback, PARAM_MODE, PARAM_TEST

CANFD_H = (Path(opendbc.__file__).parent / "safety" / "modes" / "hyundai_canfd.h").read_text()
SPAS2 = 0x16A
MS = 1_000_000
FRAME = 10 * MS


def stored_mode(params):
  """The modes this file is about; the car itself always runs mode 2 (test_lane_change_lamp.py)."""
  mode = params.get(PARAM_MODE, return_default=True)
  return mode if mode in (1, 2) else 0


def setUpModule():
  unittest.enterModuleContext(patch.object(piggyback, "read_mode", stored_mode))


class FakeParams:
  """after_test_get: called with the value just read, like another process writing right after card's read. card must
  never write the test key (removed counts it: a remove could erase a cancel)"""
  def __init__(self, **values):
    self.values = dict(values)
    self.reads = 0
    self.removed = 0
    self.after_test_get = None

  def remove(self, key):
    self.removed += 1
    self.values.pop(key, None)

  def get(self, key, return_default=False):
    if key == PARAM_MODE and key not in self.values and return_default:
      return 0
    value = self.values.get(key)
    if key == PARAM_TEST:
      self.reads += 1
      if self.after_test_get is not None:
        self.after_test_get(value)
    return value


def ioniq9_params(lka_steering=False, alpha_long=False):
  fp = gen_empty_fingerprint()
  fp[0].update({0x1cf: 8, 0x130: 16, 0x40: 32})
  fp[1].update({0x3a5: 24, 0x3c4: 24})
  fp[2].update({0x1a0: 32, 0x1ba: 24, 0xcb: 24})
  if lka_steering:
    fp[2][0x50] = 16
  return CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, fp, [], alpha_long=alpha_long, is_release=False, docs=False)


def car_state(gear="park", standstill=True, left=False, right=False, brake=False, can_valid=True):
  CS = car.CarState.new_message()
  CS.canValid = can_valid
  CS.gearShifter = gear
  CS.standstill = standstill
  CS.leftBlinker, CS.rightBlinker, CS.brakePressed = left, right, brake
  return CS.as_reader()


def car_control(enabled=False, left=False, right=False):
  CC = car.CarControl.new_message()
  CC.enabled, CC.leftBlinker, CC.rightBlinker = enabled, left, right
  return CC.as_reader()


def flag(CP) -> bool:
  return bool(CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK)


class TestFlag(unittest.TestCase):
  def test_c_and_python_agree(self):
    assert f"HYUNDAI_PARAM_CANFD_SPAS_PIGGYBACK = {int(HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK)};" in CANFD_H
    # no other Hyundai safety flag, in C or python, uses the bit
    self.assertEqual(1, sum(1 for f in HyundaiSafetyFlags if f & HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK))
    self.assertEqual(1, len(re.findall(r"= 8192;", CANFD_H)))

  def test_off_by_default(self):
    CP = ioniq9_params()
    CP.safetyConfigs[-1].safetyParam |= int(HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK)  # e.g. a stale cache: cleared
    bp = BlinkerPiggyback(CP, FakeParams())
    self.assertEqual(0, bp.mode)
    self.assertFalse(flag(CP))

  def test_modes(self):
    # 2 is driving (D3 2026-12-18, drive.py); the old 2 ("test + openpilot's lane change") was removed in review r1
    for raw, mode in ((0, 0), (1, 1), (2, 2), (3, 0), (-1, 0), ("x", 0), (None, 0)):
      CP = ioniq9_params()
      before = CP.safetyConfigs[-1].safetyParam
      bp = BlinkerPiggyback(CP, FakeParams(**{PARAM_MODE: raw}))
      self.assertEqual(mode, bp.mode, raw)
      self.assertEqual(bool(mode), flag(CP))
      self.assertEqual(before, CP.safetyConfigs[-1].safetyParam & ~HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK)

  def test_only_the_angle_camera_scc_harness(self):
    for CP in (ioniq9_params(lka_steering=True),):
      bp = BlinkerPiggyback(CP, FakeParams(**{PARAM_MODE: 1}))
      self.assertEqual(0, bp.mode)
      self.assertFalse(flag(CP))
    CP = ioniq9_params()
    CP.safetyConfigs[-1].safetyParam |= int(HyundaiSafetyFlags.CANFD_LKA_STEER_MSG)  # the panda ignores the flag then
    self.assertEqual(0, BlinkerPiggyback(CP, FakeParams(**{PARAM_MODE: 1})).mode)
    CP = ioniq9_params()
    CP.passive = True
    self.assertEqual(0, BlinkerPiggyback(CP, FakeParams(**{PARAM_MODE: 1})).mode)

  def test_off_passes_car_control_unchanged(self):
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_TEST: "left 1000"}))
    CC = car_control(left=True)
    self.assertIs(CC, bp.update(car_state(), CC, 0))
    self.assertEqual("left 1000", bp.params.values[PARAM_TEST])  # not even read


class HostBase(unittest.TestCase):
  MODE = 1

  def setUp(self):
    self.params = FakeParams(**{PARAM_MODE: self.MODE})
    self.bp = BlinkerPiggyback(ioniq9_params(), self.params)
    self.t = 1_000 * MS

  def step(self, CS=None, CC=None, n=1):
    out = []
    for _ in range(n):
      cc = self.bp.update(CS or car_state(), CC or car_control(), self.t)
      out.append(LEFT if cc.leftBlinker else RIGHT if cc.rightBlinker else 0)
      self.t += FRAME
    return out

  def ask(self, value):
    self.params.values[PARAM_TEST] = value


class TestTestRequest(HostBase):
  def test_parse(self):
    self.assertEqual(("left", 1000), piggyback.parse_test("left 1000"))
    self.assertEqual(("right", 100), piggyback.parse_test(b" RIGHT 100 "))
    self.assertEqual(("left", 100), piggyback.parse_test("left 00100"))
    self.assertEqual(("right", 3000), piggyback.parse_test("right 3000 1734412345678901234"))  # with a token
    self.assertEqual(("cancel", 0), piggyback.parse_test("cancel"))
    self.assertEqual(("cancel", 0), piggyback.parse_test("cancel 1734412345678901234"))
    # review r2: any run of ASCII spaces or tabs between the words, as before r1
    self.assertEqual(("left", 1000), piggyback.parse_test("left  1000"))
    self.assertEqual(("right", 500), piggyback.parse_test("right\t500"))
    self.assertEqual(("left", 1000), piggyback.parse_test("left \t 1000  \t tok"))
    self.assertEqual(("cancel", 0), piggyback.parse_test("cancel\t\ttok"))
    for bad in ("left", "left 99", "left 3001", "up 500", "left -5", "left 1e3", "", None, 5, "left1000", "left 1000 a b",
                "left\u30001000", "left\u00a01000", "left\n1000", "left\v1000", "left\f1000", "cancel\u2003x",
                "cancel now please", "left 123456", "left 1000 " + "x" * 41):
      self.assertIsNone(piggyback.parse_test(bad), bad)

  def test_parse_never_raises(self):
    # review r1: "left ²" passed str.isdigit() and int() raised in card. Anything a person or a tool can write is refused
    for bad in ("left ²", "left ١٢٣٤", "right 1000\x00", "left \u0661\u0660\u0660", b"\xff\xfeleft 1000", b"left \xb2",
                "left 1000\nright 1000", "ｌｅｆｔ 1000", "left 𝟏𝟎𝟎𝟎", "cancel\x00", 3.5, b"", "\ud800"):
      self.assertIsNone(piggyback.parse_test(bad), repr(bad))
      self.setUp()
      self.ask(bad)
      self.assertEqual([0] * 20, self.step(n=20), repr(bad))

  def test_one_request_for_its_time(self):
    self.ask("left 500")
    out = self.step(n=80)
    self.assertEqual("left 500", self.params.values[PARAM_TEST])  # card never writes the key
    self.assertEqual([LEFT] * 50 + [0] * 30, out)  # and acts on a value once
    self.ask("right 200")
    self.assertEqual([RIGHT] * 20 + [0] * 5, self.step(n=25))

  def test_acts_on_changes(self):
    self.ask("left 300 a")
    self.assertEqual([LEFT] * 30 + [0] * 20, self.step(n=50))
    self.ask("left 300 a")  # written again unchanged: no new request (the monitor always writes a new token)
    self.assertEqual([0] * 50, self.step(n=50))
    self.ask("left 300 b")
    self.assertEqual([LEFT] * 30, self.step(n=30))

  def test_value_from_before_start_is_ignored(self):
    params = FakeParams(**{PARAM_MODE: 1, PARAM_TEST: "left 3000 old"})
    bp = BlinkerPiggyback(ioniq9_params(), params)
    self.assertFalse(any(bp.update(car_state(), car_control(), i * FRAME).leftBlinker for i in range(50)))
    params.values[PARAM_TEST] = "left 3000 new"
    self.assertTrue(bp.update(car_state(), car_control(), 50 * FRAME).leftBlinker)

  def test_cancel_written_right_after_the_read_is_kept(self):
    # review r1: the monitor writes "cancel" between card's read of the request and its (old) remove of the key. Card no
    # longer writes the key, so the cancel stays and is seen at the next read
    def monitor_writes_cancel(value):
      if value == "left 3000":
        self.params.values[PARAM_TEST] = "cancel"
        self.params.after_test_get = None
    self.params.after_test_get = monitor_writes_cancel
    self.ask("left 3000")
    self.assertEqual([LEFT] * 10 + [0] * 40, self.step(n=50))
    self.assertEqual("cancel", self.params.values[PARAM_TEST])
    self.assertEqual(0, self.params.removed)

  def test_param_read_at_10_hz(self):
    self.params.reads = 0  # one read at start
    self.step(n=100)
    self.assertEqual(10, self.params.reads)

  def test_start_gates(self):
    # review r1: canValid false means gear, standstill and lamps may be stale: no start on them
    for CS, CC in ((car_state(gear="drive"), None), (car_state(standstill=False), None), (None, car_control(enabled=True)),
                   (car_state(left=True), None), (car_state(right=True), None), (car_state(brake=True), None),
                   (car_state(can_valid=False), None)):
      self.setUp()
      self.ask("left 1000")
      self.assertEqual([0] * 30, self.step(CS, CC, n=30))
      self.assertEqual([0] * 30, self.step(n=30))  # dropped, not deferred

  def test_ends_early(self):
    for CS, CC in ((car_state(gear="reverse"), None), (car_state(brake=True), None), (None, car_control(enabled=True)),
                   (car_state(can_valid=False), None)):
      self.setUp()
      self.ask("left 3000")
      self.assertEqual([LEFT] * 10, self.step(n=10))
      self.assertEqual([0] * 10, self.step(CS, CC, n=10))
      self.assertEqual([0] * 10, self.step(n=10))  # not resumed

  def test_cancel(self):
    self.ask("right 3000")
    self.assertEqual([RIGHT] * 10, self.step(n=10))
    self.ask("cancel")
    self.assertEqual([0] * 10, self.step(n=10))

  def test_refused_request_ends_the_running_one(self):
    # a new request while one runs is refused (its own lamp is on) and stops it: the newest command wins, never the old one
    self.ask("left 3000")
    self.assertEqual([LEFT] * 10, self.step(n=10))
    self.ask("right 1000")
    self.assertEqual([0] * 20, self.step(car_state(left=True), n=20))
    self.assertEqual([0] * 10, self.step(n=10))

  def test_invalid_is_dropped(self):
    self.ask("left 99999")
    self.assertEqual([0] * 20, self.step(n=20))
    self.ask("left 1000")
    self.assertEqual([LEFT] * 5, self.step(n=5))
    self.ask("left 99999 x")  # an invalid value ends nothing that runs, and starts nothing
    self.assertEqual([LEFT] * 5, self.step(n=5))

  def test_own_lamp_does_not_end_it(self):
    # the request lights the lamp itself: only the other side or the hazard blocks
    self.ask("left 1000")
    self.step()
    self.assertEqual([LEFT] * 10, self.step(car_state(left=True), n=10))
    self.assertEqual([0] * 10, self.step(car_state(left=True, right=True), n=10))
    self.assertEqual([LEFT] * 5, self.step(car_state(left=True), n=5))

  def test_other_side_and_hazard_pause_it(self):
    self.ask("right 2000")
    self.assertEqual([RIGHT] * 5, self.step(n=5))
    self.assertEqual([0] * 5, self.step(car_state(left=True), n=5))
    self.assertEqual([RIGHT] * 5, self.step(car_state(right=True), n=5))

  def test_lane_change_blinkers_always_masked(self):
    # openpilot's own lane-change blinkers never reach the piggyback (review r1: our lamp fed DesireHelper back)
    self.assertEqual([0] * 10, self.step(car_state(gear="drive", standstill=False), car_control(enabled=True, left=True), n=10))
    self.ask("right 300")
    self.assertEqual([RIGHT] * 30, self.step(car_state(), car_control(left=True), n=30))


class TestController(unittest.TestCase):
  """the Ioniq 9 controller's SPAS2 for the requests, and the panda accepting them"""

  def frames(self, mode, blinks):
    CI = CarInterface(ioniq9_params())
    BlinkerPiggyback(CI.CP, FakeParams(**{PARAM_MODE: mode}))  # card's order: the interface first, then the flag on CI.CP
    out = []
    for i, b in enumerate(blinks):
      _, sends = CI.apply(car_control(left=b == LEFT, right=b == RIGHT), i * FRAME)
      out.append([(dat, bus) for addr, dat, bus in sends if addr == SPAS2])
    return out

  def test_every_frame_then_one_cancel(self):
    out = self.frames(1, [0] * 3 + [LEFT] * 5 + [0] * 5 + [RIGHT] * 2 + [0] * 3)
    blinks = [[d[16] >> 5 for d, _ in f] for f in out]
    self.assertEqual([[]] * 3 + [[LEFT]] * 5 + [[0]] + [[]] * 4 + [[RIGHT]] * 2 + [[0]] + [[]] * 2, blinks)
    for f in out:
      for dat, bus in f:
        self.assertEqual(0, bus)
        self.assertEqual(32, len(dat))
        self.assertEqual(hkg_can_fd_checksum(SPAS2, None, bytearray(dat)), int.from_bytes(dat[:2], "little"))
        self.assertEqual(bytes(13), dat[3:16])
        self.assertEqual(bytes(15), dat[17:])

  def test_nothing_when_off(self):
    # mode 2 sets the flag too: there card replaces openpilot's blinker fields with the owner's (test_drive TestCard)
    self.assertEqual([[]] * 20, self.frames(0, [LEFT] * 10 + [RIGHT] * 10))

  def test_panda_takes_the_controller_frames(self):
    from opendbc.car.structs import CarParams
    from opendbc.safety.tests.libsafety import libsafety_py
    safety = libsafety_py.libsafety
    CP = ioniq9_params()
    BlinkerPiggyback(CP, FakeParams(**{PARAM_MODE: 1}))
    self.assertEqual(0, safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, CP.safetyConfigs[-1].safetyParam))
    safety.init_tests()
    t = 1_000_000
    for counter in range(10):
      t += 20_000
      safety.set_timer(t)
      stock = bytearray(3) + bytearray(bytes.fromhex("0101000000000000000000000303000000001000") + bytes(9))
      stock[2] = counter
      stock[0:2] = hkg_can_fd_checksum(SPAS2, None, stock).to_bytes(2, "little")
      msg = libsafety_py.make_CANPacket(SPAS2, 0, bytes(stock))
      safety.safety_rx_tx_hook(msg, libsafety_py.ffi.new("CANPacket_t *"))
    for f in self.frames(1, [LEFT, RIGHT, 0]):
      for dat, bus in f:
        msg = libsafety_py.make_CANPacket(SPAS2, bus, dat)
        self.assertTrue(safety.safety_tx_hook(msg))
        self.assertTrue(safety.safety_tx_held(msg))


def cereal_car_control(enabled=False, left=False, right=False):
  """CarControl as card gets it (sm['carControl'], a cereal reader)"""
  msg = messaging.new_message("carControl")
  msg.carControl.enabled, msg.carControl.leftBlinker, msg.carControl.rightBlinker = enabled, left, right
  return msg.as_reader().carControl


class TestCardPath(OpenpilotTestCase):
  """card's calls with real Params and cereal CarControl: start, then update() into CI.apply each frame"""

  def run_card(self, CS, CC, n, test=None):
    params = Params()
    params.put(PARAM_MODE, 1, block=True)
    if test is not None:
      params.put(PARAM_TEST, test, block=True)
    CI = CarInterface(ioniq9_params())
    bp = BlinkerPiggyback(CI.CP, params)
    blinks = []
    for i in range(n):
      _, sends = CI.apply(bp.update(CS, CC, 1_000 * MS + i * FRAME), i * FRAME)
      blinks.append([dat[16] >> 5 for addr, dat, bus in sends if addr == SPAS2])
    return params, blinks

  def test_param_defaults(self):
    params = Params()
    self.assertEqual(0, params.get(PARAM_MODE, return_default=True))
    self.assertIsNone(params.get(PARAM_TEST))
    CI = CarInterface(ioniq9_params())
    self.assertEqual(0, BlinkerPiggyback(CI.CP, params).mode)
    self.assertFalse(flag(CI.CP))

  def test_test_request(self):
    params = Params()
    CI = CarInterface(ioniq9_params())
    params.put(PARAM_MODE, 1, block=True)
    bp = BlinkerPiggyback(CI.CP, params)
    params.put(PARAM_TEST, "left 300 t1", block=True)  # after card started (a value from before is ignored)
    blinks = []
    for i in range(50):
      _, sends = CI.apply(bp.update(car_state(), cereal_car_control(), 1_000 * MS + i * FRAME), i * FRAME)
      blinks.append([dat[16] >> 5 for addr, dat, bus in sends if addr == SPAS2])
    self.assertEqual("left 300 t1", params.get(PARAM_TEST))  # card never writes it
    self.assertEqual([[LEFT]] * 30 + [[0]] + [[]] * 19, blinks)

  def test_lane_change_masked(self):
    _, blinks = self.run_card(car_state(gear="drive", standstill=False), cereal_car_control(enabled=True, left=True), 30)
    self.assertEqual([[]] * 30, blinks)


class TestCard(OpenpilotTestCase):
  """card.py itself: the CarParams it writes, and one controls_update with a test request"""

  def make_car(self, mode=None):
    from opendbc.car.car_helpers import interfaces
    from openpilot.selfdrive.car.card import Car
    Params().put_bool("OpenpilotEnabledToggle", True, block=True)  # as on the device (passive otherwise)
    if mode is not None:
      Params().put(PARAM_MODE, mode, block=True)
    CI = CarInterface(ioniq9_params())
    return Car(CI, interfaces[CI.CP.carFingerprint].RadarInterface(CI.CP))

  def written_param(self) -> int:
    with car.CarParams.from_bytes(Params().get("CarParams")) as CP:
      return CP.safetyConfigs[-1].safetyParam

  def test_carparams_written_with_the_flag(self):
    F = HyundaiSafetyFlags
    rest = F.EV_GAS | F.CAMERA_SCC | F.CANFD_ANGLE_STEERING | F.CANFD_CLUSTER_CARS  # the last from card.py: OniqClusterCars is on by default
    for mode, on in ((None, False), (1, True), (2, True), (3, False), (0, False)):
      c = self.make_car(mode)
      self.assertEqual(on, bool(self.written_param() & HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK), mode)
      self.assertEqual(self.written_param() & ~F.CANFD_SPAS_PIGGYBACK, rest)  # untouched
      self.assertEqual(on, flag(c.CP))

  def test_controls_update_sends_the_request(self):
    for mode, test, expected in ((1, "left 1000", [LEFT] * 5), (0, "left 1000", []), (1, "left ²", []), (1, b"\xffx", [])):
      c = self.make_car(mode)
      if isinstance(test, bytes):  # what a raw write to the param file (ssh) can leave: not even UTF-8
        Path(Params().get_param_path(PARAM_TEST)).write_bytes(test)
      else:
        Params().put(PARAM_TEST, test, block=True)
      sent = []
      c.pm.send = lambda service, dat, sent=sent: sent.append((service, dat))
      c.sm.all_alive = lambda *a, **k: True
      c.initialized_prev = True
      for _ in range(5):
        c.controls_update(car_state(), cereal_car_control())
      blinks = []
      for service, dat in sent:
        self.assertEqual("sendcan", service)
        blinks += [f.dat[16] >> 5 for f in messaging.log_from_bytes(dat).sendcan if f.address == SPAS2]
      self.assertEqual(expected, blinks, (mode, test))


if __name__ == "__main__":
  unittest.main()
