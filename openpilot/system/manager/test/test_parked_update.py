import time
from pathlib import Path

import pytest

from openpilot.cereal import car, messaging
from openpilot.common.params import Params
from openpilot.common.vehicle_parked import car_state_park_status, car_state_parked
from openpilot.selfdrive.ionview import parked_update, staged_record
from openpilot.system.manager.process_config import enable_updated


def car_state(gear="park", speed=0., *, valid=True, stamp=None):
  sm = messaging.SubMaster(["carState"])
  sample = messaging.new_message("carState", valid=valid)
  if stamp is not None:
    sample.logMonoTime = stamp
  sample.carState.gearShifter = gear
  sample.carState.vEgo = speed
  sm.update_msgs(time.monotonic(), [sample])
  return sm


@pytest.mark.parametrize("gear,speed,valid,allowed", [
  ("park", 0., True, True),
  ("park", 0.01, True, False),
  ("park", float("nan"), True, False),
  ("park", 0., False, False),
  ("drive", 0., True, False),
  ("neutral", 0., True, False),
  ("reverse", 0., True, False),
  ("unknown", 0., True, False),
])
def test_car_state_gate(gear, speed, valid, allowed):
  assert car_state_parked(car_state(gear, speed, valid=valid)) is allowed


def test_gate_rejects_absent_stale_and_future_data():
  assert not car_state_parked(messaging.SubMaster(["carState"]))
  now = time.monotonic_ns()
  assert not car_state_parked(car_state(stamp=now - 1_000_000_000))
  assert not car_state_parked(car_state(stamp=now + 1_000_000_000))


def test_manager_gate_and_screen_lease(tmp_path, monkeypatch):
  params = Params(str(tmp_path))
  cp = car.CarParams.new_message()
  params.put("SoftwareMenu", 1)
  screen = parked_update.UpdateScreenLease(params)
  now = 5000
  monkeypatch.setattr(parked_update, "monotonic_ms", lambda: now)
  parked = car_state()
  moving = car_state("drive", 1.)

  def may_run(sm, ui_running=True, started=True):
    status = car_state_park_status(sm)
    active = parked_update.parked_screen_active(params, ui_running, status is True)
    return enable_updated(started, params, cp, parked_session=active, parked_status=status)

  assert may_run(parked, started=False)
  unsafe = car_state("drive", valid=False)
  assert not may_run(unsafe, started=False)
  assert not may_run(moving, started=False)
  unsafe.logMonoTime["carState"] = 1
  assert may_run(unsafe, started=False)
  assert not may_run(unsafe)
  assert not may_run(parked)
  screen.update(True, now)
  assert may_run(parked)
  assert not may_run(moving)
  assert not may_run(car_state(stamp=1))
  screen.update(True, now + 499)
  assert params.get(parked_update.SCREEN_KEY) == now
  now += 500
  screen.update(True, now)
  assert params.get(parked_update.SCREEN_KEY) == now
  params.put("SoftwareMenu", 0)
  assert not may_run(parked)
  assert not may_run(parked, started=False)
  params.put("SoftwareMenu", 1)
  screen.update(False, now)
  assert params.get(parked_update.SCREEN_KEY) is None
  screen.update(True, now)
  assert not may_run(parked, ui_running=False)
  assert params.get(parked_update.SCREEN_KEY) is None
  now += 500
  screen.update(True, now)
  now += parked_update.LEASE_MS
  assert not may_run(car_state())


@pytest.mark.parametrize("samples,approved", [
  ((False,), False),
  ((True, False), False),
  ((True, True, False), False),
  ((True, True, True), True),
])
def test_manager_rechecks_before_reboot(tmp_path, samples, approved):
  params = Params(str(tmp_path / "params"))
  finalized = tmp_path / "finalized"
  finalized.mkdir()
  (finalized / staged_record.MARKER).touch()
  branch, commit = "ionpilot", "a" * 40
  staged_record.write_record(str(finalized), branch, commit, "2026.12.1", [])
  params.put(parked_update.APPLY_KEY, {"time": parked_update.monotonic_ms(), "branch": branch, "commit": commit})
  parked = iter(samples)
  assert parked_update.accept_apply(params, lambda: next(parked), str(finalized),
                                    lambda: staged_record.installable_record(str(finalized), branch, head=lambda: commit)) is approved
  assert params.get(parked_update.APPLY_KEY) is None
  assert params.get_bool("DoReboot") is approved
  assert Path(finalized, staged_record.APPROVAL).exists() is approved


def test_stale_apply_is_consumed_without_reboot(tmp_path):
  params = Params(str(tmp_path))
  params.put(parked_update.APPLY_KEY, {"time": 0, "branch": "ionpilot", "commit": "a" * 40})
  assert not parked_update.accept_apply(params, lambda: pytest.fail("expired request"), str(tmp_path), lambda: None)
  assert params.get(parked_update.APPLY_KEY) is None
