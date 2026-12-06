from collections import deque
from dataclasses import replace
from subprocess import DEVNULL, PIPE, Popen
from sys import executable
from threading import Event, Thread

import pytest

from openpilot.selfdrive.remote_debug.vehicle_gate import (
  MAX_LEASE_NS, MAX_POLL_GAP_NS, Capability, Signal, VehicleEvidence, VehicleGate, boot_time_ns,
)

MS = 1_000_000
NOW = 1000 * MS


def safe(now: int, age: int = 250 * MS) -> VehicleEvidence:
  return VehicleEvidence(Signal(False, now, age), Signal(False, now, age), Signal(True, now, age))


@pytest.mark.parametrize("changes", [
  {"onroad": Signal(True, NOW, 250 * MS)},
  {"onroad": None},
  {"ignition": Signal(True, NOW, 250 * MS)},
  {"ignition": None},
  {"independent_park": Signal(False, NOW, 250 * MS)},
  {"independent_park": Signal(True, NOW + 1, 250 * MS)},
  {"independent_park": Signal(True, NOW - 250 * MS, 250 * MS)},
  {"independent_park": None, "card_park": Signal(True, NOW, 250 * MS)},
  {"card_park": Signal(False, NOW, 250 * MS)},
])
def test_missing_stale_or_conflicting_evidence_fails_closed(changes):
  with VehicleGate(lambda: [replace(safe(NOW), **changes)], clock=lambda: NOW) as gate:
    assert gate.acquire(NOW + MS) is None
    snapshot = gate.snapshot()
    assert snapshot.permits(Capability.ANALYSIS)
    assert not snapshot.permits(Capability.PARKED_MAINTENANCE)
    assert not snapshot.permits(Capability.FORBIDDEN)


def test_transition_revokes_before_queued_commit_and_fresh_park_does_not_restore_lease():
  samples = deque([safe(NOW)])

  def poll():
    while samples:
      yield samples.popleft()

  calls = []
  with VehicleGate(poll, clock=lambda: NOW) as gate:
    lease = gate.acquire(NOW + MAX_LEASE_NS)
    assert lease is not None
    parked_revision = gate.snapshot().revision
    assert gate.commit(lease, lambda: calls.append("first"))
    samples.extend([replace(safe(NOW), ignition=Signal(True, NOW, 100 * MS)), safe(NOW)])
    assert not gate.commit(lease, lambda: calls.append("queued"))
    assert lease.wait_revoked(0)
    assert gate.wait_for_change(parked_revision, 0).revision == parked_revision + 2
    assert gate.snapshot().parked
    new_lease = gate.acquire(NOW + MAX_LEASE_NS)
    assert new_lease is not None
    gate.revoke(lease)
    assert gate.commit(new_lease, lambda: calls.append("new approval"))
  assert new_lease.revoked
  assert calls == ["first", "new approval"]


def test_signal_expiry_precedes_source_recovery():
  now = NOW
  samples = deque([safe(now, 10 * MS)])

  def poll():
    while samples:
      yield samples.popleft()

  with VehicleGate(poll, clock=lambda: now) as gate:
    lease = gate.acquire(now + MAX_LEASE_NS)
    assert lease is not None
    now += 10 * MS
    samples.append(safe(now + 1))
    assert not gate.commit(lease, lambda: pytest.fail("expired lease committed"))
    assert lease.revoked


@pytest.mark.parametrize("advance", [10 * MS, MAX_POLL_GAP_NS, MAX_LEASE_NS])
def test_approval_expiry_or_supervisor_gap(advance):
  now = NOW
  with VehicleGate(lambda: [safe(now)], clock=lambda: now) as gate:
    deadline = now + (10 * MS if advance == 10 * MS else 2 * MAX_LEASE_NS)
    lease = gate.acquire(deadline)
    assert lease is not None
    assert gate.acquire(deadline) is None
    assert lease._deadline_ns == min(deadline, now + MAX_LEASE_NS)
    now += advance
    assert not gate.commit(lease, lambda: pytest.fail("expired lease committed"))
    assert lease.revoked


