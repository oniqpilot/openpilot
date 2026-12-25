"""The first start of 1.0.31 (oniq/public_start.py) and the uploads (system/athena/registration.py): once, never on the owner's comma, and
what the driver chooses afterwards stays."""
import inspect
import json
import signal
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import ParamKeyFlag
from openpilot.oniq import owner, public_start
from openpilot.oniq.public_start import DONE, TRIALS, UPLOAD_ALERT
from openpilot.oniq.tests import test_owner
from openpilot.oniq.tests.test_owner import GOOD, HIS, write
from openpilot.oniq.tests.test_public_defaults import FROM_1_0_30, boot
from openpilot.system.athena import manage_athenad, registration
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID, UPLOAD_PARAM, comma_dongle_id, register
from openpilot.system.manager.process_config import managed_processes

params = test_owner.params  # the fixture
ID = "0123456789abcdef"


def start(params, path):
  """manager_init's part"""
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  owner.init(params, path)
  boot(params)


def test_the_manager_runs_it_after_the_owners_file_and_before_the_defaults():
  from openpilot.system.manager import manager
  source = inspect.getsource(manager.manager_init)
  assert source.index("owner.init(params)") < source.index("public_start.init(params)") < source.index("get_default_value") < source.index("register(")


def test_a_strangers_choice_after_the_update_stays(params, tmp_path):
  for key, value in FROM_1_0_30.items():
    params.put(key, value, block=True)
  start(params, tmp_path / "none")
  assert [params.get(key) for key in TRIALS] == [False] * 5
  assert params.get(UPLOAD_ALERT) is not None and not params.get_bool(UPLOAD_PARAM)
  params.put_bool("OniqCloseUp", True, block=True)
  params.put_bool(UPLOAD_PARAM, True, block=True)
  start(params, tmp_path / "none")
  assert params.get_bool("OniqCloseUp") and params.get_bool(UPLOAD_PARAM)
  assert params.get(UPLOAD_ALERT) is None  # told once


def test_nothing_changes_on_the_owners_comma(params, tmp_path):
  path = tmp_path / "owner.json"
  write(path, GOOD)
  params.put("DongleId", UNREGISTERED_DONGLE_ID, block=True)
  for key, value in (FROM_1_0_30 | HIS).items():
    if key != "OniqLeverLaneChange":
      params.put(key, value, block=True)
  start(params, path)
  assert {key: params.get(key) for key in HIS} == HIS
  assert params.get(UPLOAD_ALERT) is None
  path.unlink()  # lost later: his values stay, only what the file allows goes
  start(params, path)
  assert {key: params.get(key) for key in HIS} == HIS
  assert params.get(owner.OFFROAD_ALERT) is not None and params.get(UPLOAD_ALERT) is None


def test_the_owners_values_come_back_when_his_file_is_written_late(params, tmp_path):
  path = tmp_path / "owner.json"
  for key, value in FROM_1_0_30.items():
    params.put(key, value, block=True)
  start(params, path)
  assert not params.get_bool("OniqSteerSmooth")
  write(path, GOOD)
  start(params, path)
  assert {key: params.get(key) for key in HIS} == HIS


def test_a_start_cut_short_does_it_again(params, tmp_path):
  params.put_bool("OniqCloseUp", True, block=True)
  with patch("openpilot.selfdrive.selfdrived.alertmanager.set_offroad_alert", side_effect=OSError), pytest.raises(OSError):
    public_start.init(params)
  assert not params.get_bool(DONE)
  start(params, tmp_path / "none")
  assert params.get_bool(DONE) and params.get(UPLOAD_ALERT) is not None


