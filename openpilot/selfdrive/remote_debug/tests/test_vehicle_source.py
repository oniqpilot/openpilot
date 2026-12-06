import importlib.util
import sys
from collections import deque
from types import ModuleType

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.remote_debug.park_can import ParkCanDecoder, ParkCanProfile
from openpilot.selfdrive.remote_debug.vehicle_gate import VehicleGate
from openpilot.selfdrive.remote_debug.vehicle_source import (
  DEVICE_STATE_MAX_AGE_NS, MAX_EVENTS_PER_SERVICE, STATE_SERVICES, CerealVehicleSource,
)

NOW = 5_000_000_000
MS = 1_000_000
BUS = 1


def message(service, stamp, *, valid=True, size=None):
  event = log.Event.new_message(valid=valid, logMonoTime=stamp)
  if size is None:
    event.init(service)
  else:
    event.init(service, size)
  return event


def device(stamp, *, started=False, valid=True):
  event = message("deviceState", stamp, valid=valid)
  event.deviceState.started = started
  return event


def panda(stamp, *, line=False, can=False, valid=True, kind="cuatro", size=1):
  event = message("pandaStates", stamp, size=size, valid=valid)
  for ps in event.pandaStates:
    ps.pandaType = kind
    ps.ignitionLine = line
    ps.ignitionCan = can
  return event


def card(stamp, *, gear="park", speed=0., valid=True):
  event = message("carState", stamp, valid=valid)
  event.carState.canValid = True
  event.carState.gearShifter = gear
  event.carState.vEgoRaw = speed
  return event


def can(stamp, frames, *, valid=True):
  event = message("can", stamp, size=len(frames), valid=valid)
  for entry, (address, data, bus) in zip(event.can, frames, strict=True):
    entry.address, entry.dat, entry.src = address, data, bus
  return event


class Input:
  def __init__(self, decoder=None):
    self.boot = NOW
    self.mono = NOW
    self.queues = {service: deque() for service in (*STATE_SERVICES, "can")}
    self.source = CerealVehicleSource(
      {service: self.receiver(queue) for service, queue in self.queues.items()}, decoder,
      clock=lambda: self.boot, monotonic=lambda: self.mono,
    )

  @staticmethod
  def receiver(queue):
    return lambda: queue.popleft() if queue else None

  def push(self, event):
    self.queues[event.which()].append(event.as_reader())

  def tick(self, ms):
    self.boot += ms * MS
    self.mono += ms * MS


@pytest.fixture
def packer(monkeypatch):
  if importlib.util.find_spec("openpilot.common.params_pyx") is None:
    # opendbc's Hyundai checksum module imports Params for its unrelated
    # controller paths. Transport is faked, DBC/packing/checksums are real.
    module = ModuleType("openpilot.common.params")
    module.Params = object
    monkeypatch.setitem(sys.modules, "openpilot.common.params", module)
  from opendbc.can.packer import CANPacker
  return CANPacker("hyundai_canfd_generated")


def frames(packer, counter, *, gear_message="ACCELERATOR", gear=0, speed=0., direction=0, bus=BUS):
  return [
    packer.make_can_msg(gear_message, bus, {"GEAR": gear, "COUNTER": counter}),
    packer.make_can_msg("WHEEL_SPEEDS", bus, {"WHEEL_SPEED_4": speed, "MOVING_BACKWARD": direction, "COUNTER": counter}),
  ]


def qualified_input(packer):
  i = Input(ParkCanDecoder(ParkCanProfile(BUS, "ACCELERATOR")))
  i.push(device(i.mono))
  i.push(panda(i.boot))
  for counter in (1, 2):
    i.tick(10)
    i.push(can(i.boot, frames(packer, counter)))
  return i