def test_source_exception_revokes_and_snapshot_becomes_unknown():
  broken = False

  def poll():
    if broken:
      raise OSError("simulated input failure")
    return [safe(NOW)]

  with VehicleGate(poll, clock=lambda: NOW) as gate:
    lease = gate.acquire(NOW + MS)
    assert lease is not None
    initial = gate.snapshot()
    broken = True
    snapshot = gate.wait_for_change(initial.revision, 1)
    assert lease.revoked
    assert snapshot.onroad is None and snapshot.ignition is None and not snapshot.parked


def test_stale_source_revocation_without_new_messages():
  stamp = boot_time_ns()
  samples = deque([safe(stamp, 100 * MS)])

  def poll():
    while samples:
      yield samples.popleft()

  with VehicleGate(poll) as gate:
    lease = gate.acquire(boot_time_ns() + MAX_LEASE_NS)
    assert lease is not None
    assert lease.wait_revoked(.3)
    assert not gate.snapshot().parked


def test_revocation_latency_under_load():
  stop = Event()
  transition = Event()
  contention_ready = Event()
  latencies = []

  def poll():
    now = boot_time_ns()
    return [replace(safe(now), ignition=Signal(transition.is_set(), now, 100 * MS))]

  def contend(gate):
    while not stop.is_set():
      gate.snapshot()
      contention_ready.set()
      stop.wait(.0005)

  # The analysis worker is a separate process in production.
  with Popen([executable, "-u", "-c", 'print("ready"); exec("while True: sum(range(20000))")'],
             stdin=DEVNULL, stdout=PIPE) as cpu:
    try:
      assert cpu.stdout is not None and cpu.stdout.readline() == b"ready\n"
      with VehicleGate(poll) as gate:
        worker = Thread(target=contend, args=(gate,))
        worker.start()
        try:
          assert contention_ready.wait(1)
          for _ in range(30):
            transition.clear()
            lease = gate.acquire(boot_time_ns() + MAX_LEASE_NS)
            assert lease is not None
            start_ns = boot_time_ns()
            transition.set()
            assert lease.wait_revoked(.5)
            assert lease.revoked_at_ns is not None
            latency_ms = (lease.revoked_at_ns - start_ns) / MS
            latencies.append(latency_ms)
            assert not gate.commit(lease, lambda: pytest.fail("revoked lease committed"))
        finally:
          stop.set()
          worker.join()
    finally:
      cpu.terminate()
  print(f"{len(latencies)} revocations under load, max={max(latencies):.2f} ms")
  assert max(latencies) < 150


def test_commit_holds_serialization_and_next_commit_checks_unsafe_input():
  transition = Event()
  entered = Event()
  finish = Event()
  queued = Event()
  results = {}

  def poll():
    return [replace(safe(NOW), onroad=Signal(transition.is_set(), NOW, 100 * MS))]

  def atomic_commit():
    entered.set()
    assert finish.wait(1)

  def attempt(gate, lease):
    queued.set()
    results["queued"] = gate.commit(lease, lambda: pytest.fail("queued commit crossed unsafe transition"))

  with VehicleGate(poll, clock=lambda: NOW) as gate:
    lease = gate.acquire(NOW + MS)
    assert lease is not None

    def first_commit():
      results["first"] = gate.commit(lease, atomic_commit)

    first = Thread(target=first_commit)
    second = Thread(target=attempt, args=(gate, lease))
    first.start()
    try:
      assert entered.wait(1)
      transition.set()
      second.start()
      assert queued.wait(1)
      assert not lease.revoked
    finally:
      finish.set()
      first.join()
      if second.ident is not None:
        second.join()
    assert results == {"first": True, "queued": False}
    assert lease.revoked


def test_explicit_revoke_wakes_waiter_while_vehicle_remains_parked():
  waiting = Event()
  woke = Event()
  with VehicleGate(lambda: [safe(NOW)], clock=lambda: NOW) as gate:
    lease = gate.acquire(NOW + MS)
    assert lease is not None

    def wait_for_revocation():
      waiting.set()
      if lease.wait_revoked(1):
        woke.set()

    waiter = Thread(target=wait_for_revocation)
    waiter.start()
    try:
      assert waiting.wait(1)
      assert not lease.revoked
      gate.revoke(lease)
      assert woke.wait(1)
      assert gate.snapshot().parked
      assert not gate.commit(lease, lambda: pytest.fail("explicitly revoked lease committed"))
    finally:
      waiter.join()
