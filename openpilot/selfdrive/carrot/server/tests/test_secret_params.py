"""carrot_server never hands out a DONT_LOG param (tokens, keys): the web reads params by any name it likes."""
import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import FormData, web

from openpilot.common.params import Params, ParamKeyFlag
from openpilot.selfdrive.carrot.server.services import params as service

TOKEN = "secret-token-123"
SECRETS = ("IonviewBridgeToken", "AccessToken", "SecOCKey", "NavDestinationTemporary", "LiveTorqueParameters")


def test_params_expose_their_flags():
  params = Params()
  assert params.get_key_flag("IonviewBridgeToken") & ParamKeyFlag.DONT_LOG
  assert params.get_key_flag("IonviewBridgeToken") & ParamKeyFlag.PERSISTENT
  assert not params.get_key_flag("IonviewBridgeEnabled") & ParamKeyFlag.DONT_LOG


def test_the_secret_set_is_every_dont_log_key():
  secrets = service.secret_param_names()
  assert set(SECRETS) <= secrets
  assert not {"IonviewBridgeEnabled", "LanguageSetting", "IsMetric", "DongleId", "GithubUsername"} & secrets
  params = Params()
  assert secrets == {k.decode() for k in params.all_keys() if params.get_key_flag(k) & ParamKeyFlag.DONT_LOG}


def test_an_old_params_library_gets_the_same_set_from_the_header():
  assert service._secret_names_from_header() == service.secret_param_names()


def test_reads_by_name_never_return_a_secret():
  Params().put("IonviewBridgeToken", TOKEN)
  Params().put_bool("IsMetric", True)
  assert service.get_param_value("IonviewBridgeToken", "") == ""
  values = service.get_param_values(["IonviewBridgeToken", "IsMetric"], {"IonviewBridgeToken": "", "IsMetric": False})
  assert values == {"IonviewBridgeToken": "", "IsMetric": True}
  assert TOKEN not in json.dumps(values)


def test_backups_never_carry_a_secret(tmp_path):
  Params().put("IonviewBridgeToken", TOKEN)
  backup = service.get_all_param_values_for_backup()
  assert not set(SECRETS) & backup.keys()
  assert "LanguageSetting" in backup
  path = tmp_path / "params_backup.json"
  path.write_text(json.dumps({"IonviewBridgeToken": TOKEN, "IsMetric": "1"}))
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
  Params().put("IonviewBridgeToken", TOKEN)
  Params().put_bool("IonviewBridgeEnabled", True)

  async def go():
    resp = await c.get("/api/params_bulk", params={"names": "IonviewBridgeToken,AccessToken,IonviewBridgeEnabled,LanguageSetting"})
    return resp.status, await resp.text()
  status, text = loop.run_until_complete(go())
  assert status == 200
  assert TOKEN not in text
  values = json.loads(text)["values"]
  assert values["IonviewBridgeEnabled"] is True
  assert values["IonviewBridgeToken"] in ("", 0)
  assert "LanguageSetting" in values


def test_the_web_toggle_still_writes(client):
  from openpilot.selfdrive.ionview_setup.setupd import may_run

  params = Params()
  params.put_bool("IonviewSetupOpen", True)
  loop, c = client

  async def go():
    resp = await c.post("/api/param_set", json={"name": "IonviewBridgeEnabled", "value": 1})
    body = await resp.json()
    bulk = await c.get("/api/params_bulk", params={"names": "IonviewBridgeEnabled"})
    return resp.status, body, (await bulk.json())["values"]
  status, body, values = loop.run_until_complete(go())
  assert (status, body["ok"]) == (200, True)
  assert Params().get_bool("IonviewBridgeEnabled") is True
  assert values == {"IonviewBridgeEnabled": True}
  assert not params.get_bool("IonviewSetupOpen") and not may_run(params, running=False)


def test_a_secret_written_through_the_route_never_reaches_the_change_history(client, recorded):
  loop, c = client
  dummy = "dummy-secret-written-by-the-test"

  async def go():
    resp = await c.post("/api/param_set", json={"name": "IonviewBridgeToken", "value": dummy})
    return resp.status
  assert loop.run_until_complete(go()) == 200
  assert Params().get("IonviewBridgeToken") == dummy  # it really was written, through the real path
  assert recorded == []
  assert dummy not in repr(recorded)


def test_a_normal_setting_still_records_its_change(client, recorded):
  loop, c = client
  Params().put_bool("IonviewBridgeEnabled", False)

  async def go():
    return (await c.post("/api/param_set", json={"name": "IonviewBridgeEnabled", "value": 1})).status
  assert loop.run_until_complete(go()) == 200
  assert len(recorded) == 1 and recorded[0][0][0] == "IonviewBridgeEnabled"


def test_web_param_set_rejects_the_setup_window(client):
  loop, c = client

  async def go():
    response = await c.post("/api/param_set", json={"name": "IonviewSetupOpen", "value": True})
    return response.status, await response.json()

  status, body = loop.run_until_complete(go())
  assert status == 403 and body["ok"] is False
  assert not Params().get_bool("IonviewSetupOpen")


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
  params.put_bool("IonviewBridgeEnabled", window_open)
  params.put_bool("IonviewSetupOpen", window_open)
  path = Path(params.get_param_path("IonviewSetupOpen"))
  before = path.stat().st_ino

  status, body = _multipart_restore(client, {"IonviewBridgeEnabled": True, "IonviewSetupOpen": not window_open})
  assert (status, body) == (200, {"ok": True, "result": {"ok_cnt": 1, "fail_cnt": 0, "fails": []}})
  assert params.get_bool("IonviewBridgeEnabled")
  assert params.get_bool("IonviewSetupOpen") is window_open
  if window_open:
    assert path.stat().st_ino == before


@pytest.mark.parametrize("already_enabled", [False, True], ids=["disabled-to-enabled", "enabled-to-enabled"])
def test_multipart_bridge_restore_writes_only_a_changed_value(client, already_enabled):
  from openpilot.selfdrive.ionview_setup.setupd import param_revision

  params = Params()
  params.put_bool("IonviewBridgeEnabled", already_enabled)
  before = param_revision(params, "IonviewBridgeEnabled")
  assert before is not None

  status, body = _multipart_restore(client, {"IonviewBridgeEnabled": True})

  assert (status, body) == (200, {"ok": True, "result": {"ok_cnt": 1, "fail_cnt": 0, "fails": []}})
  assert params.get_bool("IonviewBridgeEnabled")
  after = param_revision(params, "IonviewBridgeEnabled")
  assert after is not None
  assert (after == before) is already_enabled
