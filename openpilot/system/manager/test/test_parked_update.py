import io
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import car, log, messaging
from openpilot.common.params import Params
from openpilot.common.vehicle_parked import car_state_park_status, car_state_parked
from openpilot.selfdrive.hioniq import parked_update, staged_record
from openpilot.system.manager import manager
from openpilot.system.manager.process_config import enable_updated


def car_state(gear="park", speed=0., *, valid=True, stamp=None, started=True):
  sm = messaging.SubMaster(["carState", "deviceState", "pandaStates"])
  device = messaging.new_message("deviceState", valid=True)
  device.deviceState.started = started
  sample = messaging.new_message("carState", valid=valid)
  if stamp is not None:
    sample.logMonoTime = stamp
  sample.carState.gearShifter = gear
  sample.carState.vEgo = speed
  sm.update_msgs(time.monotonic(), [sample, device])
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


@pytest.mark.parametrize("brand", ["hyundai", "mock"])
@pytest.mark.parametrize("gear", ["park", "drive", "unknown"])
@pytest.mark.parametrize("sample,speed,valid,stamp", [
  ("stopped", 0., True, None),
  ("threshold", 0.5, True, None),
  ("moving", 0.51, True, None),
  ("invalid", 3., False, None),
  ("nonfinite", float("nan"), True, None),
  ("stale", 3., True, 1),
  ("missing", 0., False, 0),
])
def test_update_gate_vehicle_matrix(brand, gear, sample, speed, valid, stamp):
  sm = car_state(gear, speed, valid=valid, stamp=stamp)
  # A missing selection is compatible with a successfully auto-fingerprinted car.
  params = {"CarParams": car.CarParams.new_message(brand=brand).to_bytes()}
  status = parked_update.update_park_status(sm, params)
  if brand == "mock":
    # a reported gear other than Park, fresh and valid, is believed even for a mock car
    known_not_park = gear == "drive" and sample in ("stopped", "threshold", "moving", "nonfinite")
    assert status is (sample != "moving" and not known_not_park)
  elif sample in ("stale", "missing"):
    assert status is None
  else:
    assert status is (sample == "stopped" and gear == "park")


def test_missing_or_corrupt_active_fingerprint_keeps_park_requirement():
  sm = car_state("unknown")
  assert parked_update.update_park_status(sm, {"CarSelected3": "MOCK"}) is False
  assert parked_update.update_park_status(sm, {"CarParams": b"corrupt"}) is False


def test_manager_gate_and_screen_lease(tmp_path, monkeypatch):
  params = Params(str(tmp_path))
  cp = car.CarParams.new_message()
  params.put("SoftwareMenu", 1)
  screen = parked_update.UpdateScreenLease(params)
  now = 5000
  monkeypatch.setattr(parked_update, "monotonic_ms", lambda: now)
  parked = car_state()
  moving = car_state("drive", 1.)

  def may_run(sm, ui_running=True, started=True, offroad_source_ok=False):
    status = car_state_park_status(sm)
    active = parked_update.update_screen_active(params, ui_running)
    return enable_updated(started, params, cp, screen_active=active, parked_status=status, offroad_source_ok=offroad_source_ok)

  assert may_run(parked, started=False, offroad_source_ok=True)
  unsafe = car_state("drive", valid=False)
  assert not may_run(unsafe, started=False, offroad_source_ok=True)
  assert not may_run(moving, started=False, offroad_source_ok=True)
  unsafe.logMonoTime["carState"] = 1
  assert may_run(unsafe, started=False, offroad_source_ok=True)
  assert not may_run(unsafe, started=False)
  assert not may_run(unsafe)
  assert not may_run(parked)
  screen.update(True, now)
  assert may_run(parked)
  assert may_run(moving)
  assert may_run(car_state(stamp=1))
  screen.update(True, now + 499)
  assert params.get(parked_update.SCREEN_KEY) == now
  now += 500
  screen.update(True, now)
  assert params.get(parked_update.SCREEN_KEY) == now
  params.put("SoftwareMenu", 0)
  assert not may_run(parked)
  assert not may_run(parked, started=False, offroad_source_ok=True)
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


