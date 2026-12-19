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
  assert PARK_REBOOT_INTERLOCK == 2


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


@pytest.mark.parametrize("first", [None, "other"])
def test_apply_reads_one_exact_request_snapshot(tmp_path, monkeypatch, first):
  params, folder, _head = staged(tmp_path, monkeypatch)
  real_get = params.get
  calls = []
  def racing_get(key, *args, **kwargs):
    if key == APPLY_KEY:
      calls.append(key)
      if len(calls) == 1:
        return None if first is None else {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": "e" * 40}
    return real_get(key, *args, **kwargs)
  monkeypatch.setattr(params, "get", racing_get)
  g = UpdatedGate()
  assert not g.apply(ready(), params, folder)
  assert calls == [APPLY_KEY] * (1 if first is None else 2)
  assert not params.get_bool("DoReboot")
  assert not Path(folder, APPROVAL).exists()
  assert g.applied is None


def test_new_request_observed_on_readback_cannot_change_approved_identity(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  real_get = params.get
  calls = []
  def racing_get(key, *args, **kwargs):
    if key == APPLY_KEY:
      calls.append(key)
      if len(calls) > 1:
        return {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": "f" * 40}
    return real_get(key, *args, **kwargs)
  monkeypatch.setattr(params, "get", racing_get)
  g = UpdatedGate()
  assert not g.apply(ready(), params, folder)
  assert g.applied is None and not params.get_bool("DoReboot")
  assert calls == [APPLY_KEY, APPLY_KEY]
  assert not Path(folder, APPROVAL).exists()



def test_observer_start_failure_vetoes_reboot(tmp_path, monkeypatch):
  import threading
  params, folder, _ = staged(tmp_path, monkeypatch)
  g = UpdatedGate()
  assert g.apply(ready(), params, folder)
  def broken(_):
    raise RuntimeError("cannot start observer")
  monkeypatch.setattr(threading.Thread, "start", broken)
  assert g.reboot_witnesses(params) == ()
  assert g._veto.is_set()
  assert not g.confirm_reboot(params, folder)
  assert not params.get_bool("DoReboot")



def test_request_removal_failure_never_sets_reboot_or_leaves_approval(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  real_remove = params.remove
  def remove(key):
    if key == APPLY_KEY:
      raise OSError("request removal failed")
    return real_remove(key)
  monkeypatch.setattr(params, "remove", remove)
  g = UpdatedGate()
  assert not g.apply(ready(), params, folder)
  assert g.applied is None
  assert not params.get_bool("DoReboot")
  assert not Path(folder, APPROVAL).exists()


def test_manager_identity_is_set_before_reboot_flag(tmp_path, monkeypatch):
  params, folder, head = staged(tmp_path, monkeypatch)
  g = UpdatedGate()
  put = params.put_bool
  def checked(key, value, block=False):
    if key == "DoReboot" and value:
      assert g.applied == (ONIQ_CHANNEL, head) and g._sm is sm
      assert params.get(APPLY_KEY) is None
      assert g._park_apply
    return put(key, value, block=block)
  sm = ready()
  monkeypatch.setattr(params, "put_bool", checked)
  assert g.apply(sm, params, folder)


@pytest.mark.parametrize("failure", ["late_poll", "regressed_stamp", "lost_publisher"])
def test_cleanup_observer_cannot_ignore_gaps_or_regression(monkeypatch, failure):
  g, sm = UpdatedGate(), ready()
  g._sm = sm
  g._observer_started_ns = time.monotonic_ns()
  def update(_):
    if failure == "late_poll":
      time.sleep(0.21)
    elif failure == "regressed_stamp":
      sm.logMonoTime["carState"] -= 1
    else:
      sm.valid["selfdriveState"] = False
  monkeypatch.setattr(sm, "update", update)
  g._observe_park()
  assert g._veto.is_set()



def test_partial_reboot_flag_write_and_failed_removal_cannot_take_stock_path(tmp_path, monkeypatch):
  params, folder, _ = staged(tmp_path, monkeypatch)
  put, remove = params.put_bool, params.remove
  def broken_put(key, value, block=False):
    put(key, value, block=block)
    if key == "DoReboot":
      raise OSError("failed after write")
  def broken_remove(key):
    if key == "DoReboot":
      raise OSError("read-only reboot flag")
    return remove(key)
  monkeypatch.setattr(params, "put_bool", broken_put)
  monkeypatch.setattr(params, "remove", broken_remove)
  g = UpdatedGate()
  assert not g.apply(ready(), params, folder)
  assert params.get_bool("DoReboot")
  assert not g.confirm_reboot(params, folder)
  assert not Path(folder, APPROVAL).exists()


@pytest.mark.parametrize("failure", ["noop_remove", "noop_reboot", "allowed_raises", "record_raises"])
def test_persistence_readback_and_post_approval_exceptions(tmp_path, monkeypatch, failure):
  from openpilot.oniq.update import parked
  params, folder, _ = staged(tmp_path, monkeypatch)
  if failure == "noop_remove":
    monkeypatch.setattr(params, "remove", lambda _: None)
  if failure == "noop_reboot":
    monkeypatch.setattr(params, "put_bool", lambda *a, **k: None)
  if failure == "record_raises":
    monkeypatch.setattr(parked, "read_record", lambda _: (_ for _ in ()).throw(OSError("unreadable record")))
  sm, calls = ready(), []
  if failure == "allowed_raises":
    def update(_):
      calls.append(1)
      if len(calls) == 3:
        raise OSError("state read failed after approve")
    monkeypatch.setattr(sm, "update", update)
  g = UpdatedGate()
  assert not g.apply(sm, params, folder)
  assert not params.get_bool("DoReboot")
  assert not Path(folder, APPROVAL).exists()
