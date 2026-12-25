"""drive.py: the lamp owner while driving (OniqBlinkerPiggyback 2), and its two card calls."""
import unittest
from unittest.mock import patch

from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker import drive, piggyback
from openpilot.oniq.blinker.drive import (IDLE, LATCHED, LEFT, TAIL, DriveOwner, Inputs, lever_crc, parse_hazard,
                                          parse_lever)
from openpilot.oniq.blinker.piggyback import PARAM_MODE, BlinkerPiggyback
from openpilot.oniq.blinker.tests.test_piggyback import FakeParams, ioniq9_params, stored_mode
from openpilot.oniq.blinker.triggers import LEFT as WANT_LEFT, RIGHT as WANT_RIGHT

MS = 1_000_000
STEP = 10 * MS  # card runs at 100 Hz


def setUpModule():
  unittest.enterModuleContext(patch.object(piggyback, "read_mode", stored_mode))


def lever_frame(left=False, right=False, tap_left=False, tap_right=False, counter=4) -> bytes:
  d = bytearray(8)
  d[1] = counter << 4
  d[3] = 0x40 if left else 0
  d[4] = (0x01 if right else 0) | (0x10 if tap_left else 0) | (0x40 if tap_right else 0)
  d[0] = lever_crc(bytes(d))
  return bytes(d)


def lamp_frame(hazard=False) -> bytes:
  return bytes([0xF3, 0xD0, 0, 0x40, 0x44 if hazard else 0x40, 0, 0, 0x40])


def panda(param=1033 | 8192, errors=(0, 0, 0), bus_off=(False, False, False), overflow=0, tx=(100, 0, 100), rx=(100, 100, 100)):
  ps = log.PandaState.new_message()
  ps.safetyParam = param
  ps.txBufferOverflow = overflow
  for b in range(3):
    s = getattr(ps, f"canState{b}")
    s.totalErrorCnt, s.busOff, s.totalTxCnt, s.totalRxCnt = errors[b], bus_off[b], tx[b], rx[b]
  return ps.as_reader()


class Sim:
  """drives a DriveOwner frame by frame; the lever frame comes at 5 Hz and pandaStates at 10 Hz, as on the car"""

  def __init__(self):
    self.o = DriveOwner()
    self.t = 1_000 * MS
    self.lamps = [False, False]
    self.lever = lever_frame()
    self.hazard = False
    self.panda = panda()
    self.tx, self.rx = [100, 0, 100], [100, 100, 100]
    self.kw = {"can_valid": True, "drive": True, "engaged": True}
    self.wants: tuple[int, ...] = ()
    self.lane_change_only = False
    self.n = 0

  def step(self, wants=None, **kw) -> int:
    self.t += STEP
    self.n += 1
    frames = []
    if self.n % 20 == 0:
      frames.append((0x3C1, self.lever, 0))
      frames.append((0x413, lamp_frame(self.hazard), 0))
    self.o.can(self.t, frames)
    if self.n % 10 == 0:  # TX and RX move on bus 0 and 2 (the drives); bus 1 never transmits
      for b in (0, 2):
        self.tx[b] += 10
      for b in range(3):
        self.rx[b] += 10
      self.panda_ns = self.t
      self.panda = panda(tx=tuple(self.tx), rx=tuple(self.rx), **kw.pop("panda_kw", {}))
    args = {**self.kw, **{k: v for k, v in kw.items() if k in self.kw}}
    w = self.wants if wants is None else wants
    return self.o.step(Inputs(self.t, (self.lamps[0], self.lamps[1]), args["can_valid"], args["drive"], args["engaged"], w, self.panda,
                              getattr(self, "panda_ns", self.t), self.lane_change_only))

  def run(self, n, **kw) -> list[int]:
    return [self.step(**kw) for _ in range(n)]

  def warm(self):
    self.run(250)  # lever fresh, driver quiet, a pandaStates history
    return self


