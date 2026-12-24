"""Which turn lamp openpilot asks the SPAS2 blinker piggyback for (Ioniq 9, camera-SCC harness).

The output path: the opendbc controller sends a SPAS2 request every frame while CarControl.leftBlinker/rightBlinker is
set and HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK is in the panda safety param; the panda copies the parking ECU's next
SPAS2, sets BLINKER_CONTROL and sends it right behind (opendbc safety hyundai_canfd.h, panda fdcan.h). This module is the
host side of that: whether the flag is set, and what goes into CarControl's blinker fields.

User decision 2026-12-17 (card blinker-option-a): build the output, tested parked with one-shot requests (mode 1).
User decision D3 2026-12-18: use it while driving (mode 2, drive.py): triggers in blinkerd (triggers.py), one owner in
card, the driver's lever from 0x3C1 (the earlier lane-change mode 2 was removed in review r1 because the lamp we lit read
as the driver's blinker; drive.py masks it). openpilot's own CarControl blinker fields are always replaced.

Settings:
  OniqLaneChangeLamp (BOOL, default 1, settings 「차선 변경 중 깜박이 유지」): mode 2 with the laneChange trigger on (user
    2026-12-19: 「깜박이 신호를 준다고해서, 기본 5번만 깜박이는게 아니라 차선변경이 될때까지 계속 켜둘수있도록 하면 좋겠어」). Off: the
    two settings below decide, as before.
  OniqBlinkerPiggyback (default 0): 0 off: the flag is cleared and CarControl passes unchanged (no behavior change).
    1 test requests (the parked E1-A test). 2 driving: drive.py decides the lamp from blinkerd's wants (each trigger
    has its own toggle, default off) and masks our lamp in CarState. Any other value is off. Read once at start (the
    panda flag is set with the safety mode); a change needs an onroad restart.
  OniqBlinkerTest: "left <ms>" or "right <ms>" (100-3000 ms) asks for one lamp request, "cancel" ends one; an optional
    last word (a token, e.g. a timestamp) makes each write distinct. card never writes the key: it acts when the value
    changes (read at 10 Hz), so a cancel written at any moment is seen at the next read and nothing can erase it. The
    value present when card starts is not acted on. A request that fails a gate when read is dropped, never deferred.

Host gates (the panda gates the stock frame itself): start with CarState.canValid (else gear, standstill and lamps may be
stale, review r1), in gear P, standstill, openpilot not engaged, no lamp on, no brake. It ends on its time, a cancel,
canValid dropping, a gear change, engagement or a brake press, and pauses while the other side's lamp or the hazard is on.
"""
import re
from dataclasses import dataclass

from opendbc.car.hyundai.values import HyundaiSafetyFlags
from opendbc.car.structs import CarParams, car
from openpilot.common.swaglog import cloudlog

PARAM_MODE = "OniqBlinkerPiggyback"
LANE_CHANGE_REASON = "laneChange"  # custom.OniqBlinker.Reason, compared by name (capnp enum)
PARAM_LANE_CHANGE_LAMP = "OniqLaneChangeLamp"  # on: drive mode with the laneChange source (user 2026-12-19, default on)
PARAM_TEST = "OniqBlinkerTest"
SPAS_PIGGYBACK = int(HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK)
ANGLE_CAMERA_SCC = int(HyundaiSafetyFlags.CAMERA_SCC | HyundaiSafetyFlags.CANFD_ANGLE_STEERING)

MODE_OFF, MODE_TEST, MODE_DRIVE = 0, 1, 2
LEFT, RIGHT = 3, 4
PARK = car.CarState.GearShifter.park
DRIVE = car.CarState.GearShifter.drive
TEST_MIN_MS, TEST_MAX_MS = 100, 3000
PARAM_READ_NS = 100_000_000  # the test param is read at 10 Hz
# ASCII digits only (str.isdigit() takes "²", which int() refuses), ASCII spaces or tabs between the words (\s would take
# Unicode spaces and newlines); an optional token of plain characters
TEST_RE = re.compile(r"(left|right)[ \t]+([0-9]{1,5})(?:[ \t]+[0-9A-Za-z_.:-]{1,40})?|cancel(?:[ \t]+[0-9A-Za-z_.:-]{1,40})?")