def test_parked_auto_runs_updated_with_the_ignition_on_only_in_park(tmp_path):
  """Garage download: in Park with the ignition on, on unmetered Wi-Fi in automatic mode (parked_auto). Leaving Park, a
  stale or missing Park verdict, or the stock software menu off stops it; without parked_auto nothing changes."""
  params = Params(str(tmp_path))
  cp = car.CarParams.new_message()
  params.put("SoftwareMenu", 1)

  def may_run(sm, parked_auto=True):
    return enable_updated(True, params, cp, parked_status=car_state_park_status(sm), parked_auto=parked_auto)

  assert may_run(car_state())
  assert not may_run(car_state(), parked_auto=False)
  assert not may_run(car_state("drive", 0.))
  assert not may_run(car_state("drive", 1.))
  assert not may_run(car_state("park", 1.))
  assert not may_run(car_state(valid=False))
  assert not may_run(car_state(stamp=1))
  params.put("SoftwareMenu", 0)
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
  def check():
    assert params.get(parked_update.APPLY_KEY)["commit"] == commit
    assert not params.get_bool("DoReboot")
    return staged_record.installable_record(str(finalized), branch, head=lambda: commit)

  assert parked_update.accept_apply(params, lambda: next(parked), str(finalized), check) is approved
  assert params.get(parked_update.APPLY_KEY) is None
  assert params.get_bool("DoReboot") is approved
  assert Path(finalized, staged_record.APPROVAL).exists() is approved


def test_stale_apply_is_consumed_without_reboot(tmp_path):
  params = Params(str(tmp_path))
  params.put(parked_update.APPLY_KEY, {"time": 0, "branch": "ionpilot", "commit": "a" * 40})
  assert not parked_update.accept_apply(params, lambda: pytest.fail("expired request"), str(tmp_path), lambda: None)
  assert params.get(parked_update.APPLY_KEY) is None


def device_snapshot(*, started=False, ignition_on=False, ignition_line=False, panda_stamp=None, gear="drive", speed=2.0,
                    car_valid=True, car_stamp=None, danger=False, sources=("pandaStates", "carState"), network="none",
                    metered=False):
  device = messaging.new_message("deviceState", valid=True)
  device.deviceState.started = started
  device.deviceState.networkType = network
  device.deviceState.networkMetered = metered
  if danger:
    device.deviceState.thermalStatus = "danger"

  panda = messaging.new_message("pandaStates", 1, valid=True)
  panda.pandaStates[0].pandaType = "cuatro"
  panda.pandaStates[0].ignitionLine = ignition_line
  panda.pandaStates[0].ignitionCan = ignition_on
  panda.logMonoTime = (time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
                       if panda_stamp is None else panda_stamp)

  state = messaging.new_message("carState", valid=car_valid)
  state.carState.gearShifter = gear
  state.carState.vEgo = speed
  if car_stamp is not None:
    state.logMonoTime = car_stamp
  telemetry = {"pandaStates": panda, "carState": state}
  return [device, *(telemetry[source] for source in sources)]


@pytest.fixture
def run_manager(monkeypatch, tmp_path):
  class EndSnapshots(Exception):
    pass

  sm = messaging.SubMaster(["deviceState", "pandaStates", "carState", "carParams", "selfdriveState", "modelV2"])
  process = SimpleNamespace(proc=None, get_process_state_msg=log.ManagerState.ProcessState.new_message)
  monkeypatch.setattr(manager, "managed_processes", {"ui": process})
  monkeypatch.setattr(manager.messaging, "SubMaster", lambda *args, **kwargs: sm)
  monkeypatch.setattr(manager.messaging, "PubMaster", lambda _: SimpleNamespace(send=lambda *_: None))
  monkeypatch.setattr(manager, "screen_params", lambda: Params(str(tmp_path / "shm")))
  monkeypatch.setattr(manager, "atomic_write", lambda *args, **kwargs: nullcontext(io.StringIO()))
  monkeypatch.setattr(manager, "write_onroad_params", lambda *_: None)
  monkeypatch.setattr(manager, "clear_ignition_on_params", lambda _: None)
  # The started-to-offroad transition also clears the navigation key in shared memory.
  monkeypatch.setattr(manager, "Params", lambda path=None: Params(str(tmp_path / "shm")) if path else Params())

  def run(*snapshots, ui_running=False):
    if ui_running:
      process.name = "ui"
      process.proc = SimpleNamespace(is_alive=lambda: True)
    snapshots = iter(snapshots)
    decisions = []

    def poll(timeout):
      if timeout:
        if (snapshot := next(snapshots, None)) is None:
          raise EndSnapshots
        sm.update_msgs(time.monotonic(), snapshot())

    def ensure(*args, should_run=None, **kwargs):
      if should_run is not None:
        decisions.append(should_run["updated"])

    monkeypatch.setattr(sm, "update", poll)
    monkeypatch.setattr(manager, "ensure_running", ensure)
    try:
      manager.manager_thread(SimpleNamespace(update=lambda _: False))
    except EndSnapshots:
      pass
    return decisions

  return run


