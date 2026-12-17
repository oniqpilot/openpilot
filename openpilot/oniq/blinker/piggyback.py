"""Which turn lamp openpilot asks the SPAS2 blinker piggyback for (Ioniq 9, camera-SCC harness).

The output path: the opendbc controller sends a SPAS2 request every frame while CarControl.leftBlinker/rightBlinker is
set and HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK is in the panda safety param; the panda copies the parking ECU's next
SPAS2, sets BLINKER_CONTROL and sends it right behind (opendbc safety hyundai_canfd.h, panda fdcan.h). This module is the
host side of that: whether the flag is set, and what goes into CarControl's blinker fields.

User decision 2026-12-17 (card blinker-option-a): build the output only. When to light the lamp is a separate decision,
so the only sources are a one-shot test request and, opted in, openpilot's own lane change. No navigation trigger.

Settings:
  OniqBlinkerPiggyback (default 0): 0 off: the flag is cleared and CarControl passes unchanged (no behavior change).
    1 test requests only (the parked E1-A test): openpilot's lane-change blinkers are masked.
    2 test requests and openpilot's lane change (CarControl as controlsd set it: laneChangeDirection while a lane
      change is on).
    Read once at start (the panda flag is set with the safety mode); a change needs an onroad restart.
  OniqBlinkerTest (one-shot): "left <ms>" or "right <ms>" (100-3000 ms) asks for one lamp request; "cancel" ends one.
    Read and removed by card; a request that fails a gate when read is dropped, never deferred.

Host gates (the panda gates the stock frame itself):
  every request: not with both lamps on (hazard) or the other side's lamp on, at most MAX_REQUEST_S continuous, then
    the source must drop before the next one (no silent extension);
  test request start: gear P, standstill, openpilot not engaged, no lamp on. It ends on its time, a cancel, a gear
    change, engagement or a brake press.
"""
from dataclasses import dataclass

from opendbc.car.hyundai.values import HyundaiSafetyFlags
from opendbc.car.structs import CarParams, car
from openpilot.common.swaglog import cloudlog

PARAM_MODE = "OniqBlinkerPiggyback"
PARAM_TEST = "OniqBlinkerTest"
SPAS_PIGGYBACK = int(HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK)
ANGLE_CAMERA_SCC = int(HyundaiSafetyFlags.CAMERA_SCC | HyundaiSafetyFlags.CANFD_ANGLE_STEERING)

MODE_OFF, MODE_TEST, MODE_LANE_CHANGE = 0, 1, 2
LEFT, RIGHT = 3, 4
PARK = car.CarState.GearShifter.park
TEST_MIN_MS, TEST_MAX_MS = 100, 3000
MAX_REQUEST_S = 12.0       # stock lane change times out after 10 s in laneChangeStarting
PARAM_READ_NS = 100_000_000  # the test param is read at 10 Hz


def eligible(CP) -> bool:
  """the panda accepts the flag only on hyundaiCanfd with angle steering on the camera-SCC harness"""
  if CP.passive or not len(CP.safetyConfigs):
    return False
  sc = CP.safetyConfigs[-1]
  return sc.safetyModel == CarParams.SafetyModel.hyundaiCanfd and (sc.safetyParam & ANGLE_CAMERA_SCC) == ANGLE_CAMERA_SCC and \
    not sc.safetyParam & HyundaiSafetyFlags.CANFD_LKA_STEER_MSG


def read_mode(params) -> int:
  try:
    mode = int(params.get(PARAM_MODE, return_default=True) or 0)
  except (TypeError, ValueError):
    mode = MODE_OFF
  return mode if mode in (MODE_TEST, MODE_LANE_CHANGE) else MODE_OFF


