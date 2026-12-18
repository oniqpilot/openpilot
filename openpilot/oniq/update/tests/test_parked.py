import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import parked
from openpilot.oniq.update.parked import APPLY_KEY, SCREEN_KEY, UpdateScreenLease, accept_apply, monotonic_ms
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.staged_record import APPROVAL, MARKER, write_record
from openpilot.oniq.update.tests.fakes import FakeSM, make_repo
from openpilot.oniq.update.vehicle import panda_ignition_status


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path / "params"))


@pytest.mark.parametrize("sample, allowed", [
  ({"started": True, "ignition": True, "gear": "park"}, True),                    # parked, ignition on
  ({"started": True, "ignition": True, "gear": "drive"}, False),
  ({"started": True, "ignition": True, "gear": "park", "speed": 0.3}, False),       # rolling in P
  ({"started": True, "ignition": True, "gear": "park", "car_age_s": 1.0}, False),   # stale carState
  ({"started": True, "ignition": True, "gear": "park", "car_valid": False}, False),
  ({"started": False, "ignition": False, "car_state": False}, True),             # off; a device alone on a desk
  ({"started": False, "ignition": True, "car_state": False}, False),             # started lags the ignition
  ({"started": False, "ignition": None, "car_state": False}, False),             # no panda report
  ({"started": False, "ignition": False, "car_state": False, "panda_age_s": 5}, False),  # stale panda report
  ({"started": False, "ignition": False, "car_state": False, "panda_type": "unknown"}, False),
  ({"started": False, "ignition": False, "gear": "drive"}, False),               # off, but a fresh sample says Drive
])
def test_update_allowed(params, sample, allowed):
  assert parked.update_allowed(FakeSM(**sample), params) is allowed


def test_noboard_bench(params, monkeypatch):
  monkeypatch.setenv("NOBOARD", "1")
  assert parked.update_allowed(FakeSM(started=False, ignition=None, car_state=False), params)
  assert not parked.update_allowed(FakeSM(started=True, ignition=None, car_state=False), params)


def test_panda_ignition_status():
  assert panda_ignition_status(0, True, [], 1) is None
  assert panda_ignition_status(1, False, [object()], 1) is None


@pytest.mark.parametrize("network, metered, ok", [("wifi", False, True), ("ethernet", False, True), ("wifi", True, False),
                                                  ("cell4G", False, False), ("none", False, False)])
def test_unmetered_network(network, metered, ok):
  assert parked.unmetered_network(FakeSM(network=network, metered=metered)["deviceState"]) is ok


def test_lease(params):
  lease = UpdateScreenLease(params)
  lease.update(True, 1000)
  assert params.get(SCREEN_KEY) == 1000
  lease.update(True, 1200)  # renewed only every RENEW_MS
  assert params.get(SCREEN_KEY) == 1000
  lease.update(True, 1500)
  assert params.get(SCREEN_KEY) == 1500
  lease.update(False, 1600)
  assert params.get(SCREEN_KEY) is None


def test_screen_active_needs_a_fresh_lease_and_a_live_ui(params):
  assert not parked.update_screen_active(params, True)
  params.put(SCREEN_KEY, monotonic_ms(), block=True)
  assert parked.update_screen_active(params, True)
  params.put(SCREEN_KEY, monotonic_ms() - parked.LEASE_MS - 1, block=True)
  assert not parked.update_screen_active(params, True)  # a frozen UI's lease expires
  params.put(SCREEN_KEY, monotonic_ms(), block=True)
  assert not parked.update_screen_active(params, False)  # the UI died: cleared
  assert params.get(SCREEN_KEY) is None


def test_screen_params_path_is_patchable(tmp_path, monkeypatch):
  monkeypatch.setattr(parked, "SCREEN_PARAMS_DIR", str(tmp_path / "shm"))
  parked.screen_params().put(SCREEN_KEY, 5, block=True)
  assert Params(str(tmp_path / "shm")).get(SCREEN_KEY) == 5


def test_clear_stale_updater_state(params):
  params.put("UpdaterState", "downloading...", block=True)
  params.put_bool("OniqAutoFetch", True, block=True)
  parked.clear_stale_updater_state(params, True)
  assert params.get("UpdaterState") == "downloading..."
  parked.clear_stale_updater_state(params, False)
  assert params.get("UpdaterState") == "idle" and not params.get_bool("OniqAutoFetch")


@pytest.fixture
def staged(tmp_path):
  finalized = tmp_path / "finalized"
  head = make_repo(finalized)
  (finalized / MARKER).touch()
  write_record(str(finalized), ONIQ_CHANNEL, head, "1.0.2", [])
  return str(finalized), {"branch": ONIQ_CHANNEL, "commit": head}


def request(params, record, age_ms=0):
  params.put(APPLY_KEY, {"time": monotonic_ms() - age_ms, **record}, block=True)


