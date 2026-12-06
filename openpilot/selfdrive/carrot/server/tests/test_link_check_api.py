import asyncio
import time

import pytest
from aiohttp import CookieJar, web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.carrot.server.features import link_check as feature, params
from openpilot.selfdrive.carrot.server.services import link_check, param_changes
from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM

PARAM = "HyundaiCameraSCC"


def result_fixture():
  now = time.time_ns() // 1_000_000
  return {
    "schemaVersion": 1, "rulesVersion": 1, "resultId": "fake-check-123", "status": "mismatch",
    "capturedAtUnixMs": now - 1000, "expiresAtUnixMs": now + 299_000,
    "capture": {"motion": "parked", "ignition": "on", "started": True, "durationMs": 10_000},
    "context": {"platform": "HYUNDAI_IONIQ_9", "recognition": "recognized", "selectedConnection": "adas",
                "settings": {**link_check.ADAS_SETTINGS, PARAM: 0}},
    "health": {"status": "healthy", "expectedSafetyMatches": True, "heartbeatLost": False, "busOffDelta": [0, 0, 0]},
    "evidence": {"sccControlBuses": [2]},
    "findings": [{"code": "camera_scc_mismatch", "severity": "warning", "param": PARAM,
                  "current": 0, "recommended": 1, "action": "apply"}],
  }


@pytest.fixture
def fake(monkeypatch, tmp_path):
  result = result_fixture()
  saved = {**result["context"]["settings"], "CarSelected3": "Hyundai Ioniq 9", CONNECTION_METHOD_PARAM: "adas"}
  runtime = {"allowed": True, "state": "result", "progress": 0, "retryAfterMs": 0,
             "resultId": result["resultId"], "eligible": [PARAM]}
  calls = []
  monkeypatch.setattr(link_check, "_superseded_result", None)
  monkeypatch.setattr(feature, "Params", lambda: saved)
  monkeypatch.setattr(feature, "HAS_PARAMS", True)
  monkeypatch.setattr(link_check, "read_result", lambda *_: result)
  monkeypatch.setattr(link_check, "check_state", lambda: runtime)
  monkeypatch.setattr(link_check, "request_check", lambda: {"ok": True, "state": "waiting", "retryAfterMs": 30_000})
  monkeypatch.setattr(link_check, "verify_apply", lambda *args: runtime["allowed"] is True and args == (result["resultId"], PARAM, 0))
  monkeypatch.setattr(feature, "get_settings_cached", lambda: ({}, {}, {PARAM: {"min": 0, "max": 3}}, []))
  monkeypatch.setattr(param_changes, "CARROT_PARAM_CHANGES_PATH", str(tmp_path / "param-changes.jsonl"))

  def write(name, value, _def):
    calls.append((name, value))
    saved[name] = value

  monkeypatch.setattr(feature, "set_param_value", write)
  return result, saved, runtime, calls


@pytest.fixture
def app():
  app = web.Application()
  params.register(app)
  feature.register(app)
  return app


async def prepare(client, **overrides):
  payload = {"resultId": "fake-check-123", "name": PARAM, "expectedOld": 0, **overrides}
  response = await client.post("/api/link_check/prepare", json=payload)
  return response.status, await response.json()


async def confirm(client, token):
  response = await client.post("/api/param_set", json={"operation": "link_check_apply", "token": token})
  return response.status, await response.json()


@pytest.mark.asyncio
async def test_request_progress_and_result_are_read_only(app, fake):
  result, _, runtime, writes = fake
  async with TestClient(TestServer(app)) as client:
    waiting = await client.post("/api/link_check/request", json={})
    assert (await waiting.json())["state"] == "waiting"
    runtime.update(state="running", progress=40, retryAfterMs=26_000)
    progress = await (await client.get("/api/link_check")).json()
    assert (progress["state"], progress["progress"], progress["retryAfterMs"]) == ("running", 40, 26_000)
    runtime.update(state="result")
    payload = await (await client.get("/api/link_check")).json()
    assert payload["result"] == result and payload["eligible"] == [PARAM]
    response = await client.get(f"/api/params_bulk?names={link_check.RESULT_KEY}")
    assert not (await response.json())["values"]
  assert not writes


@pytest.mark.parametrize(("section", "key", "value"), [
  ("capture", "motion", "moving"), ("capture", "motion", "unknown"), ("capture", "ignition", "off"),
  ("context", "recognition", "mock"), ("context", "selectedConnection", "camera"),
  ("health", "status", "fault"), ("health", "heartbeatLost", True),
  ("health", "expectedSafetyMatches", False), ("health", "busOffDelta", [0, 0, 1]),
  ("findings", "action", "use_preset"), ("findings", "recommended", 2),
])
@pytest.mark.asyncio
async def test_prepare_requires_supported_healthy_parked_recommendation(app, fake, section, key, value):
  result, _, _, writes = fake
  target = result[section][0] if section == "findings" else result[section]
  target[key] = value
  async with TestClient(TestServer(app)) as client:
    status, _ = await prepare(client)
  assert status == 409 and not writes


@pytest.mark.parametrize("change", ("expired", "changed_result", "live_drive", "live_engaged", "settings", "preset", "cancel", "candidate"))
@pytest.mark.asyncio
async def test_apply_rechecks_and_refuses_stale_or_cancelled_confirmation(app, fake, change):
  result, store, runtime, writes = fake
  async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
    status, body = await prepare(client)
    assert status == 200
    token = body["token"]
    if change == "expired":
      result["expiresAtUnixMs"] = result["capturedAtUnixMs"]
    elif change == "changed_result":
      result["resultId"] = "next-result"
    elif change in ("live_drive", "live_engaged"):
      runtime["allowed"] = False
    elif change == "settings":
      store[PARAM] = 2
    elif change == "preset":
      with link_check.connection_settings_write(link_check.ADAS_SETTINGS):
        pass
    elif change == "cancel":
      await client.post("/api/link_check/cancel", json={"token": token})
    else:
      result["findings"][0]["action"] = "info"
    assert (await confirm(client, token))[0] == 409
  assert not writes
  assert not param_changes.read_param_changes()