class TestDecode(unittest.TestCase):
  def test_lever(self):
    self.assertEqual(lever_frame()[0], bytes.fromhex("bb40000000000000")[0])  # the neutral frame logged at E1-A
    neutral = parse_lever(bytes.fromhex("bb40000000000000"))
    assert neutral is not None and not neutral.active
    for attr in ("left", "right", "tap_left", "tap_right"):
      lever = parse_lever(lever_frame(**{attr: True}))
      assert lever is not None and getattr(lever, attr)

  def test_bad_lever_frames_are_not_read(self):
    bad = bytearray(lever_frame(left=True))
    bad[0] ^= 1
    self.assertIsNone(parse_lever(bytes(bad)))
    self.assertIsNone(parse_lever(lever_frame(left=True) + bytes(16)))  # bus 1 carries a 24-byte message with this id

  def test_hazard(self):
    self.assertTrue(parse_hazard(lamp_frame(hazard=True)))
    self.assertFalse(parse_hazard(lamp_frame()))
    self.assertIsNone(parse_hazard(bytes(4)))


class TestStart(unittest.TestCase):
  def test_lamp_for_the_wanted_side(self):
    s = Sim().warm()
    s.wants = (WANT_LEFT,)
    self.assertEqual([LEFT] * 5, s.run(5))
    self.assertEqual((True, False), s.o.masks)
    s.lamps[0] = True
    s.wants = (WANT_RIGHT,)
    self.assertEqual(0, s.step())
    self.assertEqual(TAIL, s.o.state)  # never straight to the other side

  def test_refusals(self):
    cases = {
      "not engaged": {"engaged": False}, "not in D": {"drive": False}, "canValid": {"can_valid": False},
    }
    for name, kw in cases.items():
      s = Sim().warm()
      self.assertEqual([0] * 5, s.run(5, wants=(WANT_LEFT,), **kw), name)
      self.assertEqual(IDLE, s.o.state, name)

  def test_conflicting_wants(self):
    s = Sim().warm()
    self.assertEqual([0] * 5, s.run(5, wants=(WANT_LEFT, WANT_RIGHT)))

  def test_lamp_on(self):
    s = Sim().warm()
    s.lamps = [False, True]
    self.assertEqual([0] * 5, s.run(5, wants=(WANT_LEFT,)))

  def test_lever_stale(self):
    s = Sim()
    s.run(250)
    s.o.lever_ns = s.t - drive.LEVER_FRESH_NS - 1
    self.assertEqual(0, s.o.step(Inputs(s.t, (False, False), True, True, True, (WANT_LEFT,), s.panda, s.t)))

  def test_driver_recently(self):
    s = Sim().warm()
    s.lever = lever_frame(tap_left=True)
    s.run(20)
    s.lever = lever_frame()
    self.assertEqual([0] * 150, s.run(150, wants=(WANT_LEFT,)))  # 2 s quiet after the last lever activity
    self.assertEqual(LEFT, s.run(60, wants=(WANT_LEFT,))[-1])

  def test_panda(self):
    for name, kw in (("no piggyback bit", {"param": 1033}), ("busOff", {"bus_off": (False, True, False)})):
      s = Sim().warm()
      s.panda = panda(**kw)
      self.assertEqual(0, s.o.step(Inputs(s.t + STEP, (False, False), True, True, True, (WANT_LEFT,), s.panda, s.t)), name)
    s = Sim().warm()
    self.assertEqual(0, s.o.step(Inputs(s.t + STEP, (False, False), True, True, True, (WANT_LEFT,), None, 0)))


