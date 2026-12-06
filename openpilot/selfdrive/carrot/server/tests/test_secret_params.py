"""carrot_server never hands out a DONT_LOG param (tokens, keys): the web reads params by any name it likes."""
import asyncio
import base64
import hashlib
import importlib.util
import json
import sys
import types
import zlib
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import FormData, web

from openpilot.common.params import Params, ParamKeyFlag
from openpilot.selfdrive.carrot.server.services import params as service

TOKEN = "secret-token-123"
LEGACY_TOKEN_KEY = "IonviewBridgeToken"
LEGACY_ENABLED_KEY = "IonviewBridgeEnabled"
SECRETS = ("HioniqBridgeToken", "AccessToken", "SecOCKey", "NavDestinationTemporary", "LiveTorqueParameters")


def test_params_expose_their_flags():
  params = Params()
  assert params.get_key_flag("HioniqBridgeToken") & ParamKeyFlag.DONT_LOG
  assert params.get_key_flag("HioniqBridgeToken") & ParamKeyFlag.PERSISTENT
  assert not params.get_key_flag("HioniqBridgeEnabled") & ParamKeyFlag.DONT_LOG


def test_the_secret_set_is_every_dont_log_key():
  secrets = service.secret_param_names()
  assert set(SECRETS) <= secrets
  assert not {"HioniqBridgeEnabled", "LanguageSetting", "IsMetric", "DongleId", "GithubUsername"} & secrets
  params = Params()
  assert secrets == {k.decode() for k in params.all_keys() if params.get_key_flag(k) & ParamKeyFlag.DONT_LOG} | {LEGACY_TOKEN_KEY}


def test_an_old_params_library_gets_the_same_set_from_the_header(monkeypatch):
  expected = service.secret_param_names()
  monkeypatch.setattr(service, "Params", object)
  service.secret_param_names.cache_clear()
  try:
    assert service.secret_param_names() == expected
  finally:
    service.secret_param_names.cache_clear()


def test_reads_by_name_never_return_a_secret():
  Params().put("HioniqBridgeToken", TOKEN)
  Params().put_bool("IsMetric", True)
  assert service.get_param_value("HioniqBridgeToken", "") == ""
  values = service.get_param_values(["HioniqBridgeToken", "IsMetric"], {"HioniqBridgeToken": "", "IsMetric": False})
  assert values == {"HioniqBridgeToken": "", "IsMetric": True}
  assert TOKEN not in json.dumps(values)


def test_backups_never_carry_a_secret(tmp_path):
  Params().put("HioniqBridgeToken", TOKEN)
  backup = service.get_all_param_values_for_backup()
  assert not set(SECRETS) & backup.keys()
  assert "LanguageSetting" in backup
  path = tmp_path / "params_backup.json"
  path.write_text(json.dumps({"HioniqBridgeToken": TOKEN, "IsMetric": "1"}))
  assert service.read_param_backup_values(str(path)) == {"IsMetric": "1"}


def _load_params_routes():
  package = "openpilot.selfdrive.carrot.server.features"
  directory = Path(__file__).resolve().parents[1] / "features"
  namespace = types.ModuleType(package)
  namespace.__path__ = [str(directory)]
  spec = importlib.util.spec_from_file_location(package + ".params", directory / "params.py")
  module = importlib.util.module_from_spec(spec)
  with pytest.MonkeyPatch.context() as patch:
    patch.setitem(sys.modules, package, namespace)
    spec.loader.exec_module(module)
  return module


@pytest.fixture
def recorded():
  """Every entry the change history receives (a spy: it records, it does not drop)."""
  return []


@pytest.fixture
def client(tmp_path, monkeypatch, recorded):
  from openpilot.selfdrive.carrot.server.services import param_changes
  monkeypatch.setattr(param_changes, "PARAM_CHANGES_PATH", str(tmp_path / "changes.jsonl"), raising=False)
  routes = _load_params_routes()
  monkeypatch.setattr(routes, "append_param_change", lambda *a, **k: recorded.append((a, k)))
  monkeypatch.setattr(routes, "PARAMS_BACKUP_PATH", str(tmp_path / "params_backup.json"))
  monkeypatch.setattr(routes, "is_drive_engaged", lambda request: False)
  app = web.Application()
  routes.register(app)

  async def make():
    c = TestClient(TestServer(app))
    await c.start_server()
    return c
  loop = asyncio.new_event_loop()
  c = loop.run_until_complete(make())
  yield loop, c
  loop.run_until_complete(c.close())
  loop.close()


