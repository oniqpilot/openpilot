"""Native approved apply must keep live Park and control witnesses through cleanup."""

import math
import time
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update.gate import PARK_REBOOT_INTERLOCK, REBOOT_WITNESSES, UpdatedGate
from openpilot.oniq.update.parked import APPLY_KEY, monotonic_ms
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.staged_record import APPROVAL, MARKER, write_record
from openpilot.oniq.update.tests.fakes import FakeSM, make_repo
from openpilot.oniq.update.vehicle import native_park_allowed


def ready():
  return FakeSM(started=True, ignition=True, gear="park")


@pytest.mark.parametrize("service", ["carState", "carParams", "carControl", "selfdriveState", "pandaStates", "deviceState"])
def test_requires_every_fresh_valid_seen_message(service):
  for failure in ("missing", "stale", "invalid", "unseen", "future"):
    sm = ready()
    assert native_park_allowed(sm)
    if failure == "missing":
      del sm.logMonoTime[service]
      with pytest.raises(KeyError):
        native_park_allowed(sm)
      continue
    if failure == "invalid":
      sm.valid[service] = False
    elif failure == "unseen":
      sm.seen[service] = False
    elif failure == "stale":
      sm.logMonoTime[service] -= 61_000_000_000
    else:
      sm.logMonoTime[service] += 5_000_000_000
    assert not native_park_allowed(sm)


@pytest.mark.parametrize(
  "field,value",
  [
    ("vEgo", -1.0),
    ("vEgo", 0.02),
    ("vEgo", math.nan),
    ("vEgoRaw", -0.02),
    ("vEgoRaw", math.inf),
    ("gearShifter", "drive"),
    ("gearShifter", "neutral"),
    ("gearShifter", "reverse"),
    ("standstill", False),
    ("canValid", False),
  ],
)
def test_physical_park_boundaries(field, value):
  sm = ready()
  setattr(sm["carState"], field, value)
  assert not native_park_allowed(sm)


@pytest.mark.parametrize(
  "service,field,value",
  [
    ("carParams", "brand", "mock"),
    ("carParams", "carFingerprint", ""),
    ("carControl", "enabled", True),
    ("carControl", "latActive", True),
    ("carControl", "longActive", True),
    ("selfdriveState", "enabled", True),
    ("selfdriveState", "active", True),
    ("selfdriveState", "state", "preEnabled"),
    ("deviceState", "started", False),
  ],
)
def test_no_drive_authority(service, field, value):
  sm = ready()
  setattr(sm[service], field, value)
  assert not native_park_allowed(sm)


@pytest.mark.parametrize(
  "field,value",
  [
    ("voltage", 5100),
    ("voltage", 12499),
    ("voltage", 14801),
    ("heartbeatLost", True),
    ("controlsAllowed", True),
    ("harnessStatus", "notConnected"),
    ("pandaType", "unknown"),
    ("faults", ["relayMalfunction"]),
  ],
)
def test_panda_health(field, value):
  sm = ready()
  setattr(sm["pandaStates"][0], field, value)
  assert not native_park_allowed(sm)


def staged(tmp_path, monkeypatch):
  from openpilot.oniq.update import parked

  folder = tmp_path / "finalized"
  head = make_repo(folder)
  (folder / MARKER).touch()
  write_record(str(folder), ONIQ_CHANNEL, head, "1.0.2", [])
  monkeypatch.setattr(parked, "overlay_fresh", lambda _: True)
  params = Params(str(tmp_path / "params"))
  params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": head}, block=True)
  return params, str(folder), head