@pytest.mark.parametrize("bad_panda", [
  {"line": True}, {"can": True}, {"valid": False}, {"kind": "unknown"}, {"size": 0},
])
def test_panda_unsafe_or_unknown(bad_panda, packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    i.tick(1)
    i.push(panda(i.boot, **bad_panda))
    assert not gate.commit(lease, lambda: pytest.fail("unsafe ignition"))
    assert lease.revoked
    assert gate.snapshot().ignition is (True if {"line", "can"} & bad_panda.keys() else None)


def test_multiple_pandas_any_ignition_vetoes_off(packer):
  i = qualified_input(packer)
  event = panda(i.boot, size=2)
  event.pandaStates[1].ignitionCan = True
  i.push(event)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    assert gate.acquire(i.boot + MS) is None
    assert gate.snapshot().ignition is True


def test_no_profile_cannot_authorize_even_with_current_card_park(packer):
  i = Input()
  for event in (device(i.mono), panda(i.boot), card(i.mono), can(i.boot, frames(packer, 1))):
    i.push(event)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    assert gate.acquire(i.boot + MS) is None
    snap = gate.snapshot()
    assert snap.onroad is False and snap.ignition is False and not snap.parked


@pytest.mark.parametrize("gear,speed,valid", [("drive", 0., True), ("park", -0.5, True), ("park", 0., False)])
def test_card_contradiction_vetoes_independent_park(gear, speed, valid, packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    i.push(card(i.mono, gear=gear, speed=speed, valid=valid))
    assert not gate.commit(lease, lambda: pytest.fail("conflicting evidence"))
    assert lease.revoked


@pytest.mark.parametrize("gear_message", ["ACCELERATOR", "GEAR"])
def test_decoder_requires_new_gear_and_all_wheels(gear_message, packer):
  decoder = ParkCanDecoder(ParkCanProfile(BUS, gear_message))
  for counter in (1, 2):
    sample = decoder.decode(NOW + counter * MS, frames(packer, counter, gear_message=gear_message)[:1])
    assert sample is None or not sample.value
  for counter in (1, 2):
    result = decoder.decode(NOW + (10 + counter) * MS, frames(packer, counter, gear_message=gear_message)[1:])
  assert result is not None and result.value and result.stamp_ns == NOW + 2 * MS
  assert result.current(NOW + 252 * MS) is None


@pytest.mark.parametrize("fault", ["short", "crc", "counter", "moving", "direction", "neutral"])
def test_decoder_rejects_malformed_or_unsafe_can(fault, packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    i.tick(10)
    batch = frames(packer, 3 if fault != "counter" else 2, gear=6 if fault == "neutral" else 0,
                   speed=.03125 if fault == "moving" else 0, direction=1 if fault == "direction" else 0)
    address, data, bus = batch[0]
    if fault == "short":
      batch[0] = address, data[:-1], bus
    elif fault == "crc":
      batch[0] = address, bytes([data[0] ^ 1]) + data[1:], bus
    i.push(can(i.boot, batch))
    assert not gate.commit(lease, lambda: pytest.fail("unsafe CAN"))
    assert lease.revoked


def test_drive_then_park_in_same_can_batch_revokes(packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    i.tick(10)
    i.push(can(i.boot, frames(packer, 3, gear=5) + frames(packer, 4)))
    assert not gate.commit(lease, lambda: pytest.fail("missed unsafe CAN frame"))
    assert lease.revoked


def test_reverse_ignition_and_suspend_require_new_reports(packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    i.push(panda(i.boot - 21 * MS))
    assert not gate.commit(lease, lambda: pytest.fail("old Panda report"))
    assert gate.snapshot().ignition is None
    i.boot += 500 * MS
    i.push(device(i.mono))
    i.push(panda(i.boot))
    assert gate.acquire(i.boot + MS) is None
    assert gate.snapshot().onroad is None
    i.tick(5)
    i.push(device(i.mono))
    i.push(panda(i.boot))
    i.tick(5)
    i.push(can(i.boot, frames(packer, 1)))
    i.tick(10)
    i.push(can(i.boot, frames(packer, 2)))
    assert gate.acquire(i.boot + MS) is not None


def test_backlog_fails_closed(packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    for _ in range(MAX_EVENTS_PER_SERVICE + 1):
      i.tick(1)
      i.push(device(i.mono))
    assert not gate.commit(lease, lambda: pytest.fail("unknown state behind backlog"))
    assert lease.revoked


@pytest.mark.parametrize("transition", ["ignition", "onroad"])
def test_brief_onroad_or_ignition_needs_new_park_even_if_offroad_returns(transition, packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + MS)
    assert lease is not None
    i.tick(1)
    i.push(panda(i.boot, line=True) if transition == "ignition" else device(i.mono, started=True))
    i.tick(1)
    i.push(panda(i.boot) if transition == "ignition" else device(i.mono))
    assert not gate.commit(lease, lambda: pytest.fail("missed unsafe transition"))
    assert gate.acquire(i.boot + MS) is None
    assert lease.revoked and not gate.snapshot().parked


def test_wrong_bus_and_silence_cannot_extend_park(packer):
  i = qualified_input(packer)
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    lease = gate.acquire(i.boot + 500 * MS)
    assert lease is not None
    for counter in range(3, 8):
      i.tick(50)
      i.push(panda(i.boot))
      i.push(can(i.boot, frames(packer, counter, bus=0)))
      assert gate.commit(lease, lambda: None) == (counter < 7)
    assert lease.revoked


@pytest.mark.parametrize("transition", ["ignition", "onroad"])
def test_queued_park_frames_must_follow_return_to_offroad_and_ignition_off(transition, packer):
  i = Input(ParkCanDecoder(ParkCanProfile(BUS, "ACCELERATOR")))
  i.push(device(i.mono))
  i.push(panda(i.boot))
  i.tick(10)
  i.push(panda(i.boot, line=True) if transition == "ignition" else device(i.mono, started=True))
  for counter in (1, 2):
    i.tick(10)
    i.push(can(i.boot, frames(packer, counter)))
  i.tick(20)
  i.push(panda(i.boot) if transition == "ignition" else device(i.mono))
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    assert gate.acquire(i.boot + MS) is None
    for counter in (3, 4):
      i.tick(10)
      i.push(can(i.boot, frames(packer, counter)))
    assert gate.acquire(i.boot + MS) is not None


def test_queued_park_frames_must_follow_renewal_of_expired_offroad_report(packer):
  i = qualified_input(packer)
  assert list(i.source.poll())[-1].independent_park.current(i.boot) is True

  while i.boot - NOW < DEVICE_STATE_MAX_AGE_NS:
    i.tick(50)
    i.push(panda(i.boot))
    evidence = list(i.source.poll())[-1]
    assert evidence.ignition.current(i.boot) is False
  assert evidence.onroad.current(i.boot) is None

  # Queue CAN while offroad evidence is expired. The renewed offroad report
  # will be read first even though it was published after these CAN batches.
  for counter in (3, 4):
    i.tick(10)
    i.push(can(i.boot, frames(packer, counter)))
  i.tick(10)
  i.push(device(i.mono))
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    assert gate.acquire(i.boot + MS) is None
    snapshot = gate.snapshot()
    assert snapshot.onroad is False and snapshot.ignition is False

    i.tick(10)
    i.push(can(i.boot, frames(packer, 5)))
    assert gate.acquire(i.boot + MS) is None
    i.tick(10)
    i.push(can(i.boot, frames(packer, 6)))
    assert gate.acquire(i.boot + MS) is not None


def test_short_suspend_rejects_queued_pre_suspend_panda(packer):
  i = Input(ParkCanDecoder(ParkCanProfile(BUS, "ACCELERATOR")))
  i.push(panda(i.boot))
  i.boot += 20 * MS
  list(i.source.poll())
  i.tick(1)
  i.push(device(i.mono))
  for counter in (1, 2):
    i.tick(10)
    i.push(can(i.boot, frames(packer, counter)))
  with VehicleGate(i.source.poll, clock=lambda: i.boot) as gate:
    assert gate.acquire(i.boot + MS) is None
    assert gate.snapshot().ignition is None
    i.tick(1)
    i.push(panda(i.boot))
    for counter in (3, 4):
      i.tick(10)
      i.push(can(i.boot, frames(packer, counter)))
    assert gate.acquire(i.boot + MS) is not None


@pytest.mark.parametrize("qualified", [False, True])
def test_open_local_wires_non_conflated_receivers(qualified, packer, monkeypatch):
  from openpilot import cereal

  messaging = ModuleType("openpilot.cereal.messaging")
  subscriptions = []
  reads = []
  sockets = {}

  def sub_sock(service, *, conflate):
    subscriptions.append((service, conflate))
    sockets[service] = object()
    return sockets[service]

  def recv_one_or_none(sock):
    reads.append(sock)
    return None

  messaging.sub_sock = sub_sock
  messaging.recv_one_or_none = recv_one_or_none
  monkeypatch.setattr(cereal, "messaging", messaging, raising=False)
  profile = ParkCanProfile(BUS, "ACCELERATOR") if qualified else None
  source = CerealVehicleSource.open_local(qualified_park_profile=profile)
  services = ("deviceState", "pandaStates", "carState", "can") if qualified else ("deviceState", "pandaStates", "carState")
  assert subscriptions == [(service, False) for service in services]
  assert not list(source.poll())
  assert reads == [sockets[service] for service in services]