@pytest.mark.parametrize("snapshot,noboard,approved", [
  pytest.param({"ignition_on": True}, False, False, id="fresh-drive-ignition-on"),
  pytest.param({"ignition_on": True, "car_stamp": 1}, False, False, id="stale-drive-can-ignition"),
  pytest.param({"ignition_line": True, "car_stamp": 1}, False, False, id="stale-drive-line-ignition"),
  pytest.param({}, False, False, id="fresh-drive-ignition-off"),
  pytest.param({"car_stamp": 1}, False, True, id="stale-drive-ignition-off"),
  pytest.param({"sources": ()}, False, False, id="missing-sources"),
  pytest.param({"sources": ()}, True, True, id="noboard-no-sources"),
  pytest.param({"ignition_line": True, "car_stamp": 1}, True, False, id="noboard-with-ignition-source"),
  pytest.param({"ignition_on": True, "sources": ("pandaStates",)}, True, False, id="noboard-only-ignition-on-panda"),
  pytest.param({"car_stamp": 1, "sources": ("carState",)}, True, False, id="noboard-only-stale-car-state"),
  pytest.param({"started": True, "sources": ()}, True, False, id="noboard-started"),
])
def test_manager_apply_with_installable_build(run_manager, monkeypatch, tmp_path, snapshot, noboard, approved):
  if noboard:
    monkeypatch.setenv("NOBOARD", "1")
  else:
    monkeypatch.delenv("NOBOARD", raising=False)
  finalized = tmp_path / "finalized"
  finalized.mkdir()
  (finalized / staged_record.MARKER).touch()
  branch, commit = "release", "a" * 40
  staged_record.write_record(str(finalized), branch, commit, "2026.12.1", [])
  monkeypatch.setattr(manager, "FINALIZED", str(finalized))
  monkeypatch.setattr(manager, "git_out", lambda *_args, **_kwargs: commit)
  monkeypatch.setattr(manager, "overlay_fresh", lambda _: True)
  params = Params()
  params.put("GitBranch", branch)
  params.put("SoftwareMenu", 1)
  params.put(parked_update.APPLY_KEY, {"time": parked_update.monotonic_ms(), "branch": branch, "commit": commit})

  assert run_manager(lambda: device_snapshot(**snapshot)) == [approved]

  assert params.get(parked_update.APPLY_KEY) is None
  assert params.get_bool("DoReboot") is approved
  assert (finalized / staged_record.APPROVAL).exists() is approved


@pytest.mark.parametrize("started,ignition_on,speed,age,panda_stamp,allowed", [
  (True, True, 0.5, None, None, True),
  (True, True, 0.51, None, None, False),
  (True, True, 3., 1, None, True),
  (False, True, 3., 1, None, False),
  (False, False, 3., 1, 1, False),
  (False, False, 3., 1, None, True),
])
def test_manager_mock_updater_and_reboot(run_manager, monkeypatch, tmp_path, started, ignition_on, speed, age, panda_stamp, allowed):
  finalized = tmp_path / "finalized"
  finalized.mkdir()
  (finalized / staged_record.MARKER).touch()
  branch, commit = "release", "a" * 40
  staged_record.write_record(str(finalized), branch, commit, "2026.12.1", [])
  monkeypatch.setattr(manager, "FINALIZED", str(finalized))
  monkeypatch.setattr(manager, "git_out", lambda *_args, **_kwargs: commit)
  monkeypatch.setattr(manager, "overlay_fresh", lambda _: True)
  params = Params()
  params.put("GitBranch", branch)
  params.put("SoftwareMenu", 1)

  def mock_snapshot():
    params.put("CarParams", car.CarParams.new_message(brand="mock").to_bytes())
    manager.screen_params().put(parked_update.SCREEN_KEY, parked_update.monotonic_ms())
    params.put(parked_update.APPLY_KEY, {"time": parked_update.monotonic_ms(), "branch": branch, "commit": commit})
    return device_snapshot(started=started, ignition_on=ignition_on, danger=not started,
                           gear="unknown", speed=speed, car_stamp=age, panda_stamp=panda_stamp)

  assert run_manager(lambda: device_snapshot(started=True, ignition_on=True), mock_snapshot, ui_running=True) == [False, True]
  assert params.get(parked_update.APPLY_KEY) is None
  assert params.get_bool("DoReboot") is allowed
  assert (finalized / staged_record.APPROVAL).exists() is allowed