def eligible(CP) -> bool:
  """the panda honors the flag only on hyundaiCanfd with angle steering on the camera-SCC harness"""
  if CP.passive or not len(CP.safetyConfigs):
    return False
  sc = CP.safetyConfigs[-1]
  return sc.safetyModel == CarParams.SafetyModel.hyundaiCanfd and (sc.safetyParam & ANGLE_CAMERA_SCC) == ANGLE_CAMERA_SCC and \
    not sc.safetyParam & HyundaiSafetyFlags.CANFD_LKA_STEER_MSG


def read_mode(params) -> int:
  """OniqLaneChangeLamp on (its default) means drive mode, whatever OniqBlinkerPiggyback holds: the manager stores every
  key's default on first boot, so the older key's stored 0 (or a 1 left from the parked test) cannot be relied on to
  change. The parked test (mode 1) needs the lamp setting off."""
  try:
    if params.get_bool(PARAM_LANE_CHANGE_LAMP):
      return MODE_DRIVE
  except Exception:
    pass  # unreadable: fall back to OniqBlinkerPiggyback
  try:
    mode = int(params.get(PARAM_MODE, return_default=True) or 0)
  except (TypeError, ValueError):
    mode = MODE_OFF
  return mode if mode in (MODE_TEST, MODE_DRIVE) else MODE_OFF


def parse_test(raw) -> tuple[str, int] | None:
  """("left"|"right", ms), ("cancel", 0) or None for anything else; never raises"""
  if isinstance(raw, bytes):
    raw = raw.decode("ascii", errors="replace")
  if not isinstance(raw, str):
    return None
  m = TEST_RE.fullmatch(raw.strip().lower())
  if m is None:
    return None
  if m.group(1) is None:
    return ("cancel", 0)
  ms = int(m.group(2))
  return (m.group(1), ms) if TEST_MIN_MS <= ms <= TEST_MAX_MS else None


@dataclass
class TestRequest:
  blink: int
  end_ns: int


