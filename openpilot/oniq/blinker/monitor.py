"""One E1-A lamp request with its stop conditions watched (lane-change report §8 E1-A, §14): run on the device over ssh,

  python -m openpilot.oniq.blinker.monitor left 1000

It refuses unless OniqBlinkerPiggyback is 1, the piggyback is active in this onroad session (the panda runs hyundaiCanfd with
CANFD_SPAS_PIGGYBACK in its safety param, and card wrote this session's CarParams with it: the param alone is read by card
only at start), the panda does not allow controls, every watched stock message is fresh and the session limits hold (30 s
since the last request, at most 3 per side; kept until reboot). Its files live in SESSION_DIR, a directory of its own
in /tmp: created 0700, and used only if it is a real directory (not a symlink) owned by this user and closed to others,
so no other user can plant a link that makes it write elsewhere; the files are opened with O_NOFOLLOW and the record is
staged with mkstemp (review r2). One monitor at a time: the lock file is held from before the session is read until the
monitor exits, so a second one refuses (review r1). The attempt is recorded before the request is written; if that
fails, nothing is written. Then it snapshots the panda CAN counters, writes OniqBlinkerTest (card gates the start: P,
standstill, not engaged, no lamp, no brake, CAN valid), and watches until 5 s after the request's end. On any stop
condition it writes "cancel" at once and exits 1; any other way out after the write (an exception, Ctrl-C) also writes
"cancel". Output after the write never blocks or raises: text that cannot go out at once is dropped (review r2, r3):
  - totalErrorCnt or totalTxLostCnt up on any bus against the snapshot, busOff on any bus, errorPassive on a bus that was
    not already passive at the snapshot;
  - a gap over 50 ms in stock 0x16A, 0xEA, 0x1A0, 0x12A or 0xCB, between the CAN batches' log times (the monitor's own
    lag does not count; E0 worst case 44 ms), recorded as each batch arrives (a frame that returns before the check does
    not hide the gap), or no CAN batch at all for 100 ms;
  - carState.canValid false;
  - a lamp on the side not asked for, or a lamp still on 1.5 s after the request ends;
  - a TX stall: pandaStates txBufferOverflow up against the snapshot, or a CAN core whose totalTxCnt rose in the 1 s
    before the request (forwarding keeps it rising) holds still for over 300 ms while its totalRxCnt rises. totalTxCnt
    counts frames written into the core's TX FIFO (fdcan.h process_can), so a stuck FIFO (TFQF after a cancel the
    silicon mishandles) stops it and moves no error counter; this is its only automatic stop. The 300 ms are measured
    between pandaStates samples' own log times, never against the monitor's clock, so a sample reused while no new one
    has arrived cannot stretch the interval; the interval runs from the last TX move seen, preflight samples included.
    The request is refused when no core's totalTxCnt rose in that second;
  - no new pandaStates for 500 ms (pandad publishes it at 10 Hz): every counter above would go blind.
Right before writing the request it asks the pandaStates checks once more (the snapshot sample's age, a stall that began
in the preflight) and refuses instead of writing and cancelling (review r8); again on the newest sample after the attempt
is recorded and stdout flushed, the last step before the write (bundle-3 review r1).
It cannot see the panda's late-frame latch (fdcan.h can_behind_late): no health or state field carries it, so a
latched panda shows only as no piggyback frame submitted on requests that pass every gate.
What it cannot see (the cluster, the lever, a person touching the car) stays a manual stop. It prints the lamp edges and
how many piggyback frames the panda handed to its CAN controller: the panda echoes a frame (src 128 + bus) when it puts it
into the controller's TX FIFO (fdcan.h process_can), not when the frame completes on the bus, and a 0x16A echoed on bus 0
can only be ours (the stock one is received on bus 0 and echoed only as forwarded to bus 2, src 130). So the count says
the frame reached the controller, not that it was transmitted: a frame that fails on the bus shows as a bus-0 error count
(a stop condition), one the panda cancels at the next stock frame (fdcan.h) shows nowhere.
"""
import fcntl
import json
import os
import stat
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from openpilot.oniq.blinker.piggyback import LEFT, MODE_TEST, PARAM_MODE, PARAM_TEST, RIGHT, SPAS_PIGGYBACK, parse_test, read_mode