def parse_test(raw) -> tuple[str, int] | None:
  """("left"|"right", ms), ("cancel", 0) or None for anything else"""
  if isinstance(raw, bytes):
    raw = raw.decode(errors="replace")
  if not isinstance(raw, str):
    return None
  parts = raw.strip().lower().split()
  if parts == ["cancel"]:
    return ("cancel", 0)
  if len(parts) == 2 and parts[0] in ("left", "right") and parts[1].isdigit():
    ms = int(parts[1])
    if TEST_MIN_MS <= ms <= TEST_MAX_MS:
      return (parts[0], ms)
  return None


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
    self.blink = 0             # what CarControl asks for this frame
    self.source_start_ns = 0   # when the current continuous request started
    self.capped = False        # MAX_REQUEST_S reached: nothing until the source drops
    if self.mode:
      cloudlog.event("oniq_blinker_piggyback", mode=self.mode)

  def _read_test(self, CS, CC, now_ns: int):
    if self.last_read_ns is not None and now_ns - self.last_read_ns < PARAM_READ_NS:
      return
    self.last_read_ns = now_ns
    raw = self.params.get(PARAM_TEST)
    if raw is None:
      return
    self.params.remove(PARAM_TEST)  # consumed once
    req = parse_test(raw)
    if req is None:
      cloudlog.event("oniq_blinker_test", result="invalid", raw=str(raw)[:32])
    elif req[0] == "cancel":
      cloudlog.event("oniq_blinker_test", result="cancel", active=self.test is not None)
      self.test = None
    else:
      ok = CS.gearShifter == PARK and CS.standstill and not CC.enabled and not CS.leftBlinker and not CS.rightBlinker and not CS.brakePressed
      cloudlog.event("oniq_blinker_test", result="start" if ok else "refused", side=req[0], ms=req[1],
                     gear=str(CS.gearShifter), standstill=CS.standstill, enabled=CC.enabled,
                     lamps=[CS.leftBlinker, CS.rightBlinker], brake=CS.brakePressed)
      if ok:
        self.test = TestRequest(LEFT if req[0] == "left" else RIGHT, now_ns + req[1] * 1_000_000)

  def _test_blink(self, CS, CC, now_ns: int) -> int:
    if self.test is None:
      return 0
    if now_ns >= self.test.end_ns or CS.gearShifter != PARK or CC.enabled or CS.brakePressed:
      cloudlog.event("oniq_blinker_test", result="end", timeout=now_ns >= self.test.end_ns)
      self.test = None
      return 0
    return self.test.blink

  def requested(self, CS, CC, now_ns: int) -> int:
    """the BLINKER_CONTROL asked for this frame: 0, LEFT or RIGHT"""
    self._read_test(CS, CC, now_ns)
    blink = self._test_blink(CS, CC, now_ns)
    if not blink and self.mode == MODE_LANE_CHANGE:
      blink = LEFT if CC.leftBlinker else RIGHT if CC.rightBlinker else 0

    # never against the hazard or the other side's lamp
    other_lamp = CS.rightBlinker if blink == LEFT else CS.leftBlinker
    if blink and (other_lamp or (CS.leftBlinker and CS.rightBlinker)):
      blink = 0

    if not blink:
      self.capped = False
    elif blink != self.blink:
      self.source_start_ns = now_ns
    if blink and not self.capped and now_ns - self.source_start_ns >= MAX_REQUEST_S * 1e9:
      self.capped = True
      cloudlog.event("oniq_blinker_capped", blink=blink)
    if self.capped:
      blink = 0
    self.blink = blink
    return blink

  def update(self, CS, CC, now_ns: int):
    """CarControl for the controller: unchanged when off, else with the blinker fields set to the request"""
    if not self.mode:
      return CC
    blink = self.requested(CS, CC, now_ns)
    left, right = blink == LEFT, blink == RIGHT
    if (CC.leftBlinker, CC.rightBlinker) == (left, right):
      return CC
    CC = CC.as_builder()
    CC.leftBlinker, CC.rightBlinker = left, right
    return CC.as_reader()  # the controller calls as_builder() on the fields: it needs a reader, like card's own CC
