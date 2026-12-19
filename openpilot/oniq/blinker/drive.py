"""The one owner of the turn lamp while driving (OniqBlinkerPiggyback 2), inside card.

Inputs, every CAN batch: the driver's lever 0x3C1 and the lamp frame 0x413 (bus 0, decoded here from raw CAN so the car's
parser and canValid are untouched), CarState, carControl, pandaStates and blinkerd's oniqBlinker wants. Output: the
BLINKER_CONTROL card puts in CarControl (the panda piggyback sends it, opendbc + panda unchanged), and a mask on
CarState.left/rightBlinker.

The mask is the reason this file exists (report §7.7 of the piggyback work): the car's blinker state comes from the lamps,
so a lamp we light would read as the driver's blinker. With LaneChangeNeedTorque 0 (oniq/lanechange LeverDesireHelper)
that starts a lane change with no torque; with the stock rule it waits in preLaneChange for any torque that way. So while
our lamp is on, and through its off-tail, that side reads off in the published CarState. The driver's intent comes from
the lever, never from a lamp: any lever position or tap, or the hazard flag, ends ours at once and unmasks the side the
driver chose (a one-touch is a single 5 Hz frame followed by five flashes, so the lamp after it is the driver's).

States: IDLE -> ON(side) -> TAIL(side) -> IDLE, or LATCHED (until card restarts, i.e. the next onroad session).
  start   all wants on one side, carControl.enabled, gear D, canValid, a fresh lever frame and no lever or hazard for
          DRIVER_QUIET_NS, both lamps off, the min off-time over, a fresh pandaStates with the piggyback bit and no busOff
  end     the want goes or changes side, MAX_ON_NS, no lamp NO_LAMP_NS after the start (give up, GIVE_UP_OFF_NS), a gate
          above failing, or the driver (yield)
  latch   while ON or TAIL: the opposite lamp with no lever or hazard behind it, a bus counter / overflow / TX stall /
          busOff against the snapshot taken at the start (monitor.StopCheck, the E1-A stop conditions), canValid false,
          our lamp still on TAIL_NS after the end. The 12-17/12-18 drives (1.4 h): every counter flat after the boot
          burst on bus 1, so a rise during our lamp is ours.
  hold    leaving ON / TAIL by a latch or an idle never unmasks our side while its raw lamp is on, unless the driver's
          lever asked for that side after our start (review D1: else DesireHelper reads our own lamp as a fresh blinker
          and LaneChangeLeverOnly starts a second change with no lever), also after the lamp went off and relit; see
          _masks.
Every transition is a cloudlog event `oniq_blinker_drive` (no onroad alert).

Handover (user 2026-12-19, keep the lamp on until the lane change completes): a start is also allowed while the driver's
own lamp is on, on the wanted side only, once the driver's lever (last used on that side) has been quiet for
DRIVER_QUIET_NS. That is the one-touch flashing on (~4.08 s after a single lever frame): our request continues it, so a
lane change still under way when the flashes run out keeps its lamp. Only for the laneChange trigger's wants
(Inputs.lane_change_only): a turn or navi want over a driver's one-touch still waits for the lamp to go off, so a
driver's request waiting in preLaneChange is never masked. Until the one-touch would have ended
(ONE_TOUCH_NS after the lever frame) the lamp proves nothing, so "lamp seen" and the NO_LAMP give-up count from then.
"""
from dataclasses import dataclass
from typing import Protocol

from openpilot.common.swaglog import cloudlog
from openpilot.oniq.blinker.monitor import StopCheck, now_ns, snapshot  # noqa: F401  (now_ns: card's clock, as pandad's)
from openpilot.oniq.blinker.triggers import LEFT as WANT_LEFT, RIGHT as WANT_RIGHT

LEFT, RIGHT = 3, 4  # BLINKER_CONTROL, as piggyback.py
SPAS_PIGGYBACK = 8192
LEVER_ADDR, LAMP_ADDR = 0x3C1, 0x413