class TestHandover(unittest.TestCase):
  """user 2026-12-19: a lane change still under way when the driver's one-touch runs out keeps its lamp"""

  def one_touch(self, side="left"):
    s = Sim().warm()
    while s.n % 20 != 19:
      s.step()
    s.lever = lever_frame(tap_left=side == "left", tap_right=side == "right")
    s.lamps = [side == "left", side == "right"]
    s.step()  # the single tap frame; its flashes (the lamp, as carstate reads it) run on for ~4.6 s
    s.lever = lever_frame()
    s.lane_change_only = True
    return s

  def test_only_for_the_lane_change_trigger(self):
    s = self.one_touch()
    s.lane_change_only = False  # a turn or navi want: the driver's lamp, maybe waiting in preLaneChange, is left alone
    self.assertEqual([0] * 300, s.run(300, wants=(WANT_LEFT,)))
    self.assertEqual((False, False), s.o.masks)

  def test_takes_over_the_driver_lamp_after_the_quiet_time(self):
    s = self.one_touch()
    outs = s.run(150, wants=(WANT_LEFT,))  # the lane change starts at once; the lever is 1.5 s quiet
    self.assertEqual([0] * 150, outs)
    outs = s.run(60, wants=(WANT_LEFT,))
    self.assertIn(LEFT, outs)
    self.assertEqual(LEFT, outs[-1])
    self.assertEqual((True, False), s.o.masks)  # DesireHelper no longer reads the lamp as the driver's
    self.assertEqual("start", [e for e in s.o.events if e["action"] == "start"][-1]["action"])
    self.assertTrue([e for e in s.o.events if e["action"] == "start"][-1]["handover"])
    # the one-touch would have ended at ~4.6 s; ours keeps the lamp on: no give-up
    self.assertEqual([LEFT] * 400, s.run(400, wants=(WANT_LEFT,)))
    self.assertTrue(s.o.lamp_seen)
    # the lane change ends: our request stops, the lamp goes off, the owner is idle again
    self.assertEqual(0, s.step(wants=()))
    self.assertEqual(TAIL, s.o.state)
    s.lamps = [False, False]
    s.step(wants=())
    self.assertEqual((IDLE, (False, False)), (s.o.state, s.o.masks))

  def test_no_lamp_after_the_one_touch_gives_up(self):
    s = self.one_touch()
    s.run(210, wants=(WANT_LEFT,))
    self.assertEqual(LEFT, s.step(wants=(WANT_LEFT,)))
    self.assertFalse(s.o.lamp_seen)  # the driver's flashes do not count as ours
    s.run(234, wants=(WANT_LEFT,))  # to ~4.46 s after the tap: still the driver's one-touch
    self.assertEqual(LEFT, s.step(wants=(WANT_LEFT,)))
    s.lamps = [False, False]  # our requests never lit it
    outs = s.run(int((drive.ONE_TOUCH_NS + drive.NO_LAMP_NS) / STEP) - 446 - 2, wants=(WANT_LEFT,))
    self.assertEqual(LEFT, outs[-1])  # the give-up counts from the end of the one-touch
    outs = s.run(5, wants=(WANT_LEFT,))
    self.assertEqual(0, outs[-1])
    self.assertEqual("no lamp", [e for e in s.o.events if e["action"] == "end"][-1]["why"])

  def test_not_over_a_lamp_whose_lever_is_older_than_a_one_touch(self):
    s = self.one_touch()
    s.run(int(drive.ONE_TOUCH_NS / STEP))  # the lamp is still on, the tap is a one-touch ago (review r2)
    self.assertEqual([0] * 300, s.run(300, wants=(WANT_LEFT,)))

  def test_not_over_the_other_side(self):
    s = self.one_touch("right")
    self.assertEqual([0] * 300, s.run(300, wants=(WANT_LEFT,)))

  def test_not_over_the_hazard(self):
    s = Sim().warm()
    s.hazard, s.lamps = True, [True, True]
    s.run(20)
    s.hazard = False
    self.assertEqual([0] * 300, s.run(300, wants=(WANT_LEFT,)))

  def test_not_over_a_lamp_the_lever_did_not_ask_for(self):
    s = Sim().warm()  # no lever activity at all, yet a lamp is on
    s.lamps = [True, False]
    self.assertEqual([0] * 300, s.run(300, wants=(WANT_LEFT,)))


