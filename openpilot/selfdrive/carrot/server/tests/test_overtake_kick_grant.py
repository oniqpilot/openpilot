"""Overtake assist lock against ticket 1's real Kick test grant writer (features/kick_test.py).

The toggle is usable only when OvertakeKickVerified is set AND the grant file names the current car. Settings, the
web API and modeld (overtake_io.OvertakeLock) must agree, including for an install verified before the grant file
existed (param set, no JSON): that one shows the toggle locked, never enabled-but-ignored.
"""
import asyncio
import os

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.cereal import car
from openpilot.common.params import Params
from opendbc.car.hyundai.values import HyundaiSafetyFlags
from openpilot.selfdrive.carrot.server.config import CARROT_STATE_DIR
from openpilot.selfdrive.carrot.server.features import kick_test as feature
from openpilot.selfdrive.carrot.server.services import kick_test, param_changes
from openpilot.selfdrive.carrot.server.services import params as service
from openpilot.selfdrive.controls.lib import overtake_io

TOGGLE, LOCK = "OvertakeAssistHighway", "OvertakeKickVerified"
CAR, OTHER = "HYUNDAI_IONIQ_9", "KIA_EV9"


def car_params(fingerprint):
  cp = car.CarParams.new_message(carFingerprint=fingerprint, brand="hyundai", passive=False)
  cp.init("safetyConfigs", 1)
  cp.safetyConfigs[0].safetyParam = int(HyundaiSafetyFlags.CANFD_BLINKER_KICK)
  return cp.to_bytes()


@pytest.fixture
def device(monkeypatch, tmp_path):
  monkeypatch.setattr(param_changes, "CARROT_PARAM_CHANGES_PATH", str(tmp_path / "param-changes.jsonl"))
  params = Params()
  saved = params.get("CarParams")
  grant = feature.STORE_PATH
  if os.path.exists(grant):
    os.unlink(grant)
  params.put("CarParams", car_params(CAR))
  params.put_bool(LOCK, False)
  params.put_bool(TOGGLE, False)
  yield params
  params.put_bool(LOCK, False)
  params.put_bool(TOGGLE, False)
  if saved:
    params.put("CarParams", saved)
  else:
    params.remove("CarParams")
  if os.path.exists(grant):
    os.unlink(grant)


def modeld_enabled(params):
  return overtake_io.OvertakeLock(params, True, CAR).read()[0]


def test_every_reader_uses_the_same_grant_file():
  assert feature.STORE_PATH == os.path.join(CARROT_STATE_DIR, service.OVERTAKE_GRANT_FILE) == overtake_io.KICK_TEST_STORE


def test_install_verified_before_the_grant_file_shows_the_toggle_locked(device):
  device.put_bool(LOCK, True)    # raw param from before the car-bound grant existed
  device.put_bool(TOGGLE, True)
  assert not os.path.exists(feature.STORE_PATH)
  assert service.get_param_value(TOGGLE, 0) is False
  assert service.get_param_values([TOGGLE])[TOGGLE] is False
  with pytest.raises(ValueError):
    service.set_param_value(TOGGLE, 1)
  assert not modeld_enabled(device)


def test_real_kick_test_grant_unlocks_settings_and_modeld_for_this_car_only(device):
  writes = []
  runtime = feature.Runtime(clock=lambda: 100., store=kick_test.Store(feature.STORE_PATH),
                            read=lambda path, default=None: default, write=lambda path, value: writes.append(value),
                            remove=lambda path: writes.append(None), params=device)
  runtime.ensure_running = lambda: None
  passed = {"passed": True, "checks": [], "fingerprint": CAR}
  runtime.controller.results = {stage: dict(passed) for stage in kick_test.STAGES}
  runtime.store.save(runtime.controller.results)
  app = web.Application()
  feature.register(app, runtime)
  confirm = {"confirmations": dict.fromkeys(kick_test.CONFIRMATIONS, True)}

  async def go():
    async with TestClient(TestServer(app)) as client:
      assert service.get_param_value(TOGGLE, 0) is False
      with pytest.raises(ValueError):
        service.set_param_value(TOGGLE, 1)

      assert (await client.post("/api/kick_test/verify", json=confirm)).status == 200  # grant, then flag (ticket 1)
      assert device.get_bool(LOCK) and runtime.store.verified_fingerprint() == CAR
      service.set_param_value(TOGGLE, 1)
      assert service.get_param_value(TOGGLE, 0) is True
      assert modeld_enabled(device)

      device.put("CarParams", car_params(OTHER))   # car swap: the raw flag may still read 1 for a few seconds
      assert device.get_bool(LOCK)
      assert service.get_param_value(TOGGLE, 0) is False
      assert not overtake_io.OvertakeLock(device, True, OTHER).read()[0]

      device.put("CarParams", car_params(CAR))
      assert (await client.post("/api/kick_test/reset", json={})).status == 200  # ticket 1 withdraws flag and grant
      assert service.get_param_value(TOGGLE, 0) is False
      assert not modeld_enabled(device)
  asyncio.run(go())