class BlinkerPiggyback:
  def __init__(self, CP, params):
    self.params = params
    self.mode = read_mode(params) if eligible(CP) else MODE_OFF
    if len(CP.safetyConfigs):
      sc = CP.safetyConfigs[-1]
      sc.safetyParam = (sc.safetyParam | SPAS_PIGGYBACK) if self.mode else (sc.safetyParam & ~SPAS_PIGGYBACK)
    self.test: TestRequest | None = None
    self.last_read_ns: int | None = None
    self.last_raw = params.get(PARAM_TEST) if self.mode == MODE_TEST else None  # a value from before this start is not acted on
    self.drive = None
    if self.mode == MODE_DRIVE:
      from openpilot.oniq.blinker import drive  # here, not at the top: drive -> monitor -> this module
      self.drive = drive
    self.owner = self.drive.DriveOwner() if self.drive else None
    self.wants_sm = None  # SubMaster(['oniqBlinker']), made at the first observe (tests pass their own)
    self.blink = 0
    self.held = 0  # 1 left, 2 right: we ask for this lamp and it is flashing (oniqLever.heldLamp)
    self.lit_ns = 0
    if self.mode:
      cloudlog.event("oniq_blinker_piggyback", mode=self.mode)

  def observe(self, CS, can_list, sm, wants_sm=None, now: int | None = None) -> None:
    """mode 2, every CAN batch before carState goes out: feed the owner and mask our lamp in CS (in place). Nothing
    when the mode is 0 or 1. sm: card's SubMaster (carControl, pandaStates); can_list: card's can_capnp_to_list."""
    d = self.drive
    if self.owner is None or d is None:
      return
    now = d.now_ns() if now is None else now
    if wants_sm is None:
      if self.wants_sm is None:
        from openpilot.cereal import messaging
        self.wants_sm = messaging.SubMaster(['oniqBlinker'])
      self.wants_sm.update(0)
      wants_sm = self.wants_sm
    for _, frames in can_list:
      self.owner.can(now, [f for f in frames if f[0] in (d.LEVER_ADDR, d.LAMP_ADDR)])
    wants: tuple[int, ...] = ()
    lane_change_only = False
    if wants_sm.seen['oniqBlinker'] and now - wants_sm.logMonoTime['oniqBlinker'] <= d.WANT_FRESH_NS:
      held = wants_sm['oniqBlinker'].wants
      wants = tuple(w.side.raw + 1 for w in held)  # Side left 0 / right 1 -> triggers LEFT / RIGHT
      lane_change_only = len(held) > 0 and all(w.reason == LANE_CHANGE_REASON for w in held)
    panda = None
    if sm.seen['pandaStates'] and len(sm['pandaStates']) and now - sm.logMonoTime['pandaStates'] <= d.PANDA_FRESH_NS:
      panda = sm['pandaStates'][0]
    cc = sm['carControl']
    self.blink = self.owner.step(d.Inputs(now, (CS.leftBlinker, CS.rightBlinker), CS.canValid, CS.gearShifter == DRIVE,
                                        cc.enabled, wants, panda, sm.logMonoTime['pandaStates'], lane_change_only))
    # a takeover can leave the lamp dark for up to 1.3 s (2026-12-20 14:01:51), and carState holds a flash for 0.5 s
    if self.blink and (CS.leftBlinker if self.blink == LEFT else CS.rightBlinker):
      self.lit_ns = now
    self.held = {LEFT: 1, RIGHT: 2}[self.blink] if self.blink and now - self.lit_ns <= d.NO_LAMP_NS else 0
    if self.owner.masks[0]:
      CS.leftBlinker = False
    if self.owner.masks[1]:
      CS.rightBlinker = False

  def _read_test(self, CS, CC, now_ns: int):
    if self.last_read_ns is not None and now_ns - self.last_read_ns < PARAM_READ_NS:
      return
    self.last_read_ns = now_ns
    raw = self.params.get(PARAM_TEST)
    if raw == self.last_raw:
      return
    self.last_raw = raw  # acted on once; the key is never written here (a cancel can not be erased)
    if raw is None:
      return
    req = parse_test(raw)
    if req is None:
      cloudlog.event("oniq_blinker_test", result="invalid", raw=repr(raw)[:48])
    elif req[0] == "cancel":
      cloudlog.event("oniq_blinker_test", result="cancel", active=self.test is not None)
      self.test = None
    else:
      ok = CS.canValid and CS.gearShifter == PARK and CS.standstill and not CC.enabled and not CS.leftBlinker and \
        not CS.rightBlinker and not CS.brakePressed
      cloudlog.event("oniq_blinker_test", result="start" if ok else "refused", side=req[0], ms=req[1], can_valid=CS.canValid,
                     gear=str(CS.gearShifter), standstill=CS.standstill, enabled=CC.enabled,
                     lamps=[CS.leftBlinker, CS.rightBlinker], brake=CS.brakePressed)
      self.test = TestRequest(LEFT if req[0] == "left" else RIGHT, now_ns + req[1] * 1_000_000) if ok else None

  def requested(self, CS, CC, now_ns: int) -> int:
    """the BLINKER_CONTROL asked for this frame: 0, LEFT or RIGHT"""
    self._read_test(CS, CC, now_ns)
    if self.test is None:
      return 0
    if now_ns >= self.test.end_ns or not CS.canValid or CS.gearShifter != PARK or CC.enabled or CS.brakePressed:
      cloudlog.event("oniq_blinker_test", result="end", timeout=now_ns >= self.test.end_ns, can_valid=CS.canValid)
      self.test = None
      return 0
    # never against the hazard or the other side's lamp (the request lights its own side itself)
    other_lamp = CS.rightBlinker if self.test.blink == LEFT else CS.leftBlinker
    return 0 if other_lamp else self.test.blink

  def update(self, CS, CC, now_ns: int):
    """CarControl for the controller: unchanged when off, else with the blinker fields set to the request"""
    if not self.mode:
      return CC
    blink = self.blink if self.mode == MODE_DRIVE else self.requested(CS, CC, now_ns)
    left, right = blink == LEFT, blink == RIGHT
    if (CC.leftBlinker, CC.rightBlinker) == (left, right):
      return CC
    CC = CC.as_builder()
    CC.leftBlinker, CC.rightBlinker = left, right
    return CC.as_reader()  # the controller calls as_builder() on the fields: it needs a reader, like card's own CC