LEVER_FRESH_NS = 500_000_000    # 0x3C1 runs at 5 Hz
DRIVER_QUIET_NS = 2_000_000_000
DRIVER_EXPLAINS_NS = 5_000_000_000  # a one-touch flashes for ~4 s after its single lever frame (E0)
WANT_FRESH_NS = 300_000_000     # blinkerd publishes at 20 Hz
PANDA_FRESH_NS = 500_000_000
MIN_OFF_NS = 2_000_000_000
GIVE_UP_OFF_NS = 10_000_000_000
NO_LAMP_NS = 1_000_000_000      # E1-A: lamp on 0.13-0.18 s after the first frame
MAX_ON_NS = 30_000_000_000
TAIL_NS = 2_500_000_000         # E1-A off 0.45-0.86 s after the end, plus carstate's 0.5 s lamp hold
ONE_TOUCH_NS = 4_600_000_000    # a one-touch flashes 4.08 s after its lever frame (12-19: 6/6), plus carstate's 0.5 s hold

IDLE, ON, TAIL, LATCHED = "idle", "on", "tail", "latched"


def lever_crc(dat: bytes) -> int:
  """Carrot's B1 checksum over bytes 1-7 (poly 0x1D, xor 0x65); valid on 995/995 E0 and 24953/24953 drive frames"""
  crc = 0
  for b in dat[1:8]:
    crc ^= b
    for _ in range(8):
      crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
  return crc ^ 0x65


@dataclass(frozen=True)
class Lever:
  left: bool
  right: bool
  tap_left: bool
  tap_right: bool

  @property
  def active(self) -> bool:
    return self.left or self.right or self.tap_left or self.tap_right


def parse_lever(dat: bytes) -> Lever | None:
  """0x3C1 bus 0 (8 bytes; the 24-byte bus-1 frame with this id is another message): None when the checksum fails"""
  if len(dat) != 8 or lever_crc(dat) != dat[0]:
    return None
  return Lever(bool(dat[3] & 0x40), bool(dat[4] & 0x01), bool(dat[4] & 0x10), bool(dat[4] & 0x40))


def parse_hazard(dat: bytes) -> bool | None:
  """0x413 bus 0 byte 4 bit 2 (E0: 0x44 with the hazard switch, 0x40 without)"""
  return bool(dat[4] & 0x04) if len(dat) == 8 else None


class PandaStatus(Protocol):
  @property
  def safetyParam(self) -> int: ...

  @property
  def txBufferOverflow(self) -> int: ...


@dataclass
class Inputs:
  now: int
  lamps: tuple[bool, bool]   # raw CarState left/rightBlinker (before the mask)
  can_valid: bool
  drive: bool                # gear D
  engaged: bool
  wants: tuple[int, ...]     # sides (triggers.LEFT / RIGHT) wanted, fresh only
  panda: PandaStatus | None       # pandaStates[0], fresh only
  panda_ns: int = 0          # its logMonoTime
  lane_change_only: bool = False  # every want is the laneChange trigger's: only then may a start take over a lamp