def test_the_bulk_route_hides_secrets_and_still_serves_settings(client):
  loop, c = client
  Params().put("HioniqBridgeToken", TOKEN)
  Params().put_bool("HioniqBridgeEnabled", True)

  async def go():
    resp = await c.get("/api/params_bulk", params={"names": "HioniqBridgeToken,AccessToken,HioniqBridgeEnabled,LanguageSetting"})
    return resp.status, await resp.text()
  status, text = loop.run_until_complete(go())
  assert status == 200
  assert TOKEN not in text
  values = json.loads(text)["values"]
  assert values["HioniqBridgeEnabled"] is True
  assert values["HioniqBridgeToken"] in ("", 0)
  assert "LanguageSetting" in values


def test_the_web_toggle_still_writes(client):
  from openpilot.selfdrive.hioniq_setup.setupd import may_run

  params = Params()
  params.put_bool("HioniqSetupOpen", True)
  loop, c = client

  async def go():
    resp = await c.post("/api/param_set", json={"name": "HioniqBridgeEnabled", "value": 1})
    body = await resp.json()
    bulk = await c.get("/api/params_bulk", params={"names": "HioniqBridgeEnabled"})
    return resp.status, body, (await bulk.json())["values"]
  status, body, values = loop.run_until_complete(go())
  assert (status, body["ok"]) == (200, True)
  assert Params().get_bool("HioniqBridgeEnabled") is True
  assert values == {"HioniqBridgeEnabled": True}
  assert not params.get_bool("HioniqSetupOpen") and not may_run(params, running=False)


def test_a_secret_written_through_the_route_never_reaches_the_change_history(client, recorded):
  loop, c = client
  dummy = "dummy-secret-written-by-the-test"

  async def go():
    resp = await c.post("/api/param_set", json={"name": "HioniqBridgeToken", "value": dummy})
    return resp.status
  assert loop.run_until_complete(go()) == 200
  assert Params().get("HioniqBridgeToken") == dummy  # it really was written, through the real path
  assert recorded == []
  assert dummy not in repr(recorded)


def test_a_normal_setting_still_records_its_change(client, recorded):
  loop, c = client
  Params().put_bool("HioniqBridgeEnabled", False)

  async def go():
    return (await c.post("/api/param_set", json={"name": "HioniqBridgeEnabled", "value": 1})).status
  assert loop.run_until_complete(go()) == 200
  assert len(recorded) == 1 and recorded[0][0][0] == "HioniqBridgeEnabled"


@pytest.mark.parametrize(("key", "value"), [("HioniqSetupOpen", True), ("HioniqPairingUntil", 123456)])
def test_web_param_set_rejects_the_setup_window(client, key, value):
  loop, c = client

  async def go():
    response = await c.post("/api/param_set", json={"name": key, "value": value})
    return response.status, await response.json()

  status, body = loop.run_until_complete(go())
  assert status == 403 and body["ok"] is False
  assert not Params().get(key)


def _multipart_restore(client, values):
  loop, c = client

  async def go():
    data = FormData()
    data.add_field("file", json.dumps(values), filename="params_backup.json", content_type="application/json")
    response = await c.post("/api/params_restore", data=data)
    return response.status, await response.json()

  return loop.run_until_complete(go())


@pytest.mark.parametrize("window_open", [False, True])
def test_multipart_restore_ignores_the_setup_flag_and_keeps_a_live_window(client, window_open):
  params = Params()
  params.put_bool("HioniqBridgeEnabled", window_open)
  params.put_bool("HioniqSetupOpen", window_open)
  path = Path(params.get_param_path("HioniqSetupOpen"))
  before = path.stat().st_ino

  status, body = _multipart_restore(client, {"HioniqBridgeEnabled": True, "HioniqSetupOpen": not window_open})
  assert (status, body) == (200, {"ok": True, "result": {"ok_cnt": 1, "fail_cnt": 0, "fails": []}})
  assert params.get_bool("HioniqBridgeEnabled")
  assert params.get_bool("HioniqSetupOpen") is window_open
  if window_open:
    assert path.stat().st_ino == before


