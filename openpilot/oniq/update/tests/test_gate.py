import shutil
import uuid

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import gate, parked
from openpilot.oniq.update.gate import UpdatedGate, enable_updated
from openpilot.oniq.update.parked import APPLY_KEY, SCREEN_KEY, monotonic_ms
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.staged_record import MARKER, write_record
from openpilot.oniq.update.tests.fakes import FakeSM, make_repo


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path / "params"))


@pytest.fixture
def screen(tmp_path, monkeypatch):
  monkeypatch.setattr(parked, "SCREEN_PARAMS_DIR", str(tmp_path / "shm"))
  return Params(str(tmp_path / "shm"))


@pytest.mark.parametrize("kw, run", [
  ({"started": False, "parked_status": None, "offroad_source_ok": True}, True),    # off, device alone
  ({"started": False, "parked_status": False, "offroad_source_ok": True}, False),  # off, but a fresh sample says Drive
  ({"started": False, "parked_status": None, "offroad_source_ok": False}, False),  # no ignition-off evidence
  ({"started": True, "parked_status": True}, False),                              # Park, manual, no screen
  ({"started": True, "screen_active": True}, True),                               # the update screen is open
  ({"started": True, "parked_status": True, "parked_auto": True}, True),           # garage auto download
  ({"started": True, "parked_status": False, "parked_auto": True}, False),
  ({"started": True, "screen_active": True, "auto_fetching": True}, False),        # the screen never keeps an auto fetch
])
def test_enable_updated(kw, run):
  assert enable_updated(**kw) is run


@pytest.mark.parametrize("sample, auto, lease, run", [
  ({"started": False, "ignition": False, "car_state": False}, False, False, True),
  ({"started": True, "ignition": True, "gear": "drive"}, False, False, False),
  ({"started": True, "ignition": True, "gear": "drive"}, False, True, True),
  ({"started": True, "ignition": True, "gear": "park"}, False, False, False),         # manual: no garage download
  ({"started": True, "ignition": True, "gear": "park"}, True, False, True),
  ({"started": True, "ignition": True, "gear": "park", "network": "cell4G"}, True, False, False),
])
def test_tick(params, screen, sample, auto, lease, run):
  g = UpdatedGate()
  g.init()
  params.put_bool("OniqUpdateAuto", auto, block=True)
  if lease:
    screen.put(SCREEN_KEY, monotonic_ms(), block=True)
  g.tick(FakeSM(**sample), params, ui_alive=True)
  assert g.should_run(None, None, None) is run


def test_start_drops_an_old_lease_and_waits_for_a_decision(screen):
  screen.put(SCREEN_KEY, monotonic_ms(), block=True)
  g = UpdatedGate()
  assert g.should_run(False, None, None) is False
  g.init()
  assert screen.get(SCREEN_KEY) is None


def test_a_failing_gate_does_not_run_updated(params, screen):
  g = UpdatedGate()
  g.init()
  g.tick(FakeSM(started=False, ignition=False, car_state=False), params, True)
  assert g.run_updated
  g.tick({}, params, True)  # a broken sample: logged, updated stops
  assert g.run_updated is False


def test_a_failing_apply_never_reboots(params):
  params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": "a" * 40}, block=True)
  assert UpdatedGate.apply(None, params, "/nonexistent") is False
  assert not params.get_bool("DoReboot")


@pytest.fixture
def staged(tmp_path, monkeypatch):
  finalized = tmp_path / "finalized"
  head = make_repo(finalized)
  (finalized / MARKER).touch()
  write_record(str(finalized), ONIQ_CHANNEL, head, "2026.12.18", [])
  monkeypatch.setattr(gate, "overlay_fresh", lambda basedir: True)
  return str(finalized), head