WATCH_ADDRS = (0x16A, 0xEA, 0x1A0, 0x12A, 0xCB)
GAP_NS = 50_000_000
NO_CAN_NS = 100_000_000
AFTER_NS: int = 5_000_000_000  # tests shorten it
LAMP_OFF_NS = 1_500_000_000
TX_STALL_NS = 300_000_000  # pandaStates (with canState) come at 10 Hz: three updates without a TX FIFO write
NO_PANDA_NS = 500_000_000
COOLDOWN_NS = 30_000_000_000
MAX_PER_SIDE = 3
SESSION_DIR = Path("/tmp/oniq_blinker")  # tests point it elsewhere
SESSION_NAME, LOCK_NAME = "session.json", "session.lock"


def now_ns() -> int:
  """the clock of pandad's logMonoTime (CLOCK_BOOTTIME; monotonic where there is none)"""
  return time.clock_gettime_ns(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic_ns()


@dataclass(frozen=True)
class Bus:
  total_error: int
  tx_lost: int
  bus_off: bool
  error_passive: bool
  total_tx: int = 0  # frames written into the core's TX FIFO (fdcan.h process_can), not completions on the bus
  total_rx: int = 0


def snapshot(panda_state) -> dict[int, Bus]:
  out = {}
  for bus in range(3):
    s = getattr(panda_state, f"canState{bus}")
    out[bus] = Bus(s.totalErrorCnt, s.totalTxLostCnt, s.busOff, s.errorPassive, s.totalTxCnt, s.totalRxCnt)
  return out


def session_refusal(session: dict, side: str, now_ns: int) -> str | None:
  last = session.get("last_ns")
  if last is not None and now_ns - last < COOLDOWN_NS:
    return f"cooldown: {(COOLDOWN_NS - (now_ns - last)) / 1e9:.0f} s left"
  if session.get(side, 0) >= MAX_PER_SIDE:
    return f"{MAX_PER_SIDE} {side} requests already this session"
  return None


def inactive(cp_bytes: bytes | None, panda_state) -> str | None:
  """why the piggyback is not active in this onroad session (None: active). cp_bytes: Params CarParams, which card writes
  at each onroad start with the flag set or cleared (cleared at the onroad transition); panda_state: pandaStates[0]"""
  from opendbc.car.structs import car
  if not cp_bytes:
    return "no CarParams for this onroad session"
  try:
    with car.CarParams.from_bytes(cp_bytes) as cp:
      sc = cp.safetyConfigs[-1] if len(cp.safetyConfigs) else None
      cp_model, cp_param = (str(sc.safetyModel), sc.safetyParam) if sc is not None else (None, 0)
  except Exception:
    return "CarParams unreadable"
  if cp_model != "hyundaiCanfd" or not cp_param & SPAS_PIGGYBACK:
    return "card started this session without the piggyback (CarParams)"
  if str(panda_state.safetyModel) != "hyundaiCanfd" or not panda_state.safetyParam & SPAS_PIGGYBACK:
    return "the panda runs without the piggyback (pandaStates)"
  return None


def private_dir() -> Path:
  """SESSION_DIR, made 0700 if missing; OSError unless it is a real directory owned by this user and closed to others"""
  try:
    os.mkdir(SESSION_DIR, 0o700)
  except FileExistsError:
    pass
  st = os.lstat(SESSION_DIR)
  if not stat.S_ISDIR(st.st_mode):
    raise OSError(f"{SESSION_DIR} is not a directory (a symlink?)")
  if st.st_uid != os.getuid() or st.st_mode & 0o077:
    raise OSError(f"{SESSION_DIR} must be owned by uid {os.getuid()} with mode 0700, is uid {st.st_uid} mode {st.st_mode & 0o777:o}")
  return SESSION_DIR


def open_lock() -> int:
  return os.open(private_dir() / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def read_session() -> dict:
  try:
    fd = os.open(private_dir() / SESSION_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
  except FileNotFoundError:
    return {}
  with os.fdopen(fd) as f:
    return json.loads(f.read())


def record_attempt(session: dict, side: str, now: int) -> None:
  """the attempt, written before the request: staged in a fresh mkstemp file in the private directory, then renamed over
  the session file (a failed write leaves the old one; the rename replaces a link, never writes through it)"""
  d = private_dir()
  fd, tmp = tempfile.mkstemp(dir=d, prefix=".session-")
  try:
    with os.fdopen(fd, "w") as f:
      f.write(json.dumps({**session, "last_ns": now, side: session.get(side, 0) + 1}))
    os.replace(tmp, d / SESSION_NAME)
  except BaseException:
    with suppress(OSError):
      os.unlink(tmp)
    raise


def say(text: str, fd: int | None = None) -> None:
  """print that never blocks and never raises: after the request is written a full stdout pipe must not hold up the stop
  checks or a cancel, so text that does not fit is dropped. A stdout with no file descriptor (io.StringIO, unittest -b)
  cannot block on a pipe: the text goes to its write, and a failing write drops it (review r3)"""
  if fd is None:
    try:
      fd = sys.stdout.fileno()
    except (AttributeError, OSError, ValueError):  # io.UnsupportedOperation is both OSError and ValueError
      with suppress(Exception):
        sys.stdout.write(text + "\n")
      return
  data = (text + "\n").encode()
  try:
    blocking = os.get_blocking(fd)
    os.set_blocking(fd, False)
  except OSError:
    return
  try:
    os.write(fd, data)
  except OSError:
    pass
  finally:
    with suppress(OSError):
      os.set_blocking(fd, blocking)


@dataclass
class StopCheck:
  side: str              # "left" or "right"
  start: dict[int, Bus]  # counters just before the request
  start_ns: int
  end_ns: int            # the request's own end
  last_seen: dict[int, int] = field(default_factory=dict)
  can_ns: int | None = None  # log time of the newest CAN batch
  lamp_on_ns: int | None = None
  lamp_off_ns: int | None = None
  submitted: int = 0         # our piggyback frames handed to the CAN controller (src 128 echo), side asked for
  submitted_wrong: int = 0   # ... with the other side
  gaps: list[str] = field(default_factory=list)  # gaps found as batches arrived
  tx_buses: frozenset[int] = frozenset()  # cores whose TX moved before the request (track, then arm)
  tx_moved: set[int] = field(default_factory=set)  # cores whose TX moved in the preflight samples
  start_overflow: int = 0                 # pandaStates txBufferOverflow at the snapshot
  tx_last: dict[int, tuple[int, int, int]] = field(default_factory=dict)  # core -> (totalTxCnt, totalRxCnt, sample time TX last moved)

  def can(self, log_ns: int, frames) -> None:
    """frames: (address, src, data) of one CAN batch; received frames (src 0-2) for the gaps, src 128 0x16A echoes for ours"""
    blink = LEFT if self.side == "left" else RIGHT
    for addr, src, dat in frames:
      if src < 3 and addr in WATCH_ADDRS:
        seen = self.last_seen.get(addr)
        if seen is not None and log_ns - seen > GAP_NS:
          self.gaps.append(f"0x{addr:X} gap {(log_ns - seen) / 1e6:.0f} ms")
        self.last_seen[addr] = log_ns
      elif src == 128 and addr == 0x16A and len(dat) > 16 and dat[16] >> 5:
        if dat[16] >> 5 == blink:
          self.submitted += 1
        else:
          self.submitted_wrong += 1
    self.can_ns = log_ns

  def stale(self) -> list[str]:
    """watched messages missing for over GAP_NS, as of the newest CAN batch"""
    out = []
    for addr in WATCH_ADDRS:
      seen = self.last_seen.get(addr)
      if seen is None or self.can_ns is None or self.can_ns - seen > GAP_NS:
        out.append(f"0x{addr:X} gap {'never seen' if seen is None or self.can_ns is None else f'{(self.can_ns - seen) / 1e6:.0f} ms'}")
    return out

  def track(self, buses: dict[int, Bus], sample_ns: int) -> None:
    """a preflight pandaStates sample (sample_ns: its log time): when each core's TX last moved, so the stall check and
    the watched cores carry over from the second before the request"""
    for bus, b in buses.items():
      prev = self.tx_last.get(bus)
      if prev is None or b.total_tx != prev[0]:
        self.tx_last[bus] = (b.total_tx, b.total_rx, sample_ns)
        if prev is not None:
          self.tx_moved.add(bus)

  def arm(self, panda_state, now_ns: int, ms: int) -> bool:
    """take the snapshot the checks compare against, for a request of ms starting now (track has seen panda_state, so
    every watched core's stall interval runs from its last TX move in the preflight). False: no core's TX moved in the
    preflight (refuse the request)"""
    self.start = snapshot(panda_state)
    self.tx_buses = frozenset(self.tx_moved)
    self.start_overflow = panda_state.txBufferOverflow
    self.start_ns, self.end_ns = now_ns, now_ns + ms * 1_000_000
    return bool(self.tx_buses)

  def panda_reasons(self, now_ns: int, buses: dict[int, Bus], overflow: int = 0, ps_ns: int | None = None) -> list[str]:
    """the stop conditions read from pandaStates: its age, txBufferOverflow, a TX stall, the bus counters. main also asks
    them just before writing the request, against the snapshot sample itself"""
    out = []
    sample_ns = now_ns if ps_ns is None else ps_ns
    if now_ns - sample_ns > NO_PANDA_NS:
      out.append(f"no pandaStates for {(now_ns - sample_ns) / 1e6:.0f} ms")
    if overflow > self.start_overflow:
      out.append(f"txBufferOverflow {self.start_overflow} -> {overflow}")
    for bus in sorted(self.tx_buses):
      b = buses[bus]
      tx, rx, since = self.tx_last.get(bus, (self.start[bus].total_tx, self.start[bus].total_rx, self.start_ns))
      if b.total_tx != tx:
        self.tx_last[bus] = (b.total_tx, b.total_rx, sample_ns)
      elif b.total_rx != rx and sample_ns - since > TX_STALL_NS:
        out.append(f"bus {bus} TX stalled: totalTxCnt {tx} for {(sample_ns - since) / 1e6:.0f} ms while totalRxCnt rose")
    for bus, b in buses.items():
      s = self.start[bus]
      if b.total_error > s.total_error:
        out.append(f"bus {bus} totalErrorCnt {s.total_error} -> {b.total_error}")
      if b.tx_lost > s.tx_lost:
        out.append(f"bus {bus} totalTxLostCnt {s.tx_lost} -> {b.tx_lost}")
      if b.bus_off:
        out.append(f"bus {bus} busOff")
      if b.error_passive and not s.error_passive:
        out.append(f"bus {bus} errorPassive")
    return out

  def check(self, now_ns: int, buses: dict[int, Bus], can_valid: bool, left_lamp: bool, right_lamp: bool,
            overflow: int = 0, ps_ns: int | None = None) -> list[str]:
    """the stop conditions met now (empty: go on); overflow: pandaStates txBufferOverflow; ps_ns: that pandaStates
    sample's log time (None: a fresh sample taken now)"""
    out = self.panda_reasons(now_ns, buses, overflow, ps_ns)
    out += self.gaps + self.stale()
    if self.can_ns is not None and now_ns - self.can_ns > NO_CAN_NS:
      out.append(f"no CAN for {(now_ns - self.can_ns) / 1e6:.0f} ms")
    if self.submitted_wrong:
      out.append("a piggyback frame for the other side was submitted")
    if not can_valid:
      out.append("carState.canValid false")

    asked, other = (left_lamp, right_lamp) if self.side == "left" else (right_lamp, left_lamp)
    if other:
      out.append("lamp on the other side")
    if asked and self.lamp_on_ns is None and now_ns <= self.end_ns:
      self.lamp_on_ns = now_ns
    if not asked and self.lamp_on_ns is not None and self.lamp_off_ns is None and now_ns > self.end_ns:
      self.lamp_off_ns = now_ns
    if asked and now_ns > self.end_ns + LAMP_OFF_NS:
      out.append("lamp still on 1.5 s after the request")
    return out

  def done(self, now_ns: int) -> bool:
    return now_ns >= self.end_ns + AFTER_NS


def main(argv: list[str]) -> int:
  req = parse_test(" ".join(argv))
  if req is None or req[0] == "cancel":
    print("usage: monitor left|right <100-3000 ms>")
    return 2
  try:
    lock = open_lock()
  except OSError as e:
    print(f"refused: cannot open the lock in {SESSION_DIR}: {e}")
    return 2
  try:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
      print("refused: another monitor is running")
      return 2
    return run(*req)  # the lock is released when the file closes, after run returned or raised
  finally:
    os.close(lock)


def run(side: str, ms: int) -> int:
  import openpilot.cereal.messaging as messaging
  from openpilot.common.params import Params

  params = Params()
  if read_mode(params) != MODE_TEST:
    print(f"refused: {PARAM_MODE} is not 1 (test requests only); set it and restart onroad")
    return 2
  try:
    session = read_session()
  except (OSError, ValueError) as e:
    print(f"refused: session file unreadable: {e}")
    return 2
  if (why := session_refusal(session, side, now_ns())) is not None:
    print(f"refused: {why}")
    return 2

  sm = messaging.SubMaster(["pandaStates", "carState"])
  can_sock = messaging.sub_sock("can", conflate=False, timeout=100)  # no CAN must not stall the stop checks
  stops = StopCheck(side, {}, 0, 0)
  t0 = now_ns()
  while now_ns() - t0 < 1_000_000_000:  # one second of traffic before deciding
    for m in messaging.drain_sock(can_sock, wait_for_one=True):
      stops.can(m.logMonoTime, ((c.address, c.src, c.dat) for c in m.can))
    sm.update(0)
    if sm.updated["pandaStates"] and len(sm["pandaStates"]):
      stops.track(snapshot(sm["pandaStates"][0]), sm.logMonoTime["pandaStates"])
  now = now_ns()
  if not sm.seen["pandaStates"] or not len(sm["pandaStates"]) or sm["pandaStates"][0].controlsAllowed:
    print("refused: no pandaStates, or the panda allows controls")
    return 2
  if (why := inactive(params.get("CarParams"), sm["pandaStates"][0])) is not None:
    print(f"refused: piggyback not active: {why}; set {PARAM_MODE} to 1 and restart onroad")
    return 2
  if not sm.seen["carState"] or not sm["carState"].canValid:
    print("refused: no carState, or canValid false")
    return 2
  if (stale := stops.stale()) or stops.can_ns is None or now - stops.can_ns > NO_CAN_NS:
    print("refused: " + (", ".join(stale) or "no CAN"))
    return 2
  # anything the stop checks would act on that happened before the request refuses it (fail closed: nothing written, no
  # session attempt used), so the live checks start from nothing known
  if early := stops.gaps + [f"{n} piggyback frames already submitted" for n in [stops.submitted + stops.submitted_wrong] if n]:
    print("refused: before the request: " + ", ".join(early))
    return 2

  PS = sm["pandaStates"][0]
  if not stops.arm(PS, now, ms):
    print("refused: no CAN core wrote a TX frame in the 1 s before the request (forwarding should): TX already stalled?")
    return 2
  # review r8: the pandaStates checks once more right before the write, so a sample already too old (or a stall that
  # began in the preflight) refuses the request instead of cancelling it at the first live check
  if early := stops.panda_reasons(now_ns(), stops.start, PS.txBufferOverflow, sm.logMonoTime["pandaStates"]):
    print("refused: just before the request: " + ", ".join(early))
    return 2
  # review r1: the attempt is recorded before the request is written, so a failed record writes nothing
  try:
    record_attempt(session, side, now)
  except OSError as e:
    print(f"refused: cannot record the attempt in {SESSION_DIR}: {e}")
    return 2
  sys.stdout.flush()  # what is buffered goes out now, while blocking on it is still harmless
  # bundle-3 review r1 (1): the record and the flush can take long (a slow /tmp, a full pipe), so the pandaStates checks
  # run once more on the newest sample right before the write; a sample that aged out meanwhile refuses (the attempt
  # stays counted: fail closed)
  sm.update(0)
  PS = sm["pandaStates"][0] if len(sm["pandaStates"]) else None
  late = ["no pandaStates"] if PS is None else \
    stops.panda_reasons(now_ns(), snapshot(PS), PS.txBufferOverflow, sm.logMonoTime["pandaStates"])
  if late:
    print("refused: after recording the attempt: " + ", ".join(late))
    return 2
  finished = cancelled = False
  try:
    params.put(PARAM_TEST, f"{side} {ms} {now}", block=True)  # the token makes every write a change card acts on
    say(f"sent {side} {ms} ms; counters " + " ".join(f"b{b}={s.total_error}/{s.tx_lost}" for b, s in stops.start.items())
          + f"; TX watched on bus {sorted(stops.tx_buses)}, txBufferOverflow {stops.start_overflow}")

    while True:
      for m in messaging.drain_sock(can_sock, wait_for_one=True):
        stops.can(m.logMonoTime, ((c.address, c.src, c.dat) for c in m.can))
      sm.update(0)
      now = now_ns()
      CS = sm["carState"]
      PS = sm["pandaStates"][0]
      reasons = stops.check(now, snapshot(PS), CS.canValid, CS.leftBlinker, CS.rightBlinker, PS.txBufferOverflow,
                            sm.logMonoTime["pandaStates"])
      if reasons:
        params.put(PARAM_TEST, f"cancel {now_ns()}", block=True)  # review r2: the cancel first, then the message
        cancelled = True
        say(f"STOP (cancel sent; {stops.submitted} piggyback frames had been submitted to the CAN controller): " + "; ".join(reasons))
        return 1
      if stops.done(now):
        break
    finished = True
  finally:
    if not finished and not cancelled:  # an exception or Ctrl-C after the write: the request must not outlive the monitor
      params.put(PARAM_TEST, f"cancel {now_ns()}", block=True)
  on = None if stops.lamp_on_ns is None else (stops.lamp_on_ns - stops.start_ns) / 1e6
  off = None if stops.lamp_off_ns is None else (stops.lamp_off_ns - stops.end_ns) / 1e6
  print(f"done: {stops.submitted} piggyback frames submitted to the CAN controller (not proof of transmission)")
  print(f"lamp on after {on} ms, off {off} ms after the end; no stop condition")
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