class DriveOwner:
  def __init__(self):
    self.state = IDLE
    self.side = 0              # LEFT / RIGHT while ON or TAIL
    self.since = 0             # ON: start; TAIL: end
    self.started = 0           # the newest start (kept after ON / TAIL, for the hold below)
    self.hold = 0              # LEFT / RIGHT: that side's lamp, lit by us, still hidden after a latch or idle (_masks)
    self.lamp_seen = False
    self.seen_from = 0         # ON: the lamp counts as ours from here (a handover: after the driver's one-touch)
    self.off_until = 0
    self.lever_ns: int | None = None  # newest valid lever frame
    self.driver_ns: int | None = None  # newest lever activity or hazard
    self.driver_side = 0       # the side of the newest lever activity (0 for hazard)
    self.lever_side_ns: dict[int, int] = {}  # LEFT / RIGHT: the newest lever activity on that side
    self.latched = ""
    self.check = StopCheck("", {}, 0, 0)  # tracks each core's TX while IDLE; armed at the start, read while ON / TAIL
    self.panda_ns = 0          # the newest pandaStates sample seen
    self.masks = (False, False)
    self.refused = ""          # the last start refusal logged (logged again only when it changes)
    self.events: list[dict] = []  # for replay; card ignores it

  def can(self, now: int, frames) -> None:
    """frames: (address, dat, src) of one CAN batch"""
    for addr, dat, src in frames:
      if src != 0:
        continue
      if addr == LEVER_ADDR:
        lever = parse_lever(dat)
        if lever is None:
          continue
        self.lever_ns = now
        if lever.active:
          self.driver_ns = now
          self.driver_side = LEFT if (lever.left or lever.tap_left) else RIGHT
          for side, on in ((LEFT, lever.left or lever.tap_left), (RIGHT, lever.right or lever.tap_right)):
            if on:
              self.lever_side_ns[side] = now
      elif addr == LAMP_ADDR and parse_hazard(dat):
        self.driver_ns, self.driver_side = now, 0

  def _event(self, now: int, event: str, **kw) -> None:
    ev = {"action": event, "state": self.state, "side": {LEFT: "left", RIGHT: "right"}.get(self.side, ""), "t": now, **kw}
    self.events.append(ev)
    cloudlog.event("oniq_blinker_drive", **ev)

  def _driver_recent(self, now: int, window: int) -> bool:
    return self.driver_ns is not None and now - self.driver_ns < window

  def _leave(self) -> None:
    """leaving ON / TAIL: our side stays hidden while its lamp is on (_masks)"""
    if self.state in (ON, TAIL):
      self.hold = self.side

  def _claimed(self, side: int) -> bool:
    """the driver's lever asked for this side after our newest start: a lamp there is the driver's"""
    return self.lever_side_ns.get(side, -1) >= self.started

  def _masks(self, i: Inputs) -> tuple[bool, bool]:
    """Review D1 (2026-12-19), the invariant: a side whose lamp we lit is never unmasked while its raw lamp is on, unless
    the driver's lever asked for that side after our start. Otherwise a latch or an idle would show our own lamp as a
    fresh blinker edge, and DesireHelper (LaneChangeLeverOnly) would start a second lane change with no lever and no
    torque. The hold ends only when the driver claims the side (or our next start replaces it), not when the lamp goes
    off: a lamp that relights with no lever (the car restarting a flash sequence after a gap) is still ours (review r2;
    a timed off-window does not close a 2.5 s gap). A genuine driver lamp on Ioniq 9 always comes with a 0x3C1 lever
    frame, 0.13-0.18 s before the lamp. With the other lamp on and no lever for it (hazard, or an unexplained lamp)
    both show: two lamps never read as one side."""
    if self.state in (ON, TAIL):
      self.hold = 0
      return (self.side == LEFT, self.side == RIGHT)
    if not self.hold:
      return (False, False)
    ours = 0 if self.hold == LEFT else 1
    if self._claimed(self.hold):
      self.hold = 0
      return (False, False)
    if not i.lamps[ours]:
      return (False, False)  # the hold stays: a relit lamp with no lever is still ours (review r2)
    if i.lamps[1 - ours] and not self._claimed(RIGHT if self.hold == LEFT else LEFT):
      return (False, False)
    return (self.hold == LEFT, self.hold == RIGHT)

  def _latch(self, now: int, reason: str) -> None:
    self._event(now, "latch", reason=reason)
    self._leave()
    self.state, self.latched = LATCHED, reason

  def _end(self, now: int, why: str, off_ns: int = MIN_OFF_NS) -> None:
    self._event(now, "end", why=why)
    self.state, self.since, self.off_until = TAIL, now, now + off_ns

  def _idle(self, now: int, why: str) -> None:
    self._event(now, "idle", why=why)
    self._leave()
    self.state, self.side, self.check = IDLE, 0, StopCheck("", {}, 0, 0)

  def _panda(self, i: Inputs) -> list[str]:
    """a new pandaStates sample: tracked while IDLE, checked against the start snapshot while ON / TAIL"""
    if i.panda is None or i.panda_ns == self.panda_ns:
      return []
    self.panda_ns = i.panda_ns
    if self.state == IDLE:
      self.check.track(snapshot(i.panda), i.panda_ns)
      return []
    return self.check.panda_reasons(i.panda_ns, snapshot(i.panda), i.panda.txBufferOverflow, i.panda_ns)

  def _handover(self, i: Inputs, side: int) -> bool:
    """only the wanted side's lamp is on and the driver's last lever use was that side, within a one-touch of now (quiet
    checked by the caller): a lamp whose lever is older than that is not the driver's one-touch (review r2)"""
    ours = 0 if side == LEFT else 1
    return i.lane_change_only and i.lamps[ours] and not i.lamps[1 - ours] and self.driver_ns is not None and \
      self.driver_side == side and i.now - self.driver_ns < ONE_TOUCH_NS

  def _start_refusal(self, i: Inputs, side: int) -> str | None:
    if not (i.engaged and i.drive and i.can_valid):
      return "not engaged in D with canValid"
    if self.lever_ns is None or i.now - self.lever_ns > LEVER_FRESH_NS:
      return "no fresh lever frame"
    if self._driver_recent(i.now, DRIVER_QUIET_NS):
      return "driver lever or hazard"
    if any(i.lamps) and not self._handover(i, side):
      return "a lamp is on"
    if i.now < self.off_until:
      return "off-time"
    if i.panda is None or not i.panda.safetyParam & SPAS_PIGGYBACK:
      return "no fresh pandaStates with the piggyback"
    if any(getattr(i.panda, f"canState{b}").busOff for b in range(3)):
      return "busOff"
    return None

  def _arm(self, i: Inputs, side: int) -> None:
    self.check.side = "left" if side == LEFT else "right"
    self.check.arm(i.panda, i.panda_ns, MAX_ON_NS // 1_000_000)

  def step(self, i: Inputs) -> int:
    """BLINKER_CONTROL for this frame; also sets self.masks for the CarState about to be published"""
    if self.state == LATCHED:
      self.masks = self._masks(i)
      return 0

    want = 0
    if i.wants and all(w == i.wants[0] for w in i.wants):
      want = {WANT_LEFT: LEFT, WANT_RIGHT: RIGHT}.get(i.wants[0], 0)
    if i.wants and not want and self.state == ON:
      self._event(i.now, "conflict")

    ours = 0 if self.side == LEFT else 1
    other_lamp = i.lamps[1 - ours] if self.side else False

    reasons = self._panda(i)
    if self.state in (ON, TAIL):
      if not i.can_valid:
        reasons.append("canValid false")
      if other_lamp and not self._driver_recent(i.now, DRIVER_EXPLAINS_NS):
        reasons.append("lamp on the other side")
      if reasons:
        self._latch(i.now, "; ".join(reasons))
        self.masks = self._masks(i)
        return 0

    if self.state == ON:
      if self.driver_ns is not None and self.driver_ns >= self.since:
        self._end(i.now, "driver")  # the tail below hands a hazard or same-side lamp to the driver in this step
      elif other_lamp:
        self._end(i.now, "lamp on the other side (driver)")
      elif want != self.side:
        self._end(i.now, "want ended" if not want else "want changed side")
      elif i.now - self.since >= MAX_ON_NS:
        self._end(i.now, "max on time")
      elif i.panda is None:
        self._end(i.now, "no pandaStates")
      elif not (i.engaged and i.drive) or self.lever_ns is None or i.now - self.lever_ns > LEVER_FRESH_NS:
        self._end(i.now, "gate")
      else:
        self.lamp_seen = self.lamp_seen or (i.lamps[ours] and i.now >= self.seen_from)
        if not self.lamp_seen and i.now - max(self.since, self.seen_from) >= NO_LAMP_NS:
          self._end(i.now, "no lamp", GIVE_UP_OFF_NS)

    if self.state == TAIL:
      if self.driver_ns is not None and self.driver_ns >= self.since and self.driver_side in (0, self.side):
        self._idle(i.now, "driver owns the lamp")
      elif not i.lamps[ours]:
        self._idle(i.now, "lamp off")
      elif i.now - self.since >= TAIL_NS:
        if self._driver_recent(i.now, DRIVER_EXPLAINS_NS):
          self._idle(i.now, "driver owns the lamp")
        else:
          self._latch(i.now, "our lamp still on after the end")
          self.masks = self._masks(i)
          return 0

    if self.state == IDLE and want:
      refusal = self._start_refusal(i, want)
      if refusal is not None and refusal != self.refused:
        self._event(i.now, "refused", why=refusal)
      self.refused = refusal or ""
      if refusal is None:
        handover = any(i.lamps)
        self.side, self.since, self.started, self.lamp_seen = want, i.now, i.now, False
        self.seen_from = max(i.now, self.driver_ns + ONE_TOUCH_NS) if handover and self.driver_ns is not None else i.now
        self._arm(i, want)
        self.state = ON
        self._event(i.now, "start", handover=handover)

    self.masks = self._masks(i)
    return self.side if self.state == ON else 0
