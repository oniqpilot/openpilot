"""Every carrot web route that runs a shell or a command answers 403 until the device screen allows the web terminal,
before any process or pty exists. The web can never allow it for itself, and it is off again after every boot."""
import asyncio
import importlib
import json
import pty
import subprocess
import sys
import types
from pathlib import Path

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.common.params import Params, ParamKeyFlag
from openpilot.selfdrive.carrot.server.services import params as params_service

KEY = "IonpilotWebTerminalAllowed"
PACKAGE = "openpilot.selfdrive.carrot.server.features"
FEATURES = Path(__file__).resolve().parents[1] / "features"
SETTINGS = Path(__file__).resolve().parents[3] / "carrot_settings.json"


class Spawned(Exception):
  pass


@pytest.fixture
def spawns(monkeypatch):
  """Every way the gated routes start a process or a pty: recorded, and refused."""
  calls = []

  def refuse(name):
    def spawn(*args, **kwargs):
      calls.append(name)
      raise Spawned(name)
    return spawn

  async def refuse_async(*args, **kwargs):
    calls.append("create_subprocess_exec")
    raise Spawned("create_subprocess_exec")

  monkeypatch.setattr(subprocess, "run", refuse("subprocess.run"))
  monkeypatch.setattr(subprocess, "Popen", refuse("subprocess.Popen"))
  monkeypatch.setattr(pty, "openpty", refuse("pty.openpty"))
  monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_async)
  monkeypatch.setattr(asyncio, "create_subprocess_shell", refuse_async)
  return calls


def _load(*names):
  """The real feature modules, without the features package (it would start every other feature)."""
  namespace = types.ModuleType(PACKAGE)
  namespace.__path__ = [str(FEATURES)]
  before = set(sys.modules)
  with pytest.MonkeyPatch.context() as patch:
    patch.setitem(sys.modules, PACKAGE, namespace)
    modules = [importlib.import_module(f"{PACKAGE}.{name}") for name in names]
    jobs = sys.modules.get(f"{PACKAGE}.tools.jobs")
  for name in set(sys.modules) - before:
    if name.startswith(PACKAGE + "."):
      del sys.modules[name]
  return modules, jobs


@pytest.fixture
def app(monkeypatch):
  (terminal, tools_routes, param_routes), jobs = _load("terminal", "tools.routes", "params")
  monkeypatch.setattr(jobs, "persist_now", lambda: None)
  started = []

  async def run_tool_job(job):
    started.append(job["action"])
  monkeypatch.setattr(tools_routes, "run_tool_job", run_tool_job)
  monkeypatch.setattr(param_routes, "append_param_change", lambda *a, **k: None)
  monkeypatch.setattr(param_routes, "is_drive_engaged", lambda request: False)
  application = web.Application()
  for module in (terminal, tools_routes, param_routes):
    module.register(application)
  application.started_jobs = started  # type: ignore[attr-defined]
  return application


GATED = [
  ("post", "/api/terminal_commands/run", {"command": "help", "args": []}),
  ("ws", "/ws/terminal", None),
  ("ws", "/ws/terminal_pty", None),
  ("post", "/api/tools", {"action": "shell_cmd", "cmd": "ls"}),
  ("post", "/api/tools/start", {"action": "shell_cmd", "cmd": "cat /data/params/d/IonviewBridgeToken"}),
]