def test_apply_is_approved_for_the_tapped_build(params, staged):
  finalized, record = staged
  request(params, record)
  assert accept_apply(params, lambda: True, finalized, lambda: record)
  assert params.get_bool("DoReboot") and params.get(APPLY_KEY) is None
  assert (parked.Path(finalized) / APPROVAL).exists()


@pytest.mark.parametrize("case", ["stale", "moving", "moved-after-approval", "other-build", "nothing-staged", "garbage"])
def test_apply_is_refused(params, staged, case):
  finalized, record = staged
  allowed = iter([True, True, False]) if case == "moved-after-approval" else iter([case != "moving"] * 3)
  check = (lambda: None) if case == "nothing-staged" else (lambda: record)
  if case == "garbage":
    params.put(APPLY_KEY, ["x"], block=True)
  else:
    request(params, {**record, "commit": "e" * 40} if case == "other-build" else record, age_ms=5000 if case == "stale" else 0)
  assert not accept_apply(params, lambda: next(allowed), finalized, check)
  assert not params.get_bool("DoReboot")
  assert params.get(APPLY_KEY) is None  # always consumed
  assert not (parked.Path(finalized) / APPROVAL).exists()


def test_no_request_no_reboot(params, staged):
  assert not accept_apply(params, lambda: True, staged[0], lambda: staged[1])
  assert not params.get_bool("DoReboot")


def test_update_allowed_with_a_real_submaster(params):
  """The real cereal SubMaster, as the manager and ui_state hold it: no publisher yet, then real messages."""
  import time
  from openpilot.cereal import messaging
  from openpilot.common.prefix import OpenpilotPrefix

  with OpenpilotPrefix():
    services = ["deviceState", "pandaStates", "carState"]
    pm = messaging.PubMaster(services)
    sm = messaging.SubMaster(services)
    sm.update(0)
    assert parked.update_allowed(sm, params) is False  # nothing heard: no evidence of park or ignition off

    def publish(started: bool, ignition: bool, gear: str | None):
      ds = messaging.new_message("deviceState", valid=True)
      ds.deviceState.started = started
      pm.send("deviceState", ds)
      boot_ns = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
      ps = messaging.new_message("pandaStates", 1, valid=True, logMonoTime=boot_ns)  # pandad stamps in the boot clock
      ps.pandaStates[0].pandaType = "tres"
      ps.pandaStates[0].ignitionLine = ignition
      pm.send("pandaStates", ps)
      if gear is not None:
        cs = messaging.new_message("carState", valid=True)
        cs.carState.gearShifter = gear
        cs.carState.vEgo = 0.0
        pm.send("carState", cs)

    def allowed(started, ignition, gear) -> bool:
      for _ in range(50):  # until every message sent has arrived
        publish(started, ignition, gear)
        time.sleep(0.01)
        sm.update(0)
        if all(sm.updated[s] or sm.seen[s] for s in services if gear is not None or s != "carState"):
          break
      return parked.update_allowed(sm, params)

    assert allowed(False, False, None) is True     # off: the panda reports no ignition
    assert allowed(True, True, "drive") is False   # onroad in Drive
    assert allowed(True, True, "park") is True     # onroad, parked at standstill


@pytest.fixture
def unrecognized(params):
  from opendbc.car.structs import car
  params.put("CarParams", car.CarParams.new_message(brand="mock").to_bytes(), block=True)
  return params


@pytest.mark.parametrize("sample, allowed", [
  ({"started": True, "ignition": True, "gear": "unknown", "speed": 0.0}, True),                   # fresh standstill
  ({"started": True, "ignition": True, "gear": "unknown", "speed": 3.0}, False),                  # moving
  ({"started": True, "ignition": True, "gear": "unknown", "car_age_s": 1.0}, False),              # carState stale
  ({"started": True, "ignition": True, "car_state": False}, False),                               # no carState
  ({"started": True, "ignition": True, "gear": "unknown", "car_valid": False}, False),            # invalid
  ({"started": True, "ignition": True, "gear": "drive"}, False),                                  # a reported gear
  ({"started": False, "ignition": False, "car_state": False}, True),                              # off on a desk
  ({"started": True, "ignition": False, "car_state": False}, True),                               # thermal stop, key off
])
def test_an_unrecognized_car_fails_closed_without_a_fresh_standstill(unrecognized, sample, allowed):
  assert parked.update_allowed(FakeSM(**sample), unrecognized) is allowed


def test_a_failed_reboot_request_withdraws_the_approval(params, staged):
  """The approval is written before DoReboot; if DoReboot cannot be written, the launcher must not find the approval on
  some later, unrelated boot."""
  finalized, record = staged
  request(params, record)

  class NoReboot:
    def get(self, key):
      return params.get(key)

    def remove(self, key):
      params.remove(key)

    def put_bool(self, key, value, block=False):
      raise OSError("read-only params")

  assert not accept_apply(NoReboot(), lambda: True, finalized, lambda: record)
  assert not (parked.Path(finalized) / APPROVAL).exists()
  assert params.get(APPLY_KEY) is None