def test_manager_thermal_fault_waits_for_confirmed_ignition_off(run_manager):
  Params().put("SoftwareMenu", 1)
  decisions = run_manager(
    lambda: device_snapshot(started=True, ignition_on=True),
    lambda: device_snapshot(ignition_on=True, danger=True),
    lambda: device_snapshot(ignition_on=True, car_stamp=1, danger=True),
    lambda: device_snapshot(panda_stamp=1, car_stamp=1, danger=True),
    lambda: device_snapshot(car_valid=False),
    lambda: device_snapshot(car_valid=False, car_stamp=1),
  )
  assert decisions == [False, False, False, False, False, True]


def test_os_flash_revokes_screen_permission_on_motion(tmp_path):
  params = Params(str(tmp_path))
  params.put("SoftwareMenu", 1)
  cp = car.CarParams.new_message()
  assert enable_updated(True, params, cp, screen_active=True, parked_status=False)
  params.put("Offroad_NeosUpdate", {"text": "OS update"})
  assert enable_updated(True, params, cp, screen_active=True, parked_status=True)
  assert not enable_updated(True, params, cp, screen_active=True, parked_status=False)
  assert not enable_updated(True, params, cp, screen_active=True, parked_status=None)


@pytest.mark.parametrize("network,metered,unmetered", [
  ("wifi", False, True),
  ("ethernet", False, True),
  ("wifi", True, False),    # a hotspot NetworkManager marks metered
  ("cell4G", False, False),  # cellular is never a garage download
  ("cell5G", True, False),
  ("none", False, False),
])
def test_unmetered_network(network, metered, unmetered):
  state = log.DeviceState.new_message(networkType=network, networkMetered=metered)
  assert parked_update.unmetered_network(state) is unmetered


@pytest.mark.parametrize("gear,speed,network,metered,mode,runs", [
  ("park", 0., "wifi", False, None, True),     # home Wi-Fi, in Park, ignition on: the garage download runs
  ("park", 0., "wifi", False, 0, True),
  ("park", 0., "ethernet", False, 0, True),
  ("park", 0., "wifi", True, 0, False),        # a metered hotspot
  ("park", 0., "cell4G", False, 0, False),     # cellular
  ("park", 0., "wifi", False, 1, False),       # manual mode
  ("drive", 0., "wifi", False, 0, False),      # out of Park
  ("drive", 3., "wifi", False, 0, False),      # driving
])
def test_manager_runs_updated_in_park_on_home_wifi(run_manager, gear, speed, network, metered, mode, runs):
  params = Params()
  params.put("SoftwareMenu", 1)
  if mode is None:
    params.remove("IonpilotUpdateMode")
  else:
    params.put("IonpilotUpdateMode", mode)
  def snapshot():
    return device_snapshot(started=True, ignition_on=True, gear=gear, speed=speed, network=network, metered=metered)
  assert run_manager(snapshot) == [runs]


@pytest.mark.parametrize("state,alive,after", [
  ("downloading...", False, "idle"),           # stopped mid-download: no stale 「받는 중…」
  ("finalizing update...", False, "idle"),
  ("checking...", False, "idle"),
  ("downloading...", True, "downloading..."),  # still working
  ("idle", False, "idle"),
  (None, False, None),                         # never ran this boot
])
def test_stale_updater_state_is_cleared_once_updated_stops(tmp_path, state, alive, after):
  params = Params(str(tmp_path))
  if state is not None:
    params.put("UpdaterState", state)
  parked_update.clear_stale_updater_state(params, alive)
  assert params.get("UpdaterState") == after


def test_manager_clears_a_stale_downloading_state(run_manager):
  """The run_manager harness has no updated process: as after the manager stopped it mid-download."""
  params = Params()
  params.put("SoftwareMenu", 1)
  params.put("UpdaterState", "downloading...")
  run_manager(lambda: device_snapshot(started=True, ignition_on=True, gear="drive", speed=3.))
  assert params.get("UpdaterState") == "idle"