class TestEnd(unittest.TestCase):
  def lit(self, side=WANT_LEFT):
    s = Sim().warm()
    s.wants = (side,)
    s.run(20)
    s.lamps[0 if side == WANT_LEFT else 1] = True
    s.run(20)
    return s

  def test_tail_masks_until_the_lamp_goes_off(self):
    s = self.lit()
    s.wants = ()
    self.assertEqual(0, s.step())
    self.assertEqual(TAIL, s.o.state)
    self.assertEqual((True, False), s.o.masks)
    s.run(50)
    self.assertEqual((True, False), s.o.masks)
    s.lamps[0] = False
    s.step()
    self.assertEqual((IDLE, (False, False)), (s.o.state, s.o.masks))
    s.wants = (WANT_LEFT,)
    self.assertEqual(0, s.run(140)[-1])  # min off-time from the end
    self.assertEqual(LEFT, s.run(20)[-1])

  def test_no_lamp_gives_up(self):
    s = Sim().warm()
    s.wants = (WANT_LEFT,)
    out = s.run(110)
    self.assertEqual([LEFT] * 100 + [0] * 10, out)
    self.assertEqual(IDLE, s.o.state)
    self.assertEqual([0] * 890, s.run(890))  # GIVE_UP_OFF_NS
    self.assertIn(LEFT, s.run(120))

  def test_max_on(self):
    s = self.lit()
    out = s.run(drive.MAX_ON_NS // STEP)
    self.assertEqual(0, out[-1])

  def test_gate_ends_it(self):
    for kw in ({"engaged": False}, {"drive": False}):
      s = self.lit()
      self.assertEqual(0, s.step(**kw))
      self.assertEqual(TAIL, s.o.state)


class TestDriver(unittest.TestCase):
  """the lever wins at once; the side the driver chose is never masked"""

  def lit(self):
    s = TestEnd().lit()
    self.assertEqual(LEFT, s.step())
    return s

  def lever(self, s, **kw):
    s.lever = lever_frame(**kw)
    while s.n % 20:  # up to the next lever frame
      out = s.step()
    out = s.step()
    return out

  def test_same_side_lever_takes_the_lamp(self):
    for kw in ({"left": True}, {"tap_left": True}):
      s = self.lit()
      s.lever = lever_frame(**kw)
      outs = [s.step() for _ in range(20)]
      self.assertEqual(0, outs[-1], kw)
      i = outs.index(0)
      self.assertEqual([LEFT] * i, outs[:i])
      self.assertEqual((IDLE, (False, False)), (s.o.state, s.o.masks), kw)  # the driver's lamp reads as the driver's

  def test_one_tap_frame_takes_the_lamp_at_once(self):
    s = self.lit()
    s.lever = lever_frame(tap_left=True)
    while s.n % 20 != 19:
      s.step()
    s.step()  # the only tap frame; the driver's 5 flashes run on from it
    s.lever = lever_frame()
    self.assertEqual((IDLE, (False, False)), (s.o.state, s.o.masks))

  def test_other_side_lever(self):
    s = self.lit()
    s.lever = lever_frame(right=True)
    s.run(20)
    s.lamps[1] = True  # the driver's right lamp; ours is still in its tail
    s.step()
    self.assertEqual(TAIL, s.o.state)
    self.assertEqual((True, False), s.o.masks)  # DesireHelper sees the right blinker alone
    s.lamps[0] = False
    s.step()
    self.assertEqual((IDLE, (False, False)), (s.o.state, s.o.masks))

  def test_hazard(self):
    s = self.lit()
    s.hazard = True
    s.run(20)
    s.lamps = [True, True]
    s.run(5)
    self.assertEqual((IDLE, (False, False)), (s.o.state, s.o.masks))
    self.assertNotEqual(LATCHED, s.o.state)


class TestLatch(unittest.TestCase):
  """stop conditions while ON or in the tail: cancel and stay off until card restarts"""

  def latched(self, s, reason):
    self.assertEqual(LATCHED, s.o.state, reason)
    self.assertIn(reason, s.o.latched)
    s.lamps = [False, False]
    s.wants = (WANT_LEFT,)
    self.assertEqual([0] * 3000, s.run(3000))  # 30 s with every gate open
    self.assertEqual((False, False), s.o.masks)

  def test_other_lamp_without_the_driver(self):
    s = TestEnd().lit()
    s.lamps[1] = True
    self.assertEqual(0, s.step())
    self.latched(s, "lamp on the other side")

  def test_can_valid(self):
    s = TestEnd().lit()
    self.assertEqual(0, s.step(can_valid=False))
    self.latched(s, "canValid")

  def test_bus_counters(self):
    for kw, reason in (({"errors": (1, 0, 0)}, "totalErrorCnt"), ({"overflow": 1}, "txBufferOverflow"),
                       ({"bus_off": (False, False, True)}, "busOff"), ({"errors": (0, 5, 0)}, "bus 1")):
      s = TestEnd().lit()
      out = s.run(10, panda_kw=kw)
      self.assertEqual(0, out[-1], reason)
      self.latched(s, reason)

  def test_counters_in_the_tail(self):
    s = TestEnd().lit()
    s.wants = ()
    s.step()
    self.assertEqual(TAIL, s.o.state)
    s.run(10, panda_kw={"errors": (1, 0, 0)})
    self.latched(s, "totalErrorCnt")

  def test_tx_stall(self):
    s = TestEnd().lit()
    for _ in range(60):
      s.tx[0] -= 10 if s.n % 10 == 9 else 0  # bus 0 TX holds still while RX rises
      s.step()
    self.latched(s, "TX stalled")

  def test_lamp_stuck_after_the_end(self):
    s = TestEnd().lit()
    s.wants = ()
    s.run(drive.TAIL_NS // STEP + 1)
    self.latched(s, "still on")

  def test_idle_counters_are_not_ours(self):
    s = Sim().warm()
    s.run(10, panda_kw={"errors": (3, 3, 3)})  # e.g. the boot burst on bus 1
    s.wants = (WANT_LEFT,)
    self.assertEqual(LEFT, s.run(5, panda_kw={"errors": (3, 3, 3)})[-1])


def can_list(frames):
  return [(0, frames)]


class TestObserve(unittest.TestCase):
  """BlinkerPiggyback.observe: card's CarState gets our lamp masked; mode 0 and 1 leave it alone"""

  class SM:
    def __init__(self, panda_state, enabled=True, t=0):
      cc = car.CarControl.new_message()
      cc.enabled = enabled
      self.data = {"pandaStates": [panda_state], "carControl": cc.as_reader()}
      self.seen = {"pandaStates": True, "oniqBlinker": True}
      self.logMonoTime = {"pandaStates": t, "oniqBlinker": t}

    def __getitem__(self, key):
      return self.data[key]

    def __setitem__(self, key, value):
      self.data[key] = value

    def update(self, timeout=0):
      pass

  def wants_sm(self, sides, t):
    msg = log.Event.new_message()
    w = msg.init("oniqBlinker").init("wants", len(sides))
    for x, side in zip(w, sides, strict=True):
      x.side = side
    sm = self.SM(panda(), t=t)
    sm["oniqBlinker"] = msg.oniqBlinker.as_reader()
    return sm

  def test_lane_change_only_flag_comes_from_the_reasons(self):
    from openpilot.cereal import custom
    for reasons, expect in (([custom.OniqBlinker.Reason.laneChange], True), ([custom.OniqBlinker.Reason.navi], False),
                            ([custom.OniqBlinker.Reason.laneChange, custom.OniqBlinker.Reason.turn], False), ([], False)):
      bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
      assert bp.owner is not None
      t = 1_000 * MS
      sm = self.wants_sm([0] * len(reasons), t)
      msg = log.Event.new_message()
      w = msg.init("oniqBlinker").init("wants", len(reasons))
      for x, r in zip(w, reasons, strict=True):
        x.side, x.reason = 0, r
      sm["oniqBlinker"] = msg.oniqBlinker.as_reader()
      with patch.object(bp.owner, "step", return_value=0) as step:
        bp.observe(self.cs(), can_list([]), self.SM(panda(), t=t), wants_sm=sm, now=t)
        self.assertEqual(expect, step.call_args.args[0].lane_change_only, reasons)

  def cs(self, left=False, right=False):
    from opendbc.car.structs import CarState
    c = CarState()
    c.leftBlinker, c.rightBlinker, c.canValid, c.gearShifter = left, right, True, CarState.GearShifter.drive
    return c

  def run_frames(self, bp, n, sides, left_lamp_after=None):
    t, out = 1_000 * MS, []
    for i in range(n):
      t += STEP
      cs = self.cs(left=left_lamp_after is not None and i >= left_lamp_after)
      frames = [(0x3C1, lever_frame(), 0)] if i % 20 == 0 else []
      bp.observe(cs, can_list(frames), self.SM(panda(), t=t), wants_sm=self.wants_sm(sides, t), now=t)
      out.append((bp.blink, cs.leftBlinker))
    return out

  def test_mask(self):
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
    out = self.run_frames(bp, 300, [0], left_lamp_after=15)  # Side left = 0; the lamp lights 0.15 s after the start
    self.assertEqual([LEFT] * 300, [b for b, _ in out])
    self.assertFalse(any(lamp for _, lamp in out))  # our lamp never reaches the published CarState

  def test_off_modes_untouched(self):
    for mode in (0, 1):
      bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: mode}))
      out = self.run_frames(bp, 300, [0], left_lamp_after=250)
      self.assertEqual([0] * 300, [b for b, _ in out])
      self.assertEqual([i >= 250 for i in range(300)], [lamp for _, lamp in out])

  def test_stale_wants_are_none(self):
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
    t = 1_000 * MS
    for i in range(300):
      t += STEP
      frames = [(0x3C1, lever_frame(), 0)] if i % 20 == 0 else []
      bp.observe(self.cs(), can_list(frames), self.SM(panda(), t=t), wants_sm=self.wants_sm([0], t - 400 * MS), now=t)
      self.assertEqual(0, bp.blink)


