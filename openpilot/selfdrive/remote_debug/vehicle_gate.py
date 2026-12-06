"""Vehicle-side authorization for a locally approved remote maintenance window."""
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from threading import Condition, Event, Thread
from types import TracebackType
from typing import Self

POLL_INTERVAL_S = 0.020
MAX_POLL_GAP_NS = 100_000_000
MAX_LEASE_NS = 600_000_000_000


def boot_time_ns() -> int:
  return time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


class Capability(Enum):
  ANALYSIS = "analysis"
  PARKED_MAINTENANCE = "parked_maintenance"
  FORBIDDEN = "forbidden"


@dataclass(frozen=True, slots=True)
class Signal:
  value: bool
  stamp_ns: int
  max_age_ns: int

  def current(self, now_ns: int) -> bool | None:
    if self.stamp_ns > 0 and 0 <= now_ns - self.stamp_ns < self.max_age_ns:
      return self.value
    return None


@dataclass(frozen=True, slots=True)
class VehicleEvidence:
  onroad: Signal | None = None
  ignition: Signal | None = None
  independent_park: Signal | None = None
  card_park: Signal | None = None


@dataclass(frozen=True, slots=True)
class VehicleSnapshot:
  onroad: bool | None = None
  ignition: bool | None = None
  parked: bool = False
  revision: int = 0

  def permits(self, capability: Capability) -> bool:
    """Vehicle-state policy. Session approval and command allowlists are separate checks."""
    return capability is Capability.ANALYSIS or (capability is Capability.PARKED_MAINTENANCE and self.parked)


class MaintenanceLease:
  def __init__(self, deadline_ns: int):
    self._deadline_ns = deadline_ns
    self._revoked = Event()
    self._revoked_at_ns: int | None = None

  @property
  def revoked(self) -> bool:
    return self._revoked.is_set()

  @property
  def revoked_at_ns(self) -> int | None:
    return self._revoked_at_ns

  def wait_revoked(self, timeout: float | None = None) -> bool:
    """Wait for the supervisor to cancel this lease, then stop and reap its workers."""
    return self._revoked.wait(timeout)


class VehicleGate:
  """Own a single maintenance lease and poll only while the supervisor is active.

  poll must be nonblocking and bounded. It yields a complete evidence snapshot
  for each observed transition, oldest first. A poll with no new inputs may
  yield nothing. A failed source must clear evidence or raise.
  """

  def __init__(self, poll: Callable[[], Iterable[VehicleEvidence]], *, clock: Callable[[], int] = boot_time_ns):
    self._poll = poll
    self._clock = clock
    self._changed = Condition()
    self._stop = Event()
    self._watcher = Thread(target=self._watch, name="remote-debug-vehicle-gate", daemon=True)
    self._last_poll_ns: int | None = None
    self._evidence = VehicleEvidence()
    self._snapshot = VehicleSnapshot()
    self._lease: MaintenanceLease | None = None
    self._running = False

  def __enter__(self) -> Self:
    with self._changed:
      self._watcher.start()
      self._running = True
    return self

  def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
    with self._changed:
      self._running = False
      self._set_evidence(VehicleEvidence(), self._clock())
      self._stop.set()
      self._changed.notify_all()
    self._watcher.join()

  def _revoke(self) -> None:
    if self._lease is not None:
      self._lease._revoked_at_ns = self._clock()
      self._lease._revoked.set()
      self._lease = None

  def _set_evidence(self, evidence: VehicleEvidence, now_ns: int) -> None:
    self._evidence = evidence
    onroad = evidence.onroad.current(now_ns) if evidence.onroad else None
    ignition = evidence.ignition.current(now_ns) if evidence.ignition else None
    independent = evidence.independent_park.current(now_ns) if evidence.independent_park else None
    card = evidence.card_park.current(now_ns) if evidence.card_park else None
    parked = onroad is False and ignition is False and independent is True and card is not False
    if not parked or (self._lease is not None and now_ns >= self._lease._deadline_ns):
      self._revoke()
    previous = self._snapshot
    if (onroad, ignition, parked) != (previous.onroad, previous.ignition, previous.parked):
      self._snapshot = VehicleSnapshot(onroad, ignition, parked, previous.revision + 1)
      self._changed.notify_all()

  def _expire(self, now_ns: int) -> None:
    if self._last_poll_ns is None or not 0 <= now_ns - self._last_poll_ns < MAX_POLL_GAP_NS:
      self._set_evidence(VehicleEvidence(), now_ns)
    else:
      self._set_evidence(self._evidence, now_ns)

  def _refresh(self) -> None:
    if not self._running:
      return
    now_ns = self._clock()
    # Drop leases that expired between polls, even if fresh evidence is queued.
    self._expire(now_ns)
    self._last_poll_ns = now_ns
    try:
      for evidence in self._poll():
        observed_ns = self._clock()
        self._expire(observed_ns)
        self._set_evidence(evidence, observed_ns)
    except Exception:
      self._set_evidence(VehicleEvidence(), self._clock())
    self._expire(self._clock())

  def _watch(self) -> None:
    while not self._stop.is_set():
      with self._changed:
        self._refresh()
      self._stop.wait(POLL_INTERVAL_S)

  def snapshot(self) -> VehicleSnapshot:
    with self._changed:
      self._expire(self._clock())
      return self._snapshot

  def permits_session_setup(self) -> bool:
    """Allow an owner to confirm Park for a read-only session, without granting maintenance."""
    with self._changed:
      now_ns = self._clock()
      self._expire(now_ns)
      card = self._evidence.card_park
      return (self._snapshot.onroad is False and self._snapshot.ignition is False
              and (card is None or card.current(now_ns) is not False))

  def wait_for_change(self, revision: int, timeout: float | None = None) -> VehicleSnapshot:
    """Wait for a newer snapshot or return the current one at timeout/shutdown."""
    with self._changed:
      self._changed.wait_for(lambda: not self._running or self._snapshot.revision != revision, timeout)
      self._expire(self._clock())
      return self._snapshot

  def acquire(self, approved_until_ns: int) -> MaintenanceLease | None:
    """Issue a lease after the caller verifies fresh local owner approval.

    approved_until_ns is the earlier of the approval and session deadlines,
    in the boot clock domain. One lease is active at a time.
    """
    with self._changed:
      self._refresh()
      now_ns = self._clock()
      self._expire(now_ns)
      if not self._running or not self._snapshot.parked or self._lease is not None or approved_until_ns <= now_ns:
        return None
      self._lease = MaintenanceLease(min(approved_until_ns, now_ns + MAX_LEASE_NS))
      return self._lease

  def revoke(self, lease: MaintenanceLease) -> None:
    with self._changed:
      if self._lease is lease:
        self._revoke()

  def commit(self, lease: MaintenanceLease, atomic_commit: Callable[[], None]) -> bool:
    """Recheck evidence and execute one bounded atomic commit under the gate lock.

    Stage and validate outside the lock. The callback must never wait on the
    gate, run subprocesses, or perform multi-step or blocking work.
    """
    with self._changed:
      if not self._running or self._lease is not lease:
        return False
      self._refresh()
      self._expire(self._clock())
      if self._lease is not lease:
        return False
      atomic_commit()
      return True