@pytest.mark.parametrize("snapshot,runs", [
  # the device alone on a desk at home: the internal panda reports ignition off, card never runs (no gear at all)
  pytest.param({"network": "wifi"}, True, id="desk-wifi"),
  pytest.param({"network": "cell4G", "metered": True}, True, id="desk-cellular"),  # updated runs; its toggle decides the fetch
  pytest.param({"network": "wifi", "car_stamp": 1}, True, id="desk-stale-car-state"),
  # a car whose gear is known and not Park, or that moves, still blocks it
  pytest.param({"network": "wifi", "with_car": ("drive", 0.)}, False, id="ignition-off-known-drive"),
  pytest.param({"network": "wifi", "with_car": ("park", 2.)}, False, id="ignition-off-moving"),
  pytest.param({"network": "wifi", "with_car": ("park", 0.)}, True, id="ignition-off-park"),
  # ignition on with no gear: the car may be driving with card down, so only the update screen runs updated
  pytest.param({"network": "wifi", "started": True, "ignition_on": True, "no_car": True}, False, id="ignition-on-gear-unknown"),
  # no panda report at all (and no NOBOARD): the offroad source is unknown
  pytest.param({"network": "wifi", "no_panda": True}, False, id="no-panda-report"),
])
def test_manager_runs_updated_for_the_device_alone_at_home(run_manager, monkeypatch, snapshot, runs):
  monkeypatch.delenv("NOBOARD", raising=False)
  params = Params()
  params.put("SoftwareMenu", 1)
  params.put("IonpilotUpdateMode", 0)
  snapshot = dict(snapshot)
  with_car = snapshot.pop("with_car", None)
  sources = ["pandaStates", "carState"]
  if snapshot.pop("no_panda", False):
    sources.remove("pandaStates")
  if snapshot.pop("no_car", False) or (with_car is None and "car_stamp" not in snapshot):
    sources.remove("carState")
  gear, speed = with_car or ("unknown", 0.)

  def make():
    return device_snapshot(gear=gear, speed=speed, sources=tuple(sources), **snapshot)
  assert run_manager(make) == [runs]


def test_the_screen_does_not_keep_an_automatic_download_alive(tmp_path):
  """Check now in Park, then Drive with the screen still open: the automatic download stops; a tapped one goes on."""
  params = Params(str(tmp_path))
  cp = car.CarParams.new_message()
  params.put("SoftwareMenu", 1)

  def may_run(sm, auto_fetching, parked_auto=True):
    return enable_updated(True, params, cp, screen_active=True, parked_status=car_state_park_status(sm),
                          parked_auto=parked_auto, auto_fetching=auto_fetching)

  assert may_run(car_state(), auto_fetching=True)                 # still in Park on home Wi-Fi
  assert not may_run(car_state("drive", 0.), auto_fetching=True)  # left Park
  assert not may_run(car_state("drive", 3.), auto_fetching=True)
  assert not may_run(car_state(), auto_fetching=True, parked_auto=False)  # Park, but the Wi-Fi went away
  assert may_run(car_state("drive", 3.), auto_fetching=False)     # the user's tap: the screen keeps it


def test_manager_stops_an_automatic_download_when_the_car_leaves_park(run_manager):
  params = Params()
  params.put("SoftwareMenu", 1)
  params.put("IonpilotUpdateMode", 0)
  params.put_bool("IonpilotAutoFetch", True)
  def in_park():
    manager.screen_params().put(parked_update.SCREEN_KEY, parked_update.monotonic_ms())
    return device_snapshot(started=True, ignition_on=True, gear="park", speed=0., network="wifi")
  def in_drive():
    manager.screen_params().put(parked_update.SCREEN_KEY, parked_update.monotonic_ms())
    params.put_bool("IonpilotAutoFetch", True)  # updated is still downloading
    return device_snapshot(started=True, ignition_on=True, gear="drive", speed=0., network="wifi")
  assert run_manager(in_park, in_drive, ui_running=True) == [True, False]


def test_a_stopped_updater_leaves_no_automatic_download_flag(tmp_path):
  params = Params(str(tmp_path))
  params.put_bool("IonpilotAutoFetch", True)
  parked_update.clear_stale_updater_state(params, True)
  assert params.get_bool("IonpilotAutoFetch")
  parked_update.clear_stale_updater_state(params, False)
  assert not params.get_bool("IonpilotAutoFetch")