class TestDesireHelper(unittest.TestCase):
  """our lamp, masked, never moves DesireHelper; the driver's lever does. Both LaneChangeNeedTorque values."""

  def dh_states(self, need_torque, lever_at=None):
    from opendbc.car.structs import CarState
    from openpilot.oniq.lanechange.lever import LeverDesireHelper
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
    dh = LeverDesireHelper(need_torque=need_torque, lever_min_kph=0)
    obs = TestObserve()
    t, states = 1_000 * MS, []
    for i in range(1000):
      t += STEP
      cs = CarState()
      cs.vEgo, cs.canValid, cs.gearShifter = 25.0, True, CarState.GearShifter.drive
      cs.leftBlinker = i >= 15  # the lamp: ours from 0.15 s after the start, the driver's once the lever is used
      cs.steeringPressed, cs.steeringTorque = True, 200.0  # torque toward the left, the stock start condition
      lever = lever_frame(left=lever_at is not None and i >= lever_at)
      frames = [(0x3C1, lever, 0)] if i % 20 == 0 else []
      bp.observe(cs, can_list(frames), obs.SM(panda(), t=t), wants_sm=obs.wants_sm([0], t), now=t)
      if i % 5 == 0:  # modeld runs at 20 Hz on the published CarState
        dh.update(cs, True, 0.0)
        states.append(dh.lane_change_state)
    return states

  def test_our_lamp_never_starts_a_lane_change(self):
    for need_torque in (0, 1):
      self.assertEqual({log.LaneChangeState.off}, set(self.dh_states(need_torque)), need_torque)

  def test_the_driver_lever_does(self):
    for need_torque in (0, 1):
      states = self.dh_states(need_torque, lever_at=600)
      self.assertNotEqual({log.LaneChangeState.off}, set(states[121:]), need_torque)


