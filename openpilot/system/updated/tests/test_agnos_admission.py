"""AGNOS entry with real vehicle admission and independently arriving IPC services."""
import time
from types import SimpleNamespace

import pytest

from openpilot.cereal import car, messaging
from openpilot.common.params import Params
from openpilot.system.hardware.tici import agnos
from openpilot.system.updated import updated


@pytest.mark.parametrize("started,mock,speed,gear,car_status,panda_status,noboard,allowed", [
  pytest.param(True, True, 0.01, "unknown", "fresh", "on", False, False, id="device-first-moving-mock"),
  pytest.param(True, True, 1., "unknown", "fresh", "on", False, False, id="moving-mock"),
  pytest.param(True, True, 0., "unknown", "fresh", "on", False, True, id="stationary-mock"),
  pytest.param(False, False, 0., "park", "fresh", "off", False, True, id="delayed-parked-offroad"),
  pytest.param(True, False, 0., "park", "fresh", "on", False, True, id="delayed-parked-onroad"),
  pytest.param(False, False, 0., "park", "absent", "off", False, True, id="offroad-card-not-running"),
  pytest.param(False, True, 0., "unknown", "absent", "off", False, True, id="offroad-mock-ignition-off"),
  pytest.param(False, True, 0., "unknown", "absent", "stale", False, False, id="offroad-mock-stale-panda"),
  pytest.param(False, True, 0., "unknown", "absent", "on", False, False, id="offroad-mock-can-ignition"),
  pytest.param(False, True, 0., "unknown", "absent", "line", False, False, id="offroad-mock-line-ignition"),
  pytest.param(False, True, 0., "unknown", "absent", "absent", False, False, id="offroad-mock-unknown-ignition"),
  pytest.param(False, True, 1., "unknown", "fresh", "off", False, False, id="offroad-mock-observed-motion"),
  pytest.param(True, True, 0., "unknown", "absent", "on", False, False, id="onroad-missing-speed"),
  pytest.param(False, True, 0., "unknown", "invalid", "off", False, False, id="explicit-invalid-speed"),
  pytest.param(False, True, 0., "unknown", "stale", "off", False, False, id="explicit-stale-speed"),
  pytest.param(True, True, float("nan"), "unknown", "fresh", "on", False, False, id="nan-speed"),
  pytest.param(True, True, float("inf"), "unknown", "fresh", "on", False, False, id="infinite-speed"),
  pytest.param(False, False, 0., "park", "absent", "absent", False, False, id="timeout-no-panda"),
  pytest.param(False, False, 0., "park", "absent", "invalid", False, False, id="explicit-invalid-panda"),
  pytest.param(False, False, 0., "park", "absent", "absent", True, True, id="noboard-offroad"),
  pytest.param(True, True, 0., "unknown", "absent", "absent", True, False, id="noboard-onroad"),
  pytest.param(False, False, 0., "park", "absent", "invalid", True, False, id="noboard-observed-invalid-panda"),
])
def test_agnos_flash_waits_for_vehicle_evidence(monkeypatch, started, mock, speed, gear, car_status,
                                                panda_status, noboard, allowed):
  params = Params()
  if mock:
    params.put("CarParams", car.CarParams.new_message(brand="mock").to_bytes())
  if noboard:
    monkeypatch.setenv("NOBOARD", "1")
  else:
    monkeypatch.delenv("NOBOARD", raising=False)
  clock = [0.]
  monkeypatch.setattr(updated, "time", SimpleNamespace(monotonic=lambda: clock[0], monotonic_ns=time.monotonic_ns))
  monkeypatch.setattr(updated, "AGNOS_EVIDENCE_TIMEOUT", 0.025)
  monkeypatch.setattr(updated.HARDWARE, "get_os_version", lambda: "old")
  monkeypatch.setattr(updated, "run", lambda *_: "new\nagnos.json")
  monkeypatch.setattr(updated, "set_consistent_flag", lambda _: None)
  monkeypatch.setattr(agnos, "get_target_slot_number", lambda: 1)
  sm = messaging.SubMaster(["deviceState", "pandaStates", "carState"])
  device = messaging.new_message("deviceState", valid=True)
  device.deviceState.started = started
  panda = messaging.new_message("pandaStates", 1, valid=panda_status != "invalid")
  panda.logMonoTime = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
  if panda_status == "stale":
    panda.logMonoTime = 1
  panda.pandaStates[0].ignitionLine = panda_status == "line"
  panda.pandaStates[0].pandaType = "cuatro"
  panda.pandaStates[0].ignitionCan = panda_status == "on"
  state = messaging.new_message("carState", valid=car_status != "invalid")
  state.carState.vEgo, state.carState.gearShifter = speed, gear
  if car_status == "stale":
    state.logMonoTime = 1
  pending = iter([[device], *([[panda]] if panda_status != "absent" else []),
                  *([[state]] if car_status != "absent" else [])])
  polls = []
  def poll(timeout):
    polls.append(timeout)
    clock[0] += 0.005
    sm.update_msgs(time.monotonic(), next(pending, []))
  monkeypatch.setattr(sm, "update", poll)
  monkeypatch.setattr(messaging, "SubMaster", lambda _: sm)
  flashes = []
  monkeypatch.setattr(agnos, "flash_agnos_update", lambda *_: flashes.append(len(polls)))
  if allowed:
    updated.handle_agnos_update()
    assert len(flashes) == 1
    if car_status == "absent":
      assert clock[0] >= updated.AGNOS_EVIDENCE_TIMEOUT
    else:
      assert flashes[0] >= 3
  else:
    with pytest.raises(RuntimeError, match="주차해야 합니다"):
      updated.handle_agnos_update()
    assert flashes == []
  assert len(polls) <= 5
  assert params.get("Offroad_NeosUpdate") is None