@pytest.fixture
def server(params, monkeypatch):
  """comma's registration: the answers it gives, one after the other"""
  monkeypatch.setattr(registration, "get_key_pair", lambda: ("RS256", "private", "public"))
  monkeypatch.setattr(registration.jwt, "encode", lambda *a, **kw: "token")
  monkeypatch.setattr(registration.HARDWARE, "get_imei", lambda: "0")
  monkeypatch.setattr(registration, "PC", False)
  clock = [1000.]
  monkeypatch.setattr(registration.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
  monkeypatch.setattr(registration.time, "monotonic", lambda: clock[0])
  answers = []

  def api_get(endpoint, **kw):
    answer = answers.pop(0) if answers else ConnectionError("no internet")
    if isinstance(answer, Exception):
      clock[0] += 5
      raise answer
    return answer

  monkeypatch.setattr(registration, "api_get", api_get)
  return answers, clock


class Answer:
  def __init__(self, status_code, **content):
    self.status_code, self.text = status_code, json.dumps(content)


def test_turned_on_the_device_is_what_it_was(params, server):
  params.put("DongleId", ID, block=True)
  assert register() == ID and comma_dongle_id() == UNREGISTERED_DONGLE_ID
  params.put_bool(UPLOAD_PARAM, True, block=True)
  assert register() == comma_dongle_id() == ID and registration.is_registered_device()
  assert all(managed_processes[name].should_run(started, params, None) for name in ("uploader", "manage_athenad") for started in (False, True))


def test_the_id_in_the_device_needs_no_request(params, server):
  persist = Path(Paths.persist_root()) / "comma"
  persist.mkdir(parents=True, exist_ok=True)
  (persist / "dongle_id").write_text(ID + "\n")
  try:
    assert register() == ID == params.get("DongleId")
  finally:
    (persist / "dongle_id").unlink()


def test_an_unregistered_device_registers_once_it_is_turned_on(params, server):
  answers, _ = server
  answers.append(Answer(200, dongle_id=ID))
  assert register() == UNREGISTERED_DONGLE_ID and params.get("DongleId") is None and len(answers) == 1
  params.put_bool(UPLOAD_PARAM, True, block=True)
  assert register() == ID == params.get("DongleId")


def test_without_internet_the_start_goes_on_and_the_next_one_asks_again(params, server):
  answers, clock = server
  params.put_bool(UPLOAD_PARAM, True, block=True)
  before = clock[0]
  assert register() == UNREGISTERED_DONGLE_ID and params.get("DongleId") is None
  assert clock[0] - before < 40
  answers.append(Answer(200, dongle_id=ID))
  assert register() == ID


def test_a_refused_device_is_told_only_if_he_wants_the_uploads(params, server):
  answers, _ = server
  params.put_bool(UPLOAD_PARAM, True, block=True)
  answers.append(Answer(403))
  assert register() == UNREGISTERED_DONGLE_ID and params.get("Offroad_UnregisteredHardware") is not None
  params.put_bool(UPLOAD_PARAM, False, block=True)
  assert register() == UNREGISTERED_DONGLE_ID and params.get("Offroad_UnregisteredHardware") is None


def test_the_connection_ends_when_it_is_turned_off(params):
  """manage_athenad's own loop around a stand-in for athenad: it goes and nothing starts it again."""
  params.put_bool(UPLOAD_PARAM, True, block=True)
  signals, starts = [], []

  class Child:
    pid, exitcode, alive = 4711, 0, True

    def __init__(self, **kw):
      starts.append(kw)

    def start(self):
      params.put_bool(UPLOAD_PARAM, False, block=True)

    def is_alive(self):
      return self.alive

    def join(self, timeout=None):
      self.alive = self.alive and not signals

    def kill(self):
      pass

  with (patch.object(manage_athenad, "Process", Child), patch.object(manage_athenad.os, "kill", lambda pid, sig: signals.append((pid, sig))),
        patch.object(manage_athenad.time, "sleep", lambda s: None)):
    began = time.monotonic()
    manage_athenad.main()
  assert signals == [(4711, signal.SIGINT)] and len(starts) == 1 and time.monotonic() - began < 5