class TestCard(OpenpilotTestCase):
  """card.py: state_update hands each CAN batch to observe, and returns (and publishes) the CarState it masked"""

  def test_state_update_masks(self):
    from opendbc.car.car_helpers import interfaces
    from openpilot.selfdrive.car import card
    for mode, masked in ((2, True), (0, False)):
      Params().put_bool("OpenpilotEnabledToggle", True, block=True)
      Params().put(PARAM_MODE, mode, block=True)
      CI = CarInterface(ioniq9_params())
      c = card.Car(CI, interfaces[CI.CP.carFingerprint].RadarInterface(CI.CP))
      bp = c.blinker_piggyback
      if bp.owner is not None:
        def step(i, o=bp.owner):
          o.masks = (True, False)  # as while our left lamp is on
          return 0
        bp.owner.step = step
        bp.wants_sm = TestObserve().wants_sm([], 0)
      orig_update = c.CI.update

      def update(can_list, orig=orig_update):
        CS = orig(can_list)
        CS.leftBlinker = True
        return CS
      with patch.object(c.CI, "update", update), patch.object(card.messaging, "drain_sock_raw", return_value=[]):
        CS, _ = c.state_update()
      self.assertEqual(not masked, CS.leftBlinker, mode)


class TestWire(OpenpilotTestCase):
  """blinkerd -> oniqBlinker -> card's own SubMaster, over real msgq sockets (every other test uses fakes)"""

  def test_a_published_want_reaches_the_owner(self):
    import time
    from openpilot.cereal import messaging
    from openpilot.oniq.blinker import blinkerd
    from openpilot.oniq.blinker.tests import test_triggers as tt
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
    assert bp.owner is not None
    step = self.enterContext(patch.object(bp.owner, "step", wraps=bp.owner.step))

    def observe():
      t = time.monotonic_ns()
      bp.observe(TestObserve().cs(), can_list([]), TestObserve.SM(panda(), t=t))

    observe()  # card subscribes before blinkerd publishes
    d = blinkerd.Daemon(tt.FakeSM(tt.model("laneChangeStarting", "right")), messaging.PubMaster(["oniqBlinker"]),
                        tt.FakeParams({"OniqBlinkerLaneChange"}))
    for _ in range(50):
      d.tick()
      time.sleep(0.01)
      observe()
      if step.call_args.args[0].wants:
        break
    self.assertEqual((WANT_RIGHT,), step.call_args.args[0].wants)


if __name__ == "__main__":
  unittest.main()


