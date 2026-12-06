"""Read local cereal messages without publishing or opening a CAN device."""
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from typing import Protocol

from openpilot.common.vehicle_parked import CAR_STATE_MAX_AGE_NS, parked
from openpilot.selfdrive.hioniq.ignition import PANDA_STATE_MAX_AGE_NS, PandaState, panda_ignition_status
from openpilot.selfdrive.remote_debug.park_can import ParkCanDecoder, ParkCanProfile
from openpilot.selfdrive.remote_debug.vehicle_gate import Signal, VehicleEvidence, boot_time_ns

DEVICE_STATE_MAX_AGE_NS = 1_000_000_000
MAX_EVENTS_PER_SERVICE = 16
SUSPEND_TOLERANCE_NS = 5_000_000
STATE_SERVICES = ("deviceState", "pandaStates", "carState")
MAX_AGE_NS = {
  "deviceState": DEVICE_STATE_MAX_AGE_NS,
  "pandaStates": PANDA_STATE_MAX_AGE_NS,
  "carState": CAR_STATE_MAX_AGE_NS,
  "can": CAR_STATE_MAX_AGE_NS,
}

class _DeviceState(Protocol):
  started: bool


class _CarState(Protocol):
  canValid: bool
  vEgo: float
  vEgoRaw: float
  gearShifter: object


class _CanFrame(Protocol):
  address: int
  dat: bytes
  src: int


class _EventReader(Protocol):
  logMonoTime: int
  valid: bool
  deviceState: _DeviceState
  pandaStates: Iterable[PandaState]
  carState: _CarState
  can: Iterable[_CanFrame]

  def which(self) -> str: ...


Receive = Callable[[], _EventReader | None]


class CerealVehicleSource:
  def __init__(self, receivers: dict[str, Receive], park_decoder: ParkCanDecoder | None = None,
               *, clock: Callable[[], int] = boot_time_ns, monotonic: Callable[[], int] = time.monotonic_ns):
    self._receivers = receivers
    self._park_decoder = park_decoder
    self._clock = clock
    self._monotonic = monotonic
    self._offset_ns = clock() - monotonic()
    self._resume_mono_ns = 0
    self._resume_boot_ns = 0
    self._park_after_ns = 0
    self._latest = VehicleEvidence()
    self._stamps: dict[str, int] = {}

  @classmethod
  def open_local(cls, *, qualified_park_profile: ParkCanProfile | None = None) -> "CerealVehicleSource":
    """Enable passive Park decoding only with an explicitly qualified profile."""
    from openpilot.cereal import messaging

    def receiver(service: str) -> Receive:
      sock = messaging.sub_sock(service, conflate=False)
      return lambda: messaging.recv_one_or_none(sock)

    decoder = ParkCanDecoder(qualified_park_profile) if qualified_park_profile is not None else None
    services = (*STATE_SERVICES, "can") if decoder is not None else STATE_SERVICES
    return cls({service: receiver(service) for service in services}, decoder)

  def _invalidate_park(self) -> None:
    self._latest = replace(self._latest, independent_park=None)
    if self._park_decoder is not None:
      self._park_decoder.reset()

  def _update_park_epoch(self, previous: Signal | None, unsafe: bool | None, stamp_ns: int) -> None:
    if unsafe is not False:
      self._invalidate_park()
    elif previous is None or previous.current(stamp_ns) is not False:
      # The state queues drain before CAN. Only frames after the return to
      # offroad/ignition-off can establish Park in this epoch.
      self._park_after_ns = max(self._park_after_ns, stamp_ns)
      self._invalidate_park()

  def _reset(self) -> None:
    self._invalidate_park()
    self._latest = VehicleEvidence()

  def _read(self, service: str, event: _EventReader) -> VehicleEvidence:
    now_ns = self._clock()
    stamp_ns = event.logMonoTime
    # Python publishers use CLOCK_MONOTONIC; pandad stamps with CLOCK_BOOTTIME.
    publisher_stamp = stamp_ns
    if service in ("deviceState", "carState"):
      stamp_ns += self._offset_ns
      cutoff = self._resume_mono_ns
    else:
      cutoff = self._resume_boot_ns
    ordered = publisher_stamp > max(self._stamps.get(service, 0), cutoff) and stamp_ns <= now_ns
    if ordered:
      self._stamps[service] = publisher_stamp
    max_age_ns = MAX_AGE_NS[service]
    fresh = ordered and now_ns - stamp_ns < max_age_ns
    valid = fresh and event.valid
    match service:
      case "deviceState":
        started = event.deviceState.started if valid else None
        self._update_park_epoch(self._latest.onroad, started, stamp_ns)
        return replace(self._latest, onroad=Signal(started, stamp_ns, max_age_ns) if started is not None else None)
      case "pandaStates":
        ignition = panda_ignition_status(stamp_ns, valid, event.pandaStates, now_ns)
        self._update_park_epoch(self._latest.ignition, ignition, stamp_ns)
        return replace(self._latest, ignition=Signal(ignition, stamp_ns, max_age_ns) if ignition is not None else None)
      case "carState":
        state = event.carState
        # card stops publishing offroad. Current contradictions veto the independent source.
        card_park = valid and state.canValid and parked(True, abs(state.vEgo), state.gearShifter) and state.vEgoRaw == 0
        # A future or out-of-order carState is uncertain for a full freshness window.
        return replace(self._latest, card_park=Signal(card_park, stamp_ns if ordered else now_ns, max_age_ns))
      case "can":
        if self._park_decoder is None:
          return self._latest
        onroad = self._latest.onroad
        ignition = self._latest.ignition
        if (not valid or stamp_ns <= self._park_after_ns or onroad is None or onroad.current(now_ns) is not False
            or ignition is None or ignition.current(now_ns) is not False):
          self._park_decoder.reset()
          return replace(self._latest, independent_park=None)
        evidence = self._park_decoder.decode(stamp_ns, ((frame.address, frame.dat, frame.src) for frame in event.can))
        return replace(self._latest, independent_park=evidence)
    raise ValueError("unexpected vehicle source")

  def poll(self) -> Iterator[VehicleEvidence]:
    """Drain bounded non-conflated queues and expose each observed sample in order."""
    monotonic_ns = self._monotonic()
    boot_ns = self._clock()
    offset_ns = boot_ns - monotonic_ns
    if abs(offset_ns - self._offset_ns) >= SUSPEND_TOLERANCE_NS:
      self._offset_ns = offset_ns
      self._resume_mono_ns = monotonic_ns
      # Both clock domains must provide reports after resume detection.
      self._resume_boot_ns = boot_ns
      self._reset()
      yield self._latest
    try:
      for service, receive in self._receivers.items():
        for _ in range(MAX_EVENTS_PER_SERVICE):
          event = receive()
          if event is None:
            break
          if event.which() != service:
            self._reset()
            yield self._latest
            return
          self._latest = self._read(service, event)
          yield self._latest
        else:
          # Sustained backlog can conceal a newer unsafe sample.
          self._reset()
          yield self._latest
          return
    except Exception:
      self._reset()
      raise
