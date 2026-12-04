import select
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ionview_setup.intro import IntroRecord
from openpilot.selfdrive.ionview_setup import setupd
from openpilot.selfdrive.ionview_setup.setupd import bridge_state_lock, may_run, set_bridge_without_setup
from openpilot.selfdrive.ui.ionpilot_firstrun import PhoneSetup, is_unconfigured


class CountingParams:
  def __init__(self):
    self.params = Params()
    self.window_writes = 0
    self.ignore_window = False
    self.ignored_bridge_values: set[bool] = set()

  def __getattr__(self, key):
    return getattr(self.params, key)

  def put_bool(self, key, value):
    if key == "IonviewSetupOpen":
      self.window_writes += 1
      if self.ignore_window:
        return
    if key == "IonviewBridgeEnabled" and value in self.ignored_bridge_values:
      return
    self.params.put_bool(key, value)


def test_only_consent_opens_the_setup_window_and_qr_reuses_the_pairing_token(tmp_path):
  params = CountingParams()
  record = IntroRecord(str(tmp_path / "intro.json"))
  addresses = ["192.168.1.7"]
  setup = PhoneSetup(params, lambda: True, record.done, lookup=lambda _: addresses[0])
  assert setup.eligible() and not setup.active()
  assert params.window_writes == 0 and not params.get_bool("IonviewBridgeEnabled")
  assert setup.open() and setup.active()
  token = params.get("IonviewBridgeToken")
  assert token and params.get_bool("IonviewBridgeEnabled")
  for _ in range(100):
    payload = urlsplit(setup.qr())
    assert (payload.scheme, payload.netloc) == ("ionview", "connect")
    assert parse_qs(payload.query) == {"u": ["ws://192.168.1.7:8765/"], "t": [token]}
  assert params.window_writes == 1
  addresses[0] = None
  assert setup.qr() is None


@pytest.mark.parametrize(("ui_offroad", "manager_onroad"), [(False, False), (True, True)])
def test_phone_setup_refuses_onroad_from_either_signal(ui_offroad, manager_onroad):
  params = CountingParams()
  params.put_bool("IsOnroad", manager_onroad)
  setup = PhoneSetup(params, lambda: ui_offroad, lambda: False)
  assert not setup.open()
  assert params.window_writes == 0 and not params.get_bool("IonviewBridgeEnabled")
  assert not params.get("IonviewBridgeToken")


def test_completed_setup_is_hidden_and_a_wipe_makes_it_available_again(tmp_path):
  params = CountingParams()
  record = IntroRecord(str(tmp_path / "intro.json"))
  setup = PhoneSetup(params, lambda: True, record.done)
  record.mark()
  assert not setup.eligible() and not setup.open()
  assert params.window_writes == 0
  Path(record.path).unlink()
  assert setup.eligible() and setup.open()
  assert params.window_writes == 1


@pytest.mark.parametrize("bridge_was_enabled", [False, True])
def test_unpersisted_window_never_enables_the_bridge(bridge_was_enabled):
  params = CountingParams()
  params.put_bool("IonviewBridgeEnabled", bridge_was_enabled)
  params.ignore_window = True
  params.ignored_bridge_values.add(False)
  setup = PhoneSetup(params, lambda: True, lambda: False)
  assert not setup.open() and not setup.active()
  assert params.window_writes == 1
  assert params.get_bool("IonviewBridgeEnabled") is bridge_was_enabled


def test_unpersisted_bridge_enable_closes_the_verified_window():
  params = CountingParams()
  params.ignored_bridge_values.add(True)
  setup = PhoneSetup(params, lambda: True, lambda: False)
  assert not setup.open() and not setup.active()
  assert params.window_writes == 2
  assert not params.get_bool("IonviewSetupOpen")


def test_onroad_transition_during_bridge_enable_rolls_back_setup():
  class OnroadDuringEnable(CountingParams):
    def put_bool(self, key, value):
      super().put_bool(key, value)
      if key == "IonviewBridgeEnabled" and value:
        self.params.put_bool("IsOnroad", True)
        self.params.put_bool("IonviewSetupOpen", False)

  params = OnroadDuringEnable()
  setup = PhoneSetup(params, lambda: True, lambda: False)
  assert not setup.open() and not setup.active()
  assert params.get_bool("IsOnroad")
  assert not params.get_bool("IonviewSetupOpen")
  assert not params.get_bool("IonviewBridgeEnabled")


