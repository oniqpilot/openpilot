"""Read-only Ioniq 9 posted road sign from stock CAN."""
import time
from functools import cache

import capnp

from openpilot.cereal import messaging
from openpilot.common.swaglog import cloudlog

# pandad timestamps CAN with nanos_since_boot (common/timing.h).
CAN_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
MAX_AGE_NS = 1_000_000_000  # same as receiver.SIGN_TIMEOUT_NS

# At 100 Hz CAN and 20 Hz UI a draw normally sees five events. Bound both
# the serialized input and frame iteration, even for a malformed list.
MAX_EVENTS = 12
MAX_BYTES = 16_384
MAX_FRAMES = 256


@cache
def _can_socket():
  # One reader per process. msgq_close_queue does not return a reader slot. Cache
  # even failed setup, and let msgq reconnect the same socket after eviction.
  try:
    return messaging.sub_sock("can", timeout=0)
  except (messaging.IpcError, OSError):
    cloudlog.exception("Stock road sign: CAN setup failed, disabled until process restart")
    return None


@cache
def report_read_failure(service: str) -> None:
  cloudlog.exception(f"HUD: {service} read failed; keeping the existing subscriber")


class HudSign:
  """Per-activation decoded state. The underlying socket lives for the UI process."""

  def __init__(self, started_time: float = 0.0):
    self.started_time = started_time
    self.since = time.clock_gettime_ns(CAN_CLOCK)
    self.samples: dict[int, tuple[int, int]] = {}

  @staticmethod
  def connect() -> None:
    """Open the socket now rather than on the first update, for a caller whose updates must not touch files."""
    _can_socket()

  def skip(self) -> None:
    """Instead of update() while the sign is not wanted: empties the socket undecoded, so the next update() has no
    backlog and knows only signs from now on."""
    self.samples.clear()
    self.since = time.clock_gettime_ns(CAN_CLOCK)
    sock = _can_socket()
    if sock is None:
      return
    try:
      for _ in range(MAX_EVENTS):
        if sock.receive(non_blocking=True) is None:
          return
    except (messaging.IpcError, OSError):
      report_read_failure("can")

  def update(self) -> int | None:
    sock = _can_socket()
    if sock is None:
      return None
    try:
      for _ in range(MAX_EVENTS):
        raw = sock.receive(non_blocking=True)
        if raw is None:
          return self.limit(time.clock_gettime_ns(CAN_CLOCK))
        if len(raw) > MAX_BYTES:
          break
        event = messaging.log_from_bytes(raw)
        if event.which() != "can" or len(event.can) > MAX_FRAMES:
          break
        if event.logMonoTime >= self.since and 0 <= time.clock_gettime_ns(CAN_CLOCK) - event.logMonoTime <= MAX_AGE_NS:
          self.feed(event)
    except (messaging.IpcError, capnp.KjException, OSError, ValueError):
      report_read_failure("can")
    # Backlog, invalid input or receive failure. Reject queued samples from
    # before recovery, including samples still within the normal expiry time.
    self.samples.clear()
    self.since = time.clock_gettime_ns(CAN_CLOCK)
    return None

  def feed(self, event) -> None:
    if not event.valid:
      self.samples.clear()
      return
    for frame in event.can:
      address = frame.address
      # oniq_navi.dbc CLUSTER_SPEED_LIMIT and CANFD_NAVI_STATUS_380.
      # Bus 0's eight-byte 0x380 is unrelated. Never read forwarding echoes.
      if address == 0x1FA and frame.src == 0 and len(frame.dat) == 32:
        value = frame.dat[4] >> 1
      elif address == 0x380 and frame.src == 1 and len(frame.dat) == 24:
        value = frame.dat[12]
      elif address == 0x1AA and frame.src == 0 and len(frame.dat) == 16:
        # Hyundai CAN-FD CRUISE_BUTTONS_ALT.DISTANCE_UNIT, as in carstate.py.
        value = (frame.dat[3] >> 6) & 1
      else:
        continue
      if event.logMonoTime >= self.samples.get(address, (0, 0))[0]:
        if address == 0x1AA and value:
          self.samples.clear()
        self.samples[address] = event.logMonoTime, value

  def limit(self, now: int) -> int | None:
    def fresh(address: int) -> int | None:
      ts, value = self.samples.get(address, (0, 0))
      return value if ts > 0 and 0 <= now - ts <= MAX_AGE_NS else None

    if fresh(0x1AA) != 0:
      return None
    # A fresh blank cluster sign wins over an older status. Fall back only on loss.
    limit = fresh(0x1FA)
    if limit is None:
      limit = fresh(0x380)
    return limit if limit is not None and 0 < limit < 127 else None