@pytest.mark.asyncio
async def test_foreign_session_is_refused_and_concurrent_retry_logs_once(app, fake):
  _, saved, _, writes = fake
  async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
    status, prepared = await prepare(client)
    assert status == 200
    token = prepared["token"]
    async with TestClient(TestServer(app)) as other:
      assert (await confirm(other, token))[0] == 409
    first, retry = await asyncio.gather(confirm(client, token), confirm(client, token))
    assert first == retry == (200, {"ok": True, "name": PARAM, "value": 1, "historySaved": True})
    assert (await prepare(client))[0] == 409
  assert writes == [(PARAM, 1)] and saved[PARAM] == 1
  row, = param_changes.read_param_changes(source="link_check")
  assert (row["name"], row["prev"], row["next"], row["engaged"]) == (PARAM, 0, 1, False)


@pytest.mark.parametrize("failure", ("write", "readback", "history"))
@pytest.mark.asyncio
async def test_failure_returns_same_outcome_without_repeating_the_write(app, fake, monkeypatch, failure):
  _, saved, _, writes = fake
  if failure in ("write", "readback"):
    def fail_write(name, value, _definition):
      writes.append((name, value))
      if failure == "write":
        raise OSError
    monkeypatch.setattr(feature, "set_param_value", fail_write)
  else:
    monkeypatch.setattr(feature, "append_param_change", lambda *args, **kwargs: None)
  async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
    _, prepared = await prepare(client)
    token = prepared["token"]
    first = await confirm(client, token)
    assert first == await confirm(client, token)
    assert first[0] == (200 if failure == "history" else 500)
    if failure == "history":
      assert first[1]["historySaved"] is False
  assert writes == [(PARAM, 1)]
  assert saved[PARAM] == int(failure == "history")


def test_local_adapter_maps_core_progress_and_defaults_to_guidance(monkeypatch):
  import sys
  from types import ModuleType

  broker = ModuleType("openpilot.selfdrive.ioniq9_link_check.client")
  operations = []
  result = result_fixture()

  def request(operation, timeout):
    operations.append((operation, timeout))
    return {"state": "capturing", "progress": {"elapsedMs": 4200, "reason": "waiting_for_can"},
            "result": result, "retryAfterMs": 20_000}

  broker.request = request
  monkeypatch.setitem(sys.modules, broker.__name__, broker)
  assert link_check.request_check()["state"] == "running"
  status = link_check.check_state()
  assert status["progress"] == 42 and status["result"] == result
  assert status["retryAfterMs"] == 20_000 and status["eligible"] == []
  assert not link_check.verify_apply("fake", PARAM, 0)

  broker.verify_apply = lambda rid, name, old, timeout: (rid, name, old, timeout) == ("fake", PARAM, 0, 0.15)
  assert link_check.verify_apply("fake", PARAM, 0)
  assert operations == [("start", 0.5), ("status", 0.5)]
  monkeypatch.setitem(sys.modules, broker.__name__, None)
  assert link_check.check_state()["state"] == "unavailable"
  assert not link_check.verify_apply("fake", PARAM, 0)


@pytest.mark.asyncio
async def test_start_rejects_cross_origin_and_non_json_without_cooldown(app, monkeypatch):
  starts = []

  def start():
    starts.append(30_000)
    return {"ok": True, "state": "waiting", "retryAfterMs": starts[-1]}

  monkeypatch.setattr(link_check, "request_check", start)
  async with TestClient(TestServer(app)) as client:
    origin = str(client.make_url("/").origin())
    response = await client.post("/api/link_check/request", data={"start": "1"}, headers={"Origin": "http://second.example"})
    assert response.status == 403
    response = await client.post("/api/link_check/request", json={}, headers={"Origin": "http://second.example"})
    assert response.status == 403
    response = await client.post("/api/link_check/request", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status == 403
    assert not starts
    response = await client.post("/api/link_check/request", data={"start": "1"}, headers={"Origin": origin})
    assert response.status == 415
    response = await client.post("/api/link_check/request", json=[], headers={"Origin": origin})
    assert response.status == 400
    assert not starts
    response = await client.post("/api/link_check/request", data="{", headers={"Content-Type": "application/json", "Origin": origin})
    assert response.status == 400
    assert not starts
    response = await client.post("/api/link_check/request", json={}, headers={"Origin": origin})
    assert (await response.json())["retryAfterMs"] == 30_000
    assert starts == [30_000]


@pytest.mark.asyncio
async def test_manual_write_cannot_claim_normalized_link_check_source(app, fake, monkeypatch):
  _, _, _, writes = fake
  monkeypatch.setattr(params, "set_param_value", lambda *args: writes.append(args))
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/param_set", json={"name": PARAM, "value": 1, "source": " link_check "})
    assert response.status == 400
  assert not writes
  assert not param_changes.read_param_changes()


@pytest.mark.asyncio
async def test_saved_stock_connection_blocks_cached_adas_recommendation(app, fake):
  _, saved, _, writes = fake
  saved[CONNECTION_METHOD_PARAM] = "stock"
  async with TestClient(TestServer(app)) as client:
    status, _ = await prepare(client)
  assert status == 409
  assert not writes