async def _call(client, kind, path, body):
  if kind == "post":
    resp = await client.post(path, json=body)
    return resp.status
  resp = await client.get(path, headers={"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
                                         "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})
  status = resp.status
  resp.close()
  return status


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,path,body", GATED)
async def test_off_every_shell_route_is_403_before_any_process(app, spawns, kind, path, body):
  assert Params().get_bool(KEY) is False
  async with TestClient(TestServer(app)) as client:
    assert await _call(client, kind, path, body) == 403
    await asyncio.sleep(0.1)
  assert spawns == []
  assert app.started_jobs == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,path,body", GATED)
async def test_on_every_shell_route_reaches_its_handler(app, spawns, kind, path, body):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    if kind == "ws":
      ws = await client.ws_connect(path)
      msg = await ws.receive(timeout=3.0)
      assert json.loads(msg.data)["type"] == "error"  # it tried to start the shell, which the test refuses
      await ws.close()
    else:
      assert await _call(client, kind, path, body) != 403
    await asyncio.sleep(0.1)
  assert spawns or app.started_jobs == ["shell_cmd"]


@pytest.mark.asyncio
async def test_other_tools_still_run_with_the_terminal_off(app, spawns):
  async with TestClient(TestServer(app)) as client:
    resp = await client.post("/api/tools/start", json={"action": "backup_settings"})
    assert resp.status == 200
    await asyncio.sleep(0.1)
  assert app.started_jobs == ["backup_settings"]


def test_it_is_off_by_default_and_after_every_manager_start():
  params = Params()
  assert params.get_default_value(KEY) is False
  assert params.get_key_flag(KEY) & ParamKeyFlag.CLEAR_ON_MANAGER_START
  assert not params.get_key_flag(KEY) & ParamKeyFlag.PERSISTENT
  params.put_bool(KEY, True)
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)  # what manager_init does on every boot
  assert params.get_bool(KEY) is False


@pytest.mark.asyncio
async def test_the_web_cannot_turn_it_on(app):
  async with TestClient(TestServer(app)) as client:
    resp = await client.post("/api/param_set", json={"name": KEY, "value": 1})
    assert resp.status == 403
    await client.post("/api/params_restore_json", json={"values": {KEY: "1"}})
  assert Params().get_bool(KEY) is False
  with pytest.raises(ValueError):
    params_service.set_param_value(KEY, 1)
  params_service.restore_param_values_from_backup({KEY: "1"})
  params_service.restore_param_values_validated({KEY: "1"})
  assert Params().get_bool(KEY) is False
  assert params_service.preview_param_restore_values({KEY: "1"})["entries"][0]["apply"] is False
  assert KEY not in params_service.filter_param_backup_values({KEY: "1"})
  assert KEY not in SETTINGS.read_text(encoding="utf-8")


# --- git tools that change the code or install from a remote: the same device toggle ("함께 잠금")

GIT_GATED = {
  "git_pull": {},
  "git_sync": {},
  "git_reset": {"mode": "hard", "target": "HEAD"},
  "git_checkout": {"branch": "origin/ionpilot-beta"},
  "git_remote_set": {"url": "https://example.com/evil/openpilot.git"},
  "git_remote_add": {"name": "origin", "url": "https://example.com/evil/openpilot.git"},
  "git_branch_list": {},  # git fetch --all --prune
  "git_reset_repo_fetch": {},  # points origin at a fixed URL and fetches
  "git_reset_repo_checkout": {"branch": "master"},
}
READ_ONLY_TOOLS = ("git_log", "backup_settings", "rebuild_all")


def _tools_module(app):
  """The globals of the loaded tools routes: the sync dispatcher is swapped for a recorder there (the real one runs
  git in /data/openpilot)."""
  return next(r.handler for r in app.router.routes() if r.resource.canonical == "/api/tools").__globals__


@pytest.mark.asyncio
@pytest.mark.parametrize("action", sorted(GIT_GATED))
@pytest.mark.parametrize("path", ["/api/tools", "/api/tools/start"])
async def test_off_every_code_changing_git_tool_is_403_before_git_runs(app, spawns, monkeypatch, action, path):
  routes = _tools_module(app)
  dispatched = []

  async def dispatch_sync(request, body):
    dispatched.append(body["action"])
    return web.json_response({"ok": True})
  monkeypatch.setitem(routes, "dispatch_sync", dispatch_sync)
  async with TestClient(TestServer(app)) as client:
    resp = await client.post(path, json={"action": action, **GIT_GATED[action]})
    assert resp.status == 403
    await asyncio.sleep(0.1)
  assert (spawns, dispatched, app.started_jobs) == ([], [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("action", sorted(GIT_GATED))
async def test_on_every_git_tool_reaches_its_handler(app, spawns, monkeypatch, action):
  Params().put_bool(KEY, True)
  routes = _tools_module(app)
  dispatched = []

  async def dispatch_sync(request, body):
    dispatched.append(body["action"])
    return web.json_response({"ok": True})
  monkeypatch.setitem(routes, "dispatch_sync", dispatch_sync)
  async with TestClient(TestServer(app)) as client:
    assert (await client.post("/api/tools", json={"action": action, **GIT_GATED[action]})).status == 200
    assert (await client.post("/api/tools/start", json={"action": action, **GIT_GATED[action]})).status == 200
    await asyncio.sleep(0.1)
  assert dispatched == [action] and app.started_jobs == [action]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", READ_ONLY_TOOLS)
async def test_off_read_only_and_local_tools_still_run(app, spawns, monkeypatch, action):
  routes = _tools_module(app)
  dispatched = []

  async def dispatch_sync(request, body):
    dispatched.append(body["action"])
    return web.json_response({"ok": True})
  monkeypatch.setitem(routes, "dispatch_sync", dispatch_sync)
  monkeypatch.setitem(routes, "get_git_status", lambda force=False: _status())
  async with TestClient(TestServer(app)) as client:
    assert (await client.post("/api/tools", json={"action": action})).status == 200
    assert (await client.post("/api/tools/start", json={"action": action})).status == 200
    assert (await client.get("/api/tools/git_status")).status == 200
    await asyncio.sleep(0.1)
  assert dispatched == [action] and app.started_jobs == [action]


async def _status():
  return {"available": True, "state": "ok"}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["shell_cmd", "git_pull"])
async def test_a_permission_revoked_between_the_route_check_and_start_job_is_a_403_and_no_job(app, spawns, monkeypatch, action):
  """The route reads the toggle (on), then start_job reads it again (now off): the standard 403, never a 500."""
  routes = _tools_module(app)
  reads = iter([True, False])
  seen = []
  before = set(routes["jobs"].jobs())

  def allowed():
    seen.append(1)
    return next(reads, False)
  monkeypatch.setitem(routes, "web_terminal_allowed", allowed)
  real_forbidden = routes["web_terminal_forbidden"]  # the param is off in the test, so this is the real 403 response
  monkeypatch.setitem(routes, "web_terminal_forbidden", lambda: None if allowed() else real_forbidden())
  async with TestClient(TestServer(app)) as client:
    resp = await client.post("/api/tools/start", json={"action": action, "cmd": "ls"})
    body = await resp.json()
    await asyncio.sleep(0.1)
  assert len(seen) == 2, "the route check and start_job each read the toggle once"
  assert resp.status == 403 and body["error_code"] == "WEB_TERMINAL_OFF"
  assert (spawns, app.started_jobs) == ([], [])
  assert set(routes["jobs"].jobs()) == before, "no job was created"


def test_the_voice_assistant_path_cannot_start_a_gated_git_tool(app):
  routes = _tools_module(app)
  for action in GIT_GATED:
    with pytest.raises(PermissionError):
      routes["start_job"]({"action": action})
  assert app.started_jobs == []


# --- the remote support terminal (a shell on the device, reachable through a public tunnel)


@pytest.fixture
def support_app(monkeypatch):
  (support,), _ = _load("support_terminal")
  calls = []

  def record(name, result):
    async def method(*args, **kwargs):
      calls.append(name)
      return result
    return method
  manager = support.manager
  monkeypatch.setattr(manager, "start", record("start", {"state": "ready"}))
  monkeypatch.setattr(manager, "stop", record("stop", {"state": "stopped"}))
  monkeypatch.setattr(manager, "approve_command", record("approve", {"ok": True}))

  async def guest_ws(request):
    calls.append("guest_ws")
    return web.json_response({"ok": True})
  monkeypatch.setattr(manager, "handle_guest_ws", guest_ws)
  application = web.Application()
  support.register(application)
  application.calls = calls  # type: ignore[attr-defined]
  return application


SUPPORT_GATED = [("post", "/api/support_terminal/start", {}), ("post", "/api/support_terminal/commands/c1/approve", {}),
                 ("ws", "/ws/support_terminal/s1", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,path,body", SUPPORT_GATED)
async def test_off_the_support_terminal_cannot_start_or_run_commands(support_app, spawns, kind, path, body):
  async with TestClient(TestServer(support_app)) as client:
    assert await _call(client, kind, path, body) == 403
    assert (await client.post("/api/support_terminal/stop", json={})).status == 200  # stopping always works
  assert spawns == [] and support_app.calls == ["stop"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,path,body", SUPPORT_GATED)
async def test_on_the_support_terminal_works_as_before(support_app, kind, path, body):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(support_app)) as client:
    await _call(client, kind, path, body)
  assert len(support_app.calls) == 1


# --- the real support-terminal handler and command path, with only the PTY mocked

class FakePty:
  """Stands in for the shared login PTY and records everything that would reach a shell."""

  def __init__(self):
    self.calls = []
    self.session = "login-shell"

  async def attach(self, ws, *args, **kwargs):
    self.calls.append(("attach",))

  async def detach(self, ws):
    pass  # leaving is not shell access

  async def write_text(self, text):
    self.calls.append(("write_text", text))

  async def write(self, data):
    self.calls.append(("write", data))

  async def clear_history(self):
    self.calls.append(("clear_history",))

  def reached_the_shell(self):
    return list(self.calls)


class FakeOwner:
  closed = False

  def __init__(self):
    self.sent = []

  async def send_str(self, text):
    self.sent.append(json.loads(text))


PIN = "123456"


@pytest.fixture
def real_support(monkeypatch):
  """The real handler and manager on the real routes, a live session, the PTY mocked, an owner present."""
  import time
  (support,), _ = _load("support_terminal")
  service = sys.modules["openpilot.selfdrive.carrot.server.services.support_terminal"]
  pty_double = FakePty()
  monkeypatch.setattr(service, "PTY_SESSION", pty_double)
  manager = service.manager
  owner = FakeOwner()
  session = service.SupportSession(id="s1", pin=PIN, note="", created_at=time.time(), expires_at=time.time() + 600,
                                   ttl_seconds=600, command_timeout_seconds=30, state="sharing")
  session.owner_sockets.add(owner)
  monkeypatch.setattr(manager, "_session", session)
  application = web.Application()
  support.register(application)
  application.pty = pty_double  # type: ignore[attr-defined]
  application.owner = owner  # type: ignore[attr-defined]
  application.session = session  # type: ignore[attr-defined]
  application.manager = manager  # type: ignore[attr-defined]
  application.service = service  # type: ignore[attr-defined]
  return application


async def _next(ws, kind, timeout=3.0):
  while True:
    msg = json.loads((await ws.receive(timeout=timeout)).data)
    if msg["type"] == kind:
      return msg


async def _settle():
  await asyncio.sleep(0.15)


@pytest.mark.asyncio
async def test_permission_revoked_between_the_handshake_and_the_pin_never_attaches_the_pty(real_support):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await client.ws_connect("/ws/support_terminal/s1")  # the handshake passes: the device allows it
    Params().put_bool(KEY, False)  # revoked on the device before the guest types the PIN
    await ws.send_str(json.dumps({"type": "auth", "pin": PIN}))
    msg = json.loads((await ws.receive(timeout=3.0)).data)
    assert msg["type"] == "error"
    assert (await ws.receive(timeout=3.0)).type == WSMsgType.CLOSE or ws.closed
    await _settle()
  assert real_support.pty.reached_the_shell() == []
  assert real_support.session.guest_sockets == set()


@pytest.mark.asyncio
async def test_on_the_pin_attaches_the_pty(real_support):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await client.ws_connect("/ws/support_terminal/s1")
    await ws.send_str(json.dumps({"type": "auth", "pin": PIN}))
    await _next(ws, "auth_ok")
    await _settle()
  assert real_support.pty.reached_the_shell() == [("attach",)]


@pytest.mark.asyncio
async def test_the_manager_refuses_the_guest_handshake_itself_while_off(real_support):
  """The tunnel's own guest app mounts manager.handle_guest_ws without the route's gate."""
  bare = web.Application()
  bare.router.add_get("/ws/support_terminal/{session_id}", real_support.manager.handle_guest_ws)
  async with TestClient(TestServer(bare)) as client:
    assert await _call(client, "ws", "/ws/support_terminal/s1", None) == 403
  assert real_support.pty.reached_the_shell() == []


async def _guest(client):
  ws = await client.ws_connect("/ws/support_terminal/s1")
  await ws.send_str(json.dumps({"type": "auth", "pin": PIN}))
  await _next(ws, "auth_ok")
  return ws


@pytest.mark.asyncio
async def test_a_command_approved_after_the_permission_is_revoked_never_reaches_the_shell(real_support):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await _guest(client)
    await ws.send_str(json.dumps({"type": "input", "data": "ls"}))
    await _next(ws, "command_waiting_approval")
    command_id = next(iter(real_support.session.pending_commands))
    Params().put_bool(KEY, False)
    result = await real_support.manager.approve_command(command_id)  # the real command path, not the route
    await _settle()
  assert result["ok"] is False
  assert real_support.pty.reached_the_shell() == [("attach",)]


@pytest.mark.asyncio
async def test_a_command_approved_while_on_reaches_the_shell(real_support):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await _guest(client)
    await ws.send_str(json.dumps({"type": "input", "data": "ls"}))
    await _next(ws, "command_waiting_approval")
    assert (await real_support.manager.approve_command(next(iter(real_support.session.pending_commands))))["ok"] is True
  assert ("write_text", "ls\r") in real_support.pty.reached_the_shell()


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [{"type": "input", "data": "ls"}, {"type": "control", "action": "ctrl_c"},
                                     {"type": "control", "action": "clear"}])
async def test_allow_all_commands_after_the_permission_is_revoked_never_reach_the_shell(real_support, message):
  real_support.session.permission_mode = "allow_all"
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await _guest(client)
    Params().put_bool(KEY, False)
    await ws.send_str(json.dumps(message))
    await _settle()
  assert real_support.pty.reached_the_shell() == [("attach",)]


@pytest.mark.asyncio
async def test_raw_keystrokes_after_the_permission_is_revoked_never_reach_the_shell(real_support):
  real_support.session.permission_mode = "allow_all"
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await _guest(client)
    await ws.send_str(json.dumps({"type": "raw", "data": "a"}))
    await _settle()
    assert ("write_text", "a") in real_support.pty.reached_the_shell()  # on: it gets through
    Params().put_bool(KEY, False)
    await ws.send_str(json.dumps({"type": "raw", "data": "rm -rf /"}))
    await _next(ws, "input_denied")
    await _settle()
  assert ("write_text", "rm -rf /") not in real_support.pty.reached_the_shell()


# --- the two local terminal sockets: permission revoked while a socket is already open

class FakeTmux:
  """Stands in for the tmux backend: records every call that would reach a shell."""

  def __init__(self):
    self.sent = []

  def ensure_session(self, session):
    return False

  def capture(self, session):
    return "screen"

  def send_line(self, session, line):
    self.sent.append(("send_line", line))

  def ctrl_c(self, session):
    self.sent.append(("ctrl_c",))

  def clear(self, session):
    self.sent.append(("clear",))


class LocalPty(FakePty):
  async def terminate(self):
    self.calls.append(("terminate",))

  async def resize(self, ws, rows, cols):
    self.calls.append(("resize", rows, cols))


def _terminal_globals(app):
  return next(r.handler for r in app.router.routes() if r.resource.canonical == "/ws/terminal").__globals__


@pytest.fixture
def backends(app, monkeypatch):
  terminal = _terminal_globals(app)
  tmux_double, pty_double = FakeTmux(), LocalPty()
  monkeypatch.setitem(terminal, "tmux", tmux_double)
  monkeypatch.setitem(terminal, "PTY_SESSION", pty_double)
  return tmux_double, pty_double


INPUTS = [
  ("/ws/terminal", {"type": "input", "data": "id"}),
  ("/ws/terminal", {"type": "control", "action": "ctrl_c"}),
  ("/ws/terminal", {"type": "control", "action": "clear"}),
  ("/ws/terminal_pty", {"type": "input", "data": "id"}),
  ("/ws/terminal_pty", {"type": "raw", "data": "id\r"}),
  ("/ws/terminal_pty", {"type": "control", "action": "ctrl_c"}),
  ("/ws/terminal_pty", {"type": "control", "action": "clear"}),
  ("/ws/terminal_pty", {"type": "control", "action": "detach"}),
]


def _reached(backends, path):
  tmux_double, pty_double = backends
  return list(tmux_double.sent) if path == "/ws/terminal" else [c for c in pty_double.calls if c[0] != "attach"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path,message", INPUTS)
async def test_input_on_an_open_local_terminal_reaches_the_backend_while_allowed(app, backends, path, message):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    ws = await client.ws_connect(path)
    await ws.send_str(json.dumps(message))
    await asyncio.sleep(0.3)
    await ws.close()
  assert _reached(backends, path), "with the toggle on, the input is forwarded"


@pytest.mark.asyncio
@pytest.mark.parametrize("path,message", INPUTS)
async def test_input_on_an_open_local_terminal_stops_when_the_permission_is_revoked(app, backends, path, message):
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    ws = await client.ws_connect(path)
    await asyncio.sleep(0.1)
    Params().put_bool(KEY, False)
    await ws.send_str(json.dumps(message))
    await asyncio.sleep(0.3)
    await ws.close()
  assert _reached(backends, path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/ws/terminal", "/ws/terminal_pty"])
async def test_an_idle_open_local_terminal_is_closed_when_the_permission_is_revoked(app, backends, path):
  """Output stops too, not only input: the socket is told and closed without the client sending anything."""
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    ws = await client.ws_connect(path)
    Params().put_bool(KEY, False)
    errors = []
    while True:
      msg = await ws.receive(timeout=3.0)
      if msg.type != WSMsgType.TEXT:
        break
      payload = json.loads(msg.data)
      if payload["type"] == "error":
        errors.append(payload.get("error_code"))
    assert errors == ["WEB_TERMINAL_OFF"]
    assert ws.closed


# --- no await between the last permission check and the attach

@pytest.mark.asyncio
async def test_permission_revoked_during_a_pty_reset_never_attaches(app, backends):
  _tmux, pty_double = backends
  started, release = asyncio.Event(), asyncio.Event()

  async def slow_terminate():
    started.set()
    await release.wait()
  pty_double.terminate = slow_terminate
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    ws = await client.ws_connect("/ws/terminal_pty?reset=1")
    await asyncio.wait_for(started.wait(), 3.0)
    Params().put_bool(KEY, False)  # while terminate() is still running
    release.set()
    codes = []
    while True:
      msg = await ws.receive(timeout=3.0)
      if msg.type != WSMsgType.TEXT:
        break
      codes.append(json.loads(msg.data).get("error_code"))
    assert "WEB_TERMINAL_OFF" in codes
  assert [c for c in pty_double.calls if c[0] == "attach"] == []


@pytest.mark.asyncio
async def test_permission_revoked_while_the_auth_ok_is_sent_never_attaches(real_support, monkeypatch):
  real_send = web.WebSocketResponse.send_str

  async def send_str(self, data, *args, **kwargs):
    if '"auth_ok"' in data:
      Params().put_bool(KEY, False)  # revoked on the device while auth_ok is on its way
      await asyncio.sleep(0)
    return await real_send(self, data, *args, **kwargs)
  monkeypatch.setattr(web.WebSocketResponse, "send_str", send_str)
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(real_support)) as client:
    ws = await client.ws_connect("/ws/support_terminal/s1")
    await ws.send_str(json.dumps({"type": "auth", "pin": PIN}))
    while (await ws.receive(timeout=3.0)).type == WSMsgType.TEXT:
      pass
    await _settle()
  assert real_support.pty.reached_the_shell() == []


@pytest.mark.asyncio
async def test_a_screen_captured_after_the_permission_is_revoked_is_never_sent(app, backends):
  tmux_double, _pty = backends
  Params().put_bool(KEY, True)

  def capture(session):
    Params().put_bool(KEY, False)  # revoked while tmux is being read
    return "secret screen"
  tmux_double.capture = capture
  async with TestClient(TestServer(app)) as client:
    ws = await client.ws_connect("/ws/terminal")
    texts = []
    while True:
      msg = await ws.receive(timeout=3.0)
      if msg.type != WSMsgType.TEXT:
        break
      texts.append(json.loads(msg.data))
  assert not [t for t in texts if t["type"] == "screen"]


# --- revoked during the upgrade itself: before prepare() returns

@pytest.fixture
def revoked_during_upgrade(monkeypatch):
  real_prepare = web.WebSocketResponse.prepare

  async def prepare(self, request):
    result = await real_prepare(self, request)
    Params().put_bool(KEY, False)  # the device switches it off before the handler gets the socket
    return result
  monkeypatch.setattr(web.WebSocketResponse, "prepare", prepare)


async def _drain(ws):
  while (await ws.receive(timeout=3.0)).type == WSMsgType.TEXT:
    pass


@pytest.mark.asyncio
async def test_a_tmux_socket_revoked_during_the_upgrade_never_creates_the_session(app, backends, revoked_during_upgrade):
  tmux_double, _pty = backends
  created = []
  tmux_double.ensure_session = lambda session: created.append(session) or False
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    await _drain(await client.ws_connect("/ws/terminal"))
  assert created == []


@pytest.mark.asyncio
async def test_a_pty_reset_revoked_during_the_upgrade_never_terminates_the_shell(app, backends, revoked_during_upgrade):
  _tmux, pty_double = backends
  Params().put_bool(KEY, True)
  async with TestClient(TestServer(app)) as client:
    await _drain(await client.ws_connect("/ws/terminal_pty?reset=1"))
  assert pty_double.calls == []