@pytest.mark.parametrize(("pause_before_write", "operation"), [
  (True, "web"),
  (False, "web"),
  (True, "failed-web"),
  (False, "failed-restore"),
])
def test_bridge_operations_wait_for_setup_rollback(monkeypatch, pause_before_write, operation):
  from openpilot.selfdrive.carrot.server.services import params as web_params

  paused = Event()
  resume = Event()
  operation_started = Event()
  operation_finished = Event()

  def pause():
    paused.set()
    assert resume.wait(10)

  class PausedTap(CountingParams):
    def put_bool(self, key, value):
      bridge_enable = key == "IonviewBridgeEnabled" and value
      if bridge_enable and pause_before_write:
        pause()
      super().put_bool(key, value)
      if bridge_enable and not pause_before_write:
        pause()

  params = PausedTap()
  other_params = CountingParams()
  if operation != "web":
    other_params.ignored_bridge_values.add(True)
  monkeypatch.setattr(web_params, "Params", lambda: other_params)
  setup = PhoneSetup(params, lambda: True, lambda: False)

  def change_bridge():
    operation_started.set()
    try:
      if operation == "failed-restore":
        result = web_params.restore_param_values_from_backup({"IonviewBridgeEnabled": True})
        return result["fail_cnt"] == 0
      return set_bridge_without_setup(other_params, True)
    finally:
      operation_finished.set()

  with ThreadPoolExecutor(max_workers=2) as executor:
    tap = executor.submit(setup.open)
    try:
      assert paused.wait(10)
      other = executor.submit(change_bridge)
      assert operation_started.wait(10)
      assert not operation_finished.wait(0.1), "another writer entered the setup transaction"
      params.params.put_bool("IsOnroad", True)
      params.params.put_bool("IonviewSetupOpen", False)
    finally:
      resume.set()
    assert tap.result(timeout=10) is False
    assert other.result(timeout=10) is (operation == "web")

  assert params.get_bool("IonviewBridgeEnabled") is (operation == "web")
  assert not params.get_bool("IonviewSetupOpen") and not may_run(params, running=False)


@pytest.mark.skipif(setupd.fcntl is None, reason="requires POSIX flock")
def test_bridge_state_lock_serializes_independent_processes():
  params = Params()
  command = """
from openpilot.common.params import Params
from openpilot.selfdrive.ionview_setup.setupd import bridge_state_lock
params = Params()
print("waiting", flush=True)
with bridge_state_lock(params):
  print("entered", flush=True)
"""
  process = None
  try:
    with bridge_state_lock(params), bridge_state_lock(Params()):
      process = subprocess.Popen([sys.executable, "-c", command], text=True, stdout=subprocess.PIPE)
      assert process.stdout is not None
      assert select.select([process.stdout], [], [], 10)[0]
      assert process.stdout.readline().strip() == "waiting"
      assert not select.select([process.stdout], [], [], 0.1)[0]
    stdout, _ = process.communicate(timeout=10)
    assert process.returncode == 0 and stdout.strip() == "entered"
  finally:
    if process is not None and process.poll() is None:
      process.kill()
      process.communicate()


def test_settings_preserves_a_live_window_when_bridge_is_already_enabled():
  params = CountingParams()
  params.put_bool("IonviewBridgeEnabled", True)
  params.put_bool("IonviewSetupOpen", True)
  assert set_bridge_without_setup(params, True)
  assert params.window_writes == 1 and params.get_bool("IonviewSetupOpen")


def test_dropped_explicit_enable_does_not_claim_an_existing_bridge_revision():
  params = CountingParams()
  params.put_bool("IonviewBridgeEnabled", True)
  params.put_bool("IonviewSetupOpen", True)
  params.ignored_bridge_values.add(True)
  assert not set_bridge_without_setup(params, True)
  assert params.window_writes == 1 and params.get_bool("IonviewSetupOpen")


def test_settings_does_not_enable_bridge_if_stale_window_cannot_be_cleared():
  params = CountingParams()
  params.put_bool("IonviewSetupOpen", True)
  params.ignore_window = True
  assert not set_bridge_without_setup(params, True)
  assert params.get_bool("IonviewSetupOpen")
  assert not params.get_bool("IonviewBridgeEnabled") and not may_run(params, running=False)


@pytest.mark.parametrize(("selected", "fresh"), [("MOCK", True), ("", True), ("HYUNDAI IONIQ 5", False)])
def test_existing_car_does_not_get_an_automatic_first_run_prompt(selected, fresh):
  params = Params()
  params.put("CarSelected3", selected)
  assert is_unconfigured(params) is fresh