class TestNoSecondLaneChange(unittest.TestCase):
  """review D1 (2026-12-19), coupled on the default path (lamp hold + OniqLeverLaneChange): the driver one-touches left,
  the lever start follows, blinkerd's want is the helper's own laneChangeStarting + 0.5 s hold, the owner hands over and
  holds the lamp. A latch or an idle must never show our own lit lamp as a fresh blinker: one lever input, one change."""

  TAP = 300  # frames of 10 ms

  def run_drive(self, latch_at=None, after_ms=600, tap2=None, gap_ms=None):
    """gap_ms: after our request ends the lamp stays on 0.6 s, goes off for gap_ms, then relights for 4 s, no lever"""
    from types import SimpleNamespace
    from opendbc.car.structs import CarState
    from openpilot.oniq.lanechange.cancel import LeverVeto
    from openpilot.oniq.lanechange.lever import LeverDesireHelper
    from openpilot.selfdrive.modeld.constants import ModelConstants
    n = len(ModelConstants.T_IDXS)

    def line(y):
      return SimpleNamespace(y=[y] * n)
    model = SimpleNamespace(laneLines=[line(-5.4), line(-1.8), line(1.8), line(5.4)], laneLineProbs=[0.9] * 4,
                            roadEdges=[line(-9.0), line(9.0)])
    starting = log.LaneChangeState.laneChangeStarting
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
    assert bp.owner is not None
    dh = LeverDesireHelper(need_torque=0, lever_min_kph=40)
    veto, obs = LeverVeto(), TestObserve()
    t = 1_000 * MS
    start_frame = last_starting = req_end = None
    errors = (0, 0, 0)
    starts = []
    for i in range(2500):
      t += STEP
      frames = []
      if i % 20 == 0:  # 0x3C1 at 5 Hz: tap+position for 3 samples (a one-touch), else neutral
        tapping = any(tap is not None and tap <= i < tap + 60 for tap in (self.TAP, tap2))
        frames = [(0x3C1, lever_frame(left=tapping, tap_left=tapping), 0), (0x413, lamp_frame(), 0)]
      # the lamp as CarState reads it: the one-touch (4.08 s + 0.5 s hold), our request, then after_ms more
      one_touch = any(tap is not None and tap + 13 <= i < tap + 458 for tap in (self.TAP, tap2))
      req = bp.owner.state == drive.ON and bp.owner.side == LEFT
      if req:
        req_end = None
      elif req_end is None and any(e["action"] == "start" for e in bp.owner.events):
        req_end = i
      k = i - req_end if req_end is not None else -1
      if gap_ms is None:
        after = 0 <= k < after_ms // 10
      else:
        after = 0 <= k < 60 or 60 + gap_ms // 10 <= k < 60 + gap_ms // 10 + 400
      lamp = one_touch or req or after
      if dh.lane_change_state == starting and dh.lane_change_direction == log.LaneChangeDirection.left:
        last_starting = i
      want = [0] if last_starting is not None and i - last_starting <= 50 else []  # triggers.py: Starting + 0.5 s
      if latch_at is not None and latch_at(i, bp.owner, dh):
        errors = (errors[0] + 1, 0, 0)  # a bus 0 error count rise: a latch
      cs = CarState()
      cs.vEgo, cs.canValid, cs.gearShifter, cs.leftBlinker = 25.0, True, CarState.GearShifter.drive, lamp
      veto.observe([(t, frames)])
      bp.observe(cs, can_list(frames), obs.SM(panda(errors=errors), t=t), wants_sm=obs.wants_sm(want, t), now=t)
      if i % 5 == 0:  # modeld at 20 Hz on the published CarState; the change completes 3 s after its start
        dh.before_inference(cs, veto.state, t)
        prev = dh.lane_change_state
        dh.update(cs, True, 1.0 if start_frame is not None and i - start_frame < 300 else 0.0, model)
        if dh.lane_change_state == starting and prev != starting:
          starts.append(i)
          start_frame = i
    return bp.owner, starts

  def check(self, owner, starts, action, why):
    self.assertEqual(1, len(starts), (starts, owner.events))
    self.assertLess(starts[0], self.TAP + 50)  # the driver's own change, from the lever
    self.assertTrue(any(e["action"] == action and why in (e.get("why") or e.get("reason") or "") for e in owner.events),
                    owner.events)

  def test_lamp_goes_off(self):
    self.check(*self.run_drive(), "idle", "lamp off")

  def test_latch_in_the_want_hold(self):
    owner, starts = self.run_drive(lambda i, o, d: o.state == drive.ON and d.lane_change_state == 0 and i % 7 == 0)
    self.check(owner, starts, "latch", "totalErrorCnt")

  def test_latch_in_the_tail(self):
    self.check(*self.run_drive(lambda i, o, d: o.state == TAIL), "latch", "totalErrorCnt")

  def test_lamp_stays_on(self):
    self.check(*self.run_drive(after_ms=4600), "latch", "still on")

  def test_relight_without_a_lever(self):
    """review r2: the car restarts a flash sequence after a gap; the hold survives the off time"""
    for gap in (300, 800, 1500, 2500):
      owner, starts = self.run_drive(gap_ms=gap)
      self.check(owner, starts, "idle", "lamp off")
      self.assertEqual(1, sum(e["action"] == "start" for e in owner.events), (gap, owner.events))

  def test_relight_then_the_same_side_lever(self):
    owner, starts = self.run_drive(gap_ms=800, tap2=1500)  # relit at ~1471 with no lever, then the driver's tap
    self.assertEqual(2, len(starts), (starts, owner.events))
    self.assertTrue(1500 <= starts[1] < 1550, starts)

  def test_second_one_touch(self):
    for latch in (None, lambda i, o, d: o.state == TAIL and i < 1000):
      owner, starts = self.run_drive(latch, tap2=1500)
      self.assertEqual(2, len(starts), (starts, owner.events))
      self.assertTrue(1500 <= starts[1] < 1550, starts)

  def test_a_second_tap_after_the_latch_is_the_driver(self):
    owner, starts = self.run_drive(after_ms=4600, tap2=1000)  # latched at ~921, the lamp still on: the lever claims it
    self.assertEqual(2, len(starts), (starts, owner.events))
    self.assertTrue(1000 <= starts[1] < 1050, starts)


