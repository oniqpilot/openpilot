"""Overtake assist lock against ticket 1's real Kick test grant writer (features/kick_test.py).

The toggle is usable only when OvertakeKickVerified is set AND the grant file names the current car. Settings, the
web API and modeld (overtake_io.OvertakeLock) must agree, including for an install verified before the grant file
existed (param set, no JSON): that one shows the toggle locked, never enabled-but-ignored.

No real device path is touched: the grant file lives in tmp_path (the feature, the settings service and modeld's
reader are all pointed there), Params run under the per-test OPENPILOT_PREFIX from the root conftest, and every
param this file sets is cleared again.
"""
import asyncio
import os

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.cereal import car
from openpilot.common.params import Params
from opendbc.car.hyundai.values import HyundaiSafetyFlags
from openpilot.selfdrive.carrot.server import config
from openpilot.selfdrive.carrot.server.features import kick_test as feature
from openpilot.selfdrive.carrot.server.services import kick_test, param_changes
from openpilot.selfdrive.carrot.server.services import params as service
from openpilot.selfdrive.controls.lib import overtake_io

TOGGLE, LOCK = "OvertakeAssistHighway", "OvertakeKickVerified"
CAR, OTHER = "HYUNDAI_IONIQ_9", "KIA_EV9"
CONFIRM = {"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)}


def car_params(fingerprint):
  cp = car.CarParams.new_message(carFingerprint=fingerprint, brand="hyundai", passive=False)
  cp.init("safetyConfigs", 1)
  cp.safetyConfigs[0].safetyParam = int(HyundaiSafetyFlags.CANFD_BLINKER_KICK)
  return cp.to_bytes()


@pytest.fixture
def device(monkeypatch, tmp_path):
  assert os.environ.get("OPENPILOT_PREFIX")  # Params are namespaced per test by the root conftest
  state = tmp_path / "state"
  state.mkdir()
  grant = str(state / service.OVERTAKE_GRANT_FILE)
  monkeypatch.setattr(config, "CARROT_STATE_DIR", str(state))   # read at call time by services.params
  monkeypatch.setattr(feature, "STORE_PATH", grant)
  monkeypatch.setattr(param_changes, "CARROT_PARAM_CHANGES_PATH", str(tmp_path / "param-changes.jsonl"))
  params = Params()
  params.put("CarParams", car_params(CAR))
  params.put_bool(LOCK, False)
  params.put_bool(TOGGLE, False)
  yield params, grant
  for key in (LOCK, TOGGLE):
    params.remove(key)
  params.remove("CarParams")


def modeld_enabled(params, grant, fingerprint=CAR):
  return overtake_io.OvertakeLock(params, True, fingerprint, grant=overtake_io.KickTestGrant(grant)).read()[0]


def runtime_for(params, grant):
  runtime = feature.Runtime(clock=lambda: 100., store=kick_test.Store(grant), read=lambda path, default=None: default,
                            write=lambda path, value: None, remove=lambda path: None, params=params)
  runtime.ensure_running = lambda: None
  passed = {"passed": True, "checks": [], "fingerprint": CAR}
  runtime.controller.results = {stage: dict(passed) for stage in kick_test.STAGES}
  runtime.store.save(runtime.controller.results)
  return runtime


def serve(runtime, calls):
  app = web.Application()
  feature.register(app, runtime)

  async def go():
    async with TestClient(TestServer(app)) as client:
      return await calls(client)
  return asyncio.run(go())


def locked_everywhere(params, grant):
  return (service.get_param_value(TOGGLE, 0) is False and not service.overtake_unlocked(params) and
          not modeld_enabled(params, grant))


def test_every_reader_uses_the_same_grant_file():
  # Production constants, compared without touching the files.
  assert feature.os.path.basename(feature.STORE_PATH) == service.OVERTAKE_GRANT_FILE
  assert overtake_io.KICK_TEST_STORE == os.path.join(config.CARROT_STATE_DIR, service.OVERTAKE_GRANT_FILE)
  assert os.path.dirname(feature.STORE_PATH) == config.CARROT_STATE_DIR


def test_install_verified_before_the_grant_file_shows_the_toggle_locked(device):
  params, grant = device
  params.put_bool(LOCK, True)    # raw param from before the car-bound grant existed
  params.put_bool(TOGGLE, True)
  assert not os.path.exists(grant)
  assert service.get_param_values([TOGGLE])[TOGGLE] is False
  with pytest.raises(ValueError):
    service.set_param_value(TOGGLE, 1)
  assert locked_everywhere(params, grant)


def test_real_kick_test_grant_unlocks_settings_and_modeld_for_this_car_only(device):
  params, grant = device
  runtime = runtime_for(params, grant)

  async def calls(client):
    assert locked_everywhere(params, grant)
    with pytest.raises(ValueError):
      service.set_param_value(TOGGLE, 1)
    assert (await client.post("/api/kick_test/verify", json=CONFIRM)).status == 200
    assert params.get_bool(LOCK) and runtime.store.verified_fingerprint() == CAR
    service.set_param_value(TOGGLE, 1)
    assert service.get_param_value(TOGGLE, 0) is True and modeld_enabled(params, grant)

    params.put("CarParams", car_params(OTHER))   # car swap: the raw flag may still read 1 for a few seconds
    assert params.get_bool(LOCK) and service.get_param_value(TOGGLE, 0) is False
    assert not modeld_enabled(params, grant, OTHER)

    params.put("CarParams", car_params(CAR))
    assert (await client.post("/api/kick_test/reset", json={})).status == 200  # ticket 1 withdraws flag and grant
    assert locked_everywhere(params, grant)
  serve(runtime, calls)


class FailingFlag:
  """Real Params, except that writing OvertakeKickVerified fails (e.g. a full or read-only params partition)."""
  def __init__(self, params):
    self.params = params

  def __getattr__(self, name):
    return getattr(self.params, name)

  def put_bool(self, key, value):
    if key == LOCK:
      raise OSError("params write failed")
    self.params.put_bool(key, value)


def test_failed_flag_write_never_leaves_a_grant_for_a_legacy_true_flag(device):
  params, grant = device
  params.put_bool(LOCK, True)    # legacy flag from before the grant file
  runtime = runtime_for(FailingFlag(params), grant)

  async def calls(client):
    assert (await client.post("/api/kick_test/verify", json=CONFIRM)).status == 500
  serve(runtime, calls)
  assert runtime.store.verified_fingerprint() == ""
  assert locked_everywhere(params, grant)


def test_failed_grant_write_drops_the_flag_and_stays_locked(device, monkeypatch):
  params, grant = device
  runtime = runtime_for(params, grant)

  def refuse(results, verified=None):
    raise OSError("disk full")
  monkeypatch.setattr(runtime.store, "save", refuse)

  async def calls(client):
    assert (await client.post("/api/kick_test/verify", json=CONFIRM)).status == 500
  serve(runtime, calls)
  assert params.get_bool(LOCK) is False and runtime.store.verified_fingerprint() == ""
  assert locked_everywhere(params, grant)