@pytest.mark.parametrize("sample, reboot", [
  ({"started": False, "ignition": False, "car_state": False}, True),
  ({"started": True, "ignition": True, "gear": "park"}, True),
  ({"started": True, "ignition": True, "gear": "drive"}, False),
  ({"started": True, "ignition": True, "gear": "park", "speed": 1.0}, False),
])
def test_apply(params, staged, sample, reboot):
  finalized, head = staged
  params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": head}, block=True)
  assert UpdatedGate.apply(FakeSM(**sample), params, finalized) is reboot
  assert params.get_bool("DoReboot") is reboot
  assert params.get(APPLY_KEY) is None


def test_apply_refuses_a_stale_overlay(params, staged, monkeypatch):
  finalized, head = staged
  monkeypatch.setattr(gate, "overlay_fresh", lambda basedir: False)  # the installed tree changed since the overlay
  params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": head}, block=True)
  assert not UpdatedGate.apply(FakeSM(started=False, ignition=False, car_state=False), params, finalized)


class LoopSM(FakeSM):
  """FakeSM for manager_thread: carParams too, and a fresh sample per update()."""

  def __init__(self, samples, **kw):
    self.samples = samples
    self.ticks = 0
    super().__init__(**samples[0])
    cp = __import__("openpilot.cereal.messaging", fromlist=["new_message"]).new_message("carParams")
    self.data["carParams"] = cp.carParams

  def update(self, timeout=0):
    if timeout:  # the loop's poll, not apply's sm.update(0)
      sample = self.samples[min(self.ticks, len(self.samples) - 1)]
      self.ticks += 1
      fresh = FakeSM(**sample)
      self.data.update({k: fresh.data[k] for k in ("deviceState", "pandaStates", "carState")})
      self.logMonoTime, self.valid, self.seen = fresh.logMonoTime, fresh.valid, fresh.seen

  def all_checks(self, *a):
    return False


def test_manager_loop_runs_updated_by_the_gate_and_reboots_only_on_an_accepted_apply(monkeypatch, tmp_path, staged):
  """The real manager_thread with the process launcher replaced: updated follows the gate tick by tick, and the user's
  apply request sets DoReboot (which ends the loop) only once the car is in Park."""
  from openpilot.system.manager import manager
  monkeypatch.setenv("OPENPILOT_PREFIX", f"oniq-gate-{uuid.uuid4().hex[:8]}")
  monkeypatch.setattr(parked, "SCREEN_PARAMS_DIR", str(tmp_path / "shm"))
  params = Params()
  finalized, head = staged
  samples = [{"started": True, "ignition": True, "gear": "drive", "speed": 10.0},
             {"started": True, "ignition": True, "gear": "drive", "speed": 10.0},
             {"started": True, "ignition": True, "gear": "park"},
             {"started": False, "ignition": False, "car_state": False},
             {"started": False, "ignition": False, "car_state": False}]
  sm = LoopSM(samples)
  runs, reboots = [], []

  def fake_ensure(procs, started, params=None, CP=None, not_run=None):
    runs.append(manager.managed_processes["updated"].should_run(started, params, CP))
    reboots.append(params.get_bool("DoReboot"))
    if len(runs) == 2:  # the user taps 재부팅해서 적용 while still driving: refused
      params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": head}, block=True)
    if len(runs) == 5:  # and again offroad: accepted
      params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": ONIQ_CHANNEL, "commit": head}, block=True)
    if len(runs) > 8:
      raise RuntimeError("no reboot")

  monkeypatch.setattr(manager.messaging, "SubMaster", lambda *a, **k: sm)
  monkeypatch.setattr(manager.messaging, "PubMaster", lambda *a, **k: type("PM", (), {"send": lambda *a: None})())
  monkeypatch.setattr(manager, "ensure_running", fake_ensure)
  monkeypatch.setattr(manager, "FINALIZED", finalized)
  monkeypatch.setattr(manager, "print", lambda *a, **k: None, raising=False)
  try:
    manager.manager_thread()
    assert params.get_bool("DoReboot")
    # before the loop (no decision yet), drive, drive (apply refused), park (manual: no updated), off (apply accepted)
    assert runs == [False, False, False, False, True]
    assert reboots == [False] * 5
  finally:
    shutil.rmtree(params.get_param_path(), ignore_errors=True)