def test_park_loss_during_cleanup_is_latched_even_if_park_returns(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  g, sm = UpdatedGate(), ready()
  assert g.apply(sm, params, folder)
  calls = []

  def update(_):
    calls.append(1)
    fresh = ready()
    fresh["carState"].gearShifter = "drive" if len(calls) == 2 else "park"
    sm.data, sm.logMonoTime, sm.valid, sm.seen = fresh.data, fresh.logMonoTime, fresh.valid, fresh.seen

  monkeypatch.setattr(sm, "update", update)
  witnesses = g.reboot_witnesses(params)
  assert set(witnesses) == set(REBOOT_WITNESSES) == {"card", "pandad", "controlsd", "selfdrived", "hardwared"}
  assert g._veto.wait(1.0)
  assert len(calls) == 2
  assert not g.confirm_reboot(params, folder)
  assert len(calls) == 2  # do not wait for the subsequent Park sample
  assert not params.get_bool("DoReboot") and not Path(folder, APPROVAL).exists()
  assert PARK_REBOOT_INTERLOCK == 1


def test_final_read_veto_does_not_wait_for_park(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  g, sm = UpdatedGate(), ready()
  assert g.apply(sm, params, folder)
  calls = []

  def update(_):
    calls.append(1)
    sm["carState"].gearShifter = "drive" if len(calls) == 1 else "park"

  monkeypatch.setattr(sm, "update", update)
  assert not g.confirm_reboot(params, folder)
  assert len(calls) == 1


def test_observer_retains_same_submaster_and_park_can_reboot(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  g, sm = UpdatedGate(), ready()
  assert g.apply(sm, params, folder)

  def refresh(_):
    fresh = ready()
    sm.data, sm.logMonoTime, sm.valid, sm.seen = fresh.data, fresh.logMonoTime, fresh.valid, fresh.seen

  monkeypatch.setattr(sm, "update", refresh)
  g.reboot_witnesses(params)
  time.sleep(0.12)
  assert g._sm is sm and not g._veto.is_set()
  assert g.confirm_reboot(params, folder)
  assert params.get_bool("DoReboot")


def test_state_loss_while_writing_approval_rejects_request(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  sm, g = ready(), UpdatedGate()
  calls = []
  def update(_):
    calls.append(1)
    if len(calls) == 3:
      sm["deviceState"].started = False
  monkeypatch.setattr(sm, "update", update)
  assert not g.apply(sm, params, folder)
  assert len(calls) == 3
  assert not params.get_bool("DoReboot")
  assert not Path(folder, APPROVAL).exists()


def test_manager_keeps_all_park_witnesses_until_reboot(tmp_path, monkeypatch):
  from openpilot.system.manager import manager
  params, folder, _ = staged(tmp_path, monkeypatch)
  g, sm, stops, rebooted = UpdatedGate(), ready(), [], []
  def refresh(_):
    fresh = ready()
    sm.data, sm.logMonoTime, sm.valid, sm.seen = fresh.data, fresh.logMonoTime, fresh.valid, fresh.seen
  monkeypatch.setattr(sm, "update", refresh)
  class Proc:
    def __init__(self, name):
      self.name = name
    def stop(self, block=True):
      stops.append(self.name)
  monkeypatch.setattr(manager, "managed_processes", {name: Proc(name) for name in (*REBOOT_WITNESSES, "modeld", "ui", "updated")})
  monkeypatch.setattr(manager, "manager_gate", g)
  monkeypatch.setattr(manager, "Params", lambda: params)
  monkeypatch.setattr(manager, "FINALIZED", folder)
  monkeypatch.setattr(manager, "manager_init", lambda: None)
  monkeypatch.setattr(manager, "manager_thread", lambda: g.apply(sm, params, folder))
  def reboot():
    assert g._observer is None
    assert not g._veto.is_set()
    assert not set(REBOOT_WITNESSES) & set(stops)
    assert set(stops) == {"modeld", "ui", "updated"}
    rebooted.append(True)
  monkeypatch.setattr(manager.HARDWARE, "reboot", reboot)
  manager.main()
  assert rebooted == [True]
  assert set(REBOOT_WITNESSES) <= set(stops)


def test_offroad_approval_cannot_change_into_park_apply(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  sm = FakeSM(started=False, ignition=False, car_state=False)
  g = UpdatedGate()
  assert g.apply(sm, params, folder)
  def after_cleanup(_):
    new = ready()
    sm.data, sm.logMonoTime, sm.valid, sm.seen = new.data, new.logMonoTime, new.valid, new.seen
  monkeypatch.setattr(sm, "update", after_cleanup)
  assert not g.confirm_reboot(params, folder)
  assert not params.get_bool("DoReboot")