class TestHold(unittest.TestCase):
  """drive.py's invariant (review D1): after a latch or an idle our side stays masked while its raw lamp is on, until the
  lamp goes off or the driver's lever asks for that side"""

  def stuck(self):
    s = TestEnd().lit()
    s.wants = ()
    s.run(drive.TAIL_NS // STEP + 1)
    self.assertEqual((LATCHED, (True, False)), (s.o.state, s.o.masks))
    return s

  def test_until_the_driver_claims_it(self):
    s = self.stuck()
    s.run(500)
    self.assertEqual((True, False), s.o.masks)
    s.lamps[0] = False
    s.run(250)
    self.assertEqual((False, False), s.o.masks)
    s.lamps[0] = True  # relit with no lever (review r2): still ours
    s.step()
    self.assertEqual((True, False), s.o.masks)

  def test_the_same_side_lever_claims_it(self):
    s = self.stuck()
    s.lever = lever_frame(tap_left=True)
    s.run(20)
    self.assertEqual((False, False), s.o.masks)

  def test_a_lever_before_our_start_does_not(self):
    s = TestHandover().one_touch()
    s.run(300, wants=(WANT_LEFT,))  # handover after the quiet time
    self.assertEqual(drive.ON, s.o.state)
    s.run(10, wants=(), panda_kw={"errors": (1, 0, 0)})
    self.assertEqual((LATCHED, (True, False)), (s.o.state, s.o.masks))

  def test_idle_while_the_driver_is_recent(self):
    s = TestHandover().one_touch()
    s.run(205, wants=(WANT_LEFT,))  # handover ~2.05 s after the one-touch
    self.assertEqual(drive.ON, s.o.state)
    s.run(10, wants=())  # end; the lamp stays on until the tail runs out, 4.6 s after the tap
    s.run(drive.TAIL_NS // STEP + 1)
    self.assertEqual("driver owns the lamp", [e for e in s.o.events if e["action"] == "idle"][-1]["why"])
    self.assertEqual((IDLE, (True, False)), (s.o.state, s.o.masks))  # the tap came before our start: still ours

  def test_other_lamp(self):
    s = self.stuck()
    s.lamps[1] = True  # no lever for it (or the hazard): both show, never one side
    s.step()
    self.assertEqual((False, False), s.o.masks)
    s.lever = lever_frame(right=True)
    s.run(20)
    self.assertEqual((True, False), s.o.masks)  # the driver's right lamp alone
