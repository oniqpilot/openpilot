"""Read-only Ioniq 9 HUD fallback when the optional navigation publisher is absent."""
import time

from openpilot.cereal import messaging

# pandad timestamps CAN with nanos_since_boot (common/timing.h).
CAN_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
MAX_AGE_NS = 1_000_000_000  # same as receiver.SIGN_TIMEOUT_NS


class HudSign:
  def __init__(self):
    self.sock = messaging.sub_sock("can", timeout=0)
    self.samples: dict[int, tuple[int, int]] = {}

  def update(self) -> int | None:
    # Bound work on the render thread even if the UI has fallen behind.
    for _ in range(24):
      event = messaging.recv_one_or_none(self.sock)
      if event is None:
        break
      if 0 <= time.clock_gettime_ns(CAN_CLOCK) - event.logMonoTime <= MAX_AGE_NS:
        self.feed(event)
    else:
      self.samples.clear()
      return None
    return self.limit(time.clock_gettime_ns(CAN_CLOCK))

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