@pytest.mark.parametrize("already_enabled", [False, True], ids=["disabled-to-enabled", "enabled-to-enabled"])
def test_multipart_bridge_restore_writes_only_a_changed_value(client, already_enabled):
  from openpilot.selfdrive.hioniq_setup.setupd import param_revision

  params = Params()
  params.put_bool("HioniqBridgeEnabled", already_enabled)
  before = param_revision(params, "HioniqBridgeEnabled")
  assert before is not None

  status, body = _multipart_restore(client, {"HioniqBridgeEnabled": True})

  assert (status, body) == (200, {"ok": True, "result": {"ok_cnt": 1, "fail_cnt": 0, "fails": []}})
  assert params.get_bool("HioniqBridgeEnabled")
  after = param_revision(params, "HioniqBridgeEnabled")
  assert after is not None
  assert (after == before) is already_enabled


def test_backup_download_redacts_legacy_and_current_secrets(client, tmp_path):
  loop, c = client
  data = {LEGACY_TOKEN_KEY: "synthetic-legacy-token", **dict.fromkeys(SECRETS, TOKEN), "IsMetric": "1"}
  (tmp_path / "params_backup.json").write_text(json.dumps(data))

  async def go():
    response = await c.get("/download/params_backup.json")
    return response.status, await response.json()

  assert loop.run_until_complete(go()) == (200, {"IsMetric": "1"})


@pytest.mark.parametrize("current_value", [None, False])
def test_legacy_backup_restores_enablement_but_never_replaces_the_token(client, current_value):
  params = Params()
  params.put("HioniqBridgeToken", TOKEN)
  values = {LEGACY_ENABLED_KEY: True, LEGACY_TOKEN_KEY: "synthetic-legacy-token", "IonviewSetupOpen": True}
  if current_value is not None:
    values["HioniqBridgeEnabled"] = current_value
  status, body = _multipart_restore(client, values)
  assert (status, body) == (200, {"ok": True, "result": {"ok_cnt": 1, "fail_cnt": 0, "fails": []}})
  assert params.get_bool("HioniqBridgeEnabled") is (current_value is None)
  assert params.get("HioniqBridgeToken") == TOKEN
  assert not params.get_bool("HioniqSetupOpen")

def test_legacy_preview_and_validated_restore_use_current_names_and_redact_tokens(client):
  loop, c = client

  async def go():
    data = {"values": {LEGACY_ENABLED_KEY: True, LEGACY_TOKEN_KEY: TOKEN}, "keys": [LEGACY_ENABLED_KEY]}
    preview = await c.post("/api/params_restore_preview", json=data)
    restore = await c.post("/api/params_restore_json", json=data)
    return (preview.status, await preview.json()), (restore.status, await restore.json())

  (preview_status, preview), (restore_status, restore) = loop.run_until_complete(go())
  assert preview_status == restore_status == 200
  assert TOKEN not in json.dumps([preview, restore])
  entries = preview["preview"]["entries"]
  assert [(entry["key"], entry["apply"]) for entry in entries] == [("HioniqBridgeEnabled", True)]
  assert restore["result"]["ok_cnt"] == 1
  assert Params().get_bool("HioniqBridgeEnabled")
  assert Params().get("HioniqBridgeToken") is None


def test_legacy_qr_backup_restores_the_hashed_bridge_key(monkeypatch):
  current_names = service._backup_param_names()
  legacy_names = [LEGACY_ENABLED_KEY if name == "HioniqBridgeEnabled" else name for name in current_names]
  with monkeypatch.context() as patch:
    patch.setattr(service, "_backup_param_names", lambda: legacy_names)
    payload = service.build_params_qr_payload({LEGACY_ENABLED_KEY: "1"})["payload"]

  decoded = service.parse_params_qr_payload(payload)
  result = service.restore_param_values_validated(decoded)
  assert result["result"]["ok_cnt"] == 1
  assert Params().get_bool("HioniqBridgeEnabled")


def test_legacy_cqr2_backup_restores_the_hashed_bridge_key():
  digest = hashlib.sha256(LEGACY_ENABLED_KEY.encode()).digest()[:3]
  key_code = base64.urlsafe_b64encode(digest).decode().rstrip("=")
  # CQR2 carries only the short hash in this pair, with no plaintext fallback.
  compressed = zlib.compress(json.dumps([2, [[key_code, "1"]]]).encode())
  encoded = base64.urlsafe_b64encode(compressed).decode().rstrip("=")
  checksum = hashlib.sha256(compressed).hexdigest()[:12]
  payload = f"CQR2.{encoded}.{checksum}"

  params = Params()
  assert not params.get_bool("HioniqBridgeEnabled")
  decoded = service.parse_params_qr_payload(payload)
  service.restore_param_values_validated(decoded)
  assert params.get_bool("HioniqBridgeEnabled")
