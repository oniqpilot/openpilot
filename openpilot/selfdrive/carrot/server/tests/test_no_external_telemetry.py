"""ionpilot privacy contract: no built-in external sink, no remote shell."""
import ast
import asyncio
import importlib.util
import inspect
import io
import itertools
import json
import os
import re
import shlex
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
import requests
import zmq

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.carrot import carrot_man, optional_endpoints, upload_spool
from openpilot.selfdrive.carrot.server import app as web_app
from openpilot.selfdrive.carrot.server.features import setting_popular_values
from openpilot.selfdrive.carrot.server.features.dashcam import routes, upload, upload_jobs
from openpilot.selfdrive.carrot.server.services import popular_values, support_discord, vision_diag
from openpilot.system.manager import process_crash
from openpilot.system.manager.process_config import managed_processes

OPENPILOT = Path(__file__).resolve().parents[4]
ENV = (optional_endpoints.COLLECTOR_URL_ENV, optional_endpoints.COLLECTOR_TOKEN_ENV, optional_endpoints.WEBHOOK_URL_ENV, optional_endpoints.KMAP_URL_ENV)


@pytest.fixture(autouse=True)
def network(monkeypatch):
  """Record (and refuse) every outbound HTTP attempt; start with nothing configured."""
  calls = []

  def refuse(*args, **kwargs):
    calls.append((args, kwargs))
    raise OSError("network is forbidden in this test")

  async def refuse_async(_session, method, url, **kwargs):
    refuse(method, url, **kwargs)

  for name in ENV:
    monkeypatch.delenv(name, raising=False)
  # Legacy CarrotPilot overrides must no longer have any effect.
  for name in ("CARROT_WEB_UPLOAD_URL", "CARROT_DISCORD_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "CWEB_PUSH_REPORT_URL"):
    monkeypatch.setenv(name, "https://legacy.invalid/hook")
  monkeypatch.setattr(urllib.request, "urlopen", refuse)
  monkeypatch.setattr(requests.Session, "request", refuse)
  monkeypatch.setattr(aiohttp.ClientSession, "_request", refuse_async)
  return calls


# Exact non-network phrases that contain a forbidden word. Only the phrase is
# ignored, so anything else in the same file is still reported.
REPLAY_SCHEMA_LABEL = '"schemaBranch": "jominki354/web"'  # source branch name of generated replay schemas
SCAN_ALLOWLIST = {
  "selfdrive/carrot/server/features/dashcam/replay_semantics/services.v1.json": REPLAY_SCHEMA_LABEL,
  "selfdrive/carrot/server/features/dashcam/replay_semantics/field_units.v1.json": REPLAY_SCHEMA_LABEL,
  "selfdrive/carrot/web/js/shared/ui/effects.js": "(intentionally obfuscated)",  # confetti effect, local asset only
}


def test_runtime_sources_name_no_carrot_host_or_embedded_credential():
  forbidden = re.compile("|".join((
    r"jominki354", r"shind0\.synology", r"synology\.me", r"tmux\.carrotpilot", r"discord(?:app)?\.com/api/webhooks",
    r"obfuscat", r"CF-Access-Client", r"_URL_BYTES", r"man\.carrotpilot", r"ajou[a]tom", r"siony[u]el", r"kathar[0]s",
  )), re.IGNORECASE)
  findings = []
  for root in (OPENPILOT / "selfdrive" / "carrot", OPENPILOT / "system"):
    for path in root.rglob("*"):
      if path.suffix.lower() not in {".py", ".js", ".mjs", ".sh", ".json", ".html", ".h", ".cc"} or not path.is_file():
        continue
      parts = set(path.relative_to(root).parts[:-1])
      if parts & {"tests", "test", "node_modules", ".vendor", "__pycache__"} or path.name.startswith("test_"):
        continue
      name = path.relative_to(OPENPILOT).as_posix()
      text = path.read_text(encoding="utf-8", errors="ignore")
      if name in SCAN_ALLOWLIST:
        text = text.replace(SCAN_ALLOWLIST[name], "")
      match = forbidden.search(text)
      if match:
        findings.append(f"{name}: {match.group(0)}")
  assert findings == []


def test_removed_senders_are_neither_managed_nor_importable():
  assert "cweb_push" not in managed_processes
  for module in ("openpilot.selfdrive.carrot.cweb_push", "openpilot.selfdrive.carrot.server.services.heartbeat"):
    assert importlib.util.find_spec(module) is None
  assert not hasattr(process_crash, "upload_report")


def test_web_server_startup_registers_no_telemetry_task(monkeypatch, network):
  async def idle(*_args):
    await asyncio.sleep(3600)

  for name in ("git_status_loop", "auto_update_loop", "_malloc_trim_loop", "_warm_settings_cache"):
    monkeypatch.setattr(web_app, name, idle)
  monkeypatch.setattr(web_app, "start_precompress", lambda _path: None)

  async def run():
    app = {}
    await web_app.on_startup(app)
    tasks = {key for key, value in app.items() if isinstance(value, asyncio.Task)}
    await asyncio.sleep(0.05)
    await web_app.on_cleanup(app)
    return tasks

  assert asyncio.run(run()) == {"git_status_task", "auto_update_task", "malloc_trim_task", "settings_warm_task"}
  assert network == []


def test_popular_values_api_is_an_empty_local_result(network):
  async def run():
    request = SimpleNamespace(app={"http": object()}, query={"name": "AutoBlinkerControl"})
    return [json.loads((await handler(request)).text) for handler in (
      setting_popular_values.api_setting_popular_values,
      setting_popular_values.api_setting_popular_value_detail,
      setting_popular_values.api_setting_popular_values_refresh,
    )]

  listing, detail, refresh = asyncio.run(run())
  assert listing["ok"] and listing["source"] == "disabled" and listing["popular_values"] == {}
  assert detail["detail"] == {"top_values": []}
  assert refresh["ok"] and refresh["uploaded"] is False
  assert popular_values.get_popular_value_detail("x") == {"top_values": []}
  assert network == []


@pytest.mark.parametrize("handler", ["api_dashcam_upload", "api_dashcam_upload_start", "api_dashcam_upload_test"])
def test_dashcam_upload_reports_not_configured(handler, network):
  response = asyncio.run(getattr(routes, handler)(SimpleNamespace()))
  assert response.status == 503
  assert json.loads(response.text) == {"ok": False, "error": optional_endpoints.UPLOAD_NOT_CONFIGURED}
  with pytest.raises(RuntimeError, match=optional_endpoints.COLLECTOR_URL_ENV):
    asyncio.run(upload_jobs.run_upload_segments(["route--0"]))
  assert network == []


def test_user_triggered_notifications_are_disabled_by_default(network):
  async def run():
    return (
      await upload.send_discord_webhook(upload.discord_webhook_url(), {}),
      await support_discord.send_support_webhook(None, {"url": "https://tunnel.invalid", "pin": "1234"}),
      await vision_diag.upload_diagnostic_bundle_to_discord(bundle_text="diagnostic"),
    )

  for result in asyncio.run(run()):
    assert result["configured"] is False and result["ok"] is False
  assert network == []


def test_process_crash_report_stays_on_device(tmp_path, network):
  collector = process_crash.CrashCollector(root=tmp_path, address=str(tmp_path / "s"), capture=lambda _: "trace",
                                           payload=lambda _: {"tmux_why": "process_crash"})
  collector.record({"id": "1-2-3", "name": "worker", "pid": 2, "exitcode": 1})
  assert (tmp_path / "1-2-3.txt").exists()
  assert network == []


SNAPSHOT_SERIAL = itertools.count(1)
WRITE_SERIAL = itertools.count(1)


class InboxValues(dict):
  """Fake param store that, like the real one, gives every inbox write a new identity."""

  def __setitem__(self, key, value):
    super().__setitem__(key, value)
    if key == "CarrotException" and value:
      super().__setitem__("_inbox_write", str(next(WRITE_SERIAL)))

  def update(self, *args, **kwargs):
    for key, value in dict(*args, **kwargs).items():
      self[key] = value


def inbox_values(params):
  values = InboxValues()
  if isinstance(params, InboxValues):
    dict.update(values, params)  # a restart keeps the very same writes
  else:
    values.update(params or {})
  return values
MEDIA_ROOT = []


@pytest.fixture(autouse=True)
def media_root(tmp_path_factory):
  MEDIA_ROOT.append(tmp_path_factory.mktemp("media"))
  yield
  MEDIA_ROOT.pop()


class Stop(BaseException):
  """Leaves carrot_cmd_zmq's endless loop without being caught by it."""


def run_command_loop(monkeypatch, script, *, params=None, onroad=True, sub_master=None, step=120.0,
                     capture_fails=False, online=True, media=None):
  """Drive the real tcp:7710 / diagnostics loop. script: None = idle poll, bytes = request, callable(state) = event."""
  state = SimpleNamespace(replies=[], bound=[], shell=[], posted=[], now=1000.0, values=inbox_values(params), writes=[], onroad=onroad,
                          capture_fails=capture_fails, written_after_read=[], sent=[], sent_paths=[], captured_paths=[])
  media = media or Path(tempfile.mkdtemp(dir=MEDIA_ROOT[-1]))
  state.media, state.shared_log, state.spool = media, media / "tmux.log", media / "spool"
  pending = list(script)

  class Socket:
    def bind(self, address):
      state.bound.append(address)

    def recv(self, _flags=0):
      return pending.pop(0)

    def send(self, data):
      state.replies.append(json.loads(data))

    def close(self):
      pass

  sock = Socket()

  class Poller:
    def register(self, *_args):
      pass

    def poll(self, _timeout):
      while pending and callable(pending[0]):
        pending.pop(0)(state)
      if not pending:
        raise Stop
      state.now += step  # the default is well past every former upload delay and the capture cooldown
      if pending[0] is None:
        pending.pop(0)
        return []
      return [(sock, zmq.POLLIN)]

  class Params:
    def get_bool(self, key):
      return state.onroad if key == "IsOnroad" else bool(state.values.get(key))

    def get(self, key):
      return state.values.get(key)

    def put(self, key, value):
      state.writes.append((key, value))
      state.values[key] = value

    put_bool = put

  class SubMaster:
    updated = {"carState": False, "radarState": False}
    alive = {"carState": False, "radarState": False}

    def __init__(self, _services):
      pass

    def update(self, _timeout):
      pass

    def __getitem__(self, _key):
      return None

  def shell(command, **_kwargs):
    state.shell.append(command)
    if "tmux capture-pane" in command:
      if state.capture_fails:
        raise OSError("tmux is not available")
      target = Path(shlex.split(command)[-1])
      state.captured_paths.append(target)
      target.write_text(f"snapshot {next(SNAPSHOT_SERIAL)}")
    return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

  def post(url, _headers, _payload, path, *_args, **_kwargs):
    state.posted.append(url)
    state.sent.append(Path(path).read_text())
    state.sent_paths.append(Path(path))
    return SimpleNamespace(ok=True, status_code=200)

  monkeypatch.setattr(carrot_man.zmq, "Context", lambda: SimpleNamespace(socket=lambda _kind: sock))
  monkeypatch.setattr(carrot_man.zmq, "Poller", Poller)
  monkeypatch.setattr(carrot_man.messaging, "SubMaster", sub_master or SubMaster)
  monkeypatch.setattr(carrot_man, "Params", Params)
  monkeypatch.setattr(carrot_man, "time", SimpleNamespace(monotonic=lambda: state.now, sleep=lambda _s: None))
  monkeypatch.setattr(carrot_man.subprocess, "run", shell)
  monkeypatch.setattr(carrot_man, "append_report", lambda _path: None)
  monkeypatch.setattr(carrot_man, "create_web_upload_session_sync", lambda base, *_args: state.posted.append(base) or "session")
  monkeypatch.setattr(carrot_man, "post_tmux_web", post)
  monkeypatch.setattr(carrot_man, "CARROT_TMUX_LOG_PATH", str(state.shared_log))
  monkeypatch.setattr(upload_spool, "SPOOL_DIR", str(state.spool))

  # The real, file-based pair is tested against real Params.
  def read_with_token(_params, key):
    value = state.values.get(key)
    token = state.values["_inbox_write"] if value else None
    if value and state.written_after_read:
      state.values[key] = state.written_after_read.pop()  # another process writes right after this read
    return value, token

  def clear_if_unchanged(params, key, token):
    if not state.values.get(key) or state.values["_inbox_write"] != token:
      return False
    params.put(key, "")
    return True

  monkeypatch.setattr(carrot_man, "read_param_with_token", read_with_token)
  monkeypatch.setattr(carrot_man, "clear_param_if_unchanged", clear_if_unchanged)

  man = object.__new__(carrot_man.CarrotMan)
  man.params = Params()
  network_type = log.DeviceState.NetworkType.wifi if online else log.DeviceState.NetworkType.none
  state.device = SimpleNamespace(networkType=network_type)
  man.sm = {"deviceState": state.device}
  man._tmux_upload_payload = lambda reason: {"tmux_why": reason}
  with pytest.raises(Stop):
    man.carrot_cmd_zmq()
  assert len(state.bound) == 1, "the loop crashed and rebound its socket"
  return state


@pytest.mark.parametrize("collector", ["", "https://collector.invalid"])
def test_a_drive_uploads_nothing(monkeypatch, network, collector):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, collector)
  state = run_command_loop(monkeypatch, [None] * 20)
  assert state.shell == [] and state.posted == [] and network == []


@pytest.mark.parametrize("reason", [r for r in carrot_man.CARROT_EXCEPTION_TMUX_REASONS if r not in ("tmux_send", "can_error")])
@pytest.mark.parametrize("collector", ["", "https://collector.invalid"])
def test_automatic_errors_are_captured_locally_only(monkeypatch, network, reason, collector):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, collector)
  state = run_command_loop(monkeypatch, [None] * 3, params={"CarrotException": reason})
  assert any("tmux capture-pane" in command for command in state.shell)
  assert state.values["CarrotException"] == ""
  assert bool(state.values.get("CarrotExceptionSent")) is (reason == "exception")
  assert state.posted == [] and network == []


def can_sub_master():
  car_state = SimpleNamespace(canTimeout=True, canValid=False)
  radar_state = SimpleNamespace(radarErrors=SimpleNamespace(canError=False))

  class CanSubMaster:
    updated = {"carState": True, "radarState": True}
    alive = {"carState": True, "radarState": True}

    def __init__(self, _services):
      pass

    def update(self, _timeout):
      pass

    def __getitem__(self, key):
      return car_state if key == "carState" else radar_state

  return CanSubMaster


def captures(state):
  return sum("tmux capture-pane" in command for command in state.shell)


def queued(reason):
  return lambda state: state.values.update(CarrotException=reason)


def offroad(state):
  state.onroad = False


def test_observed_can_error_is_captured_locally_only(monkeypatch, network):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  carrot_man.reset_carrot_exception_tmux_send_queue()
  state = run_command_loop(monkeypatch, [None] * 5, params={"CarName": "HYUNDAI"}, sub_master=can_sub_master())
  assert any("tmux capture-pane" in command for command in state.shell)
  assert ("CarrotException", "can_error") in state.writes
  assert state.values["CarrotException"] == ""
  assert state.posted == [] and network == []


def test_requested_tmux_send_without_collector_stays_local(monkeypatch, network):
  state = run_command_loop(monkeypatch, [None, None, json.dumps({"tmux_send": True}).encode()],
                           params={"CarrotException": "tmux_send"})
  assert state.values["CarrotException"] == ""
  assert state.replies == [{"tmux_send": True, "result": "failed", "web_ok": False, "local_ok": True,
                            "error": optional_endpoints.UPLOAD_NOT_CONFIGURED}]
  assert state.posted == [] and network == []


def test_requested_tmux_send_uses_only_the_configured_collector(monkeypatch, network):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  state = run_command_loop(monkeypatch, [None, None], params={"CarrotException": "tmux_send"})
  assert state.posted == ["https://collector.invalid", "https://collector.invalid/api/v1/tmux/upload"]
  assert state.values["CarrotException"] == ""
  assert spooled(state) == [] and state.sent_paths[-1].parent == state.spool
  assert network == []


@pytest.mark.parametrize("message", [{"echo_cmd": "touch {marker}"}, ["echo_cmd"], "echo_cmd", None, {}])
def test_port_7710_never_executes_a_command(monkeypatch, tmp_path, network, message):
  marker = tmp_path / "pwned"
  raw = json.dumps(message).replace("{marker}", str(marker)).encode()
  state = run_command_loop(monkeypatch, [raw, raw])
  assert state.shell == [] and not marker.exists()
  assert state.replies == [{"result": "failed", "error": "unsupported command"}] * 2
  assert network == []


def test_broadcast_thread_start_writes_toggle_values_locally(monkeypatch, network):
  saved = {}

  class Saved(io.StringIO):
    def __init__(self, path):
      super().__init__()
      self.path = path

    def close(self):
      saved[self.path] = self.getvalue()
      super().close()

  class FakeParams:
    def all_keys(self):
      return [b"IsMetric"]

    def get_type(self, _key):
      return carrot_man.ParamKeyType.BOOL

    def get_default_value(self, _key):
      return False

    def get(self, _key, **_kwargs):
      return True

  monkeypatch.setattr(carrot_man, "open", lambda path, *_args, **_kwargs: Saved(path), raising=False)
  monkeypatch.setattr(carrot_man.socket, "socket", lambda *_args: SimpleNamespace(setsockopt=lambda *_a: None))
  man = object.__new__(carrot_man.CarrotMan)
  man.params = FakeParams()
  man.is_running = False
  man.broadcast_version_info()
  assert json.loads(saved["/data/toggle_values.json"]) == {"IsMetric": "True"}
  assert network == []


def test_can_error_is_captured_while_another_kind_is_cooling_down(monkeypatch, network):
  carrot_man.reset_carrot_exception_tmux_send_queue()
  # SPI error, then a CAN error 5 s into the drive, then ignition off: all within one cooldown window.
  state = run_command_loop(monkeypatch, [None] * 10 + [offroad, None, None], step=1.0, sub_master=can_sub_master(),
                           params={"CarName": "HYUNDAI", "CarrotException": "spi_error"})
  assert ("CarrotException", "can_error") in state.writes
  assert captures(state) == 2
  assert state.values["CarrotException"] == ""


def recover(state):
  state.capture_fails = False


def later(seconds):
  def advance(state):
    state.now += seconds  # the loop reads the clock before polling, so this is seen from the next poll on

  return advance


def snapshot(seen):
  return lambda state: seen.append((captures(state), state.values["CarrotException"]))


def test_second_fault_within_cooldown_waits_without_blocking_other_kinds(monkeypatch, network):
  seen = []
  run_command_loop(monkeypatch, [None, queued("spi_error"), None, snapshot(seen),
                                 queued("egpu_error"), None, snapshot(seen),
                                 later(120), None, None, snapshot(seen), None, snapshot(seen)],
                   step=1.0, params={"CarrotException": "spi_error"})
  assert seen == [(1, ""), (2, ""), (3, ""), (3, "")]


@pytest.mark.parametrize("failed", ["can_error", "spi_error"])
def test_user_request_does_not_wait_on_another_kinds_retry(monkeypatch, network, failed):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  seen = []
  events = [offroad] if failed == "can_error" else []
  state = run_command_loop(monkeypatch, [None, *events, None, recover, queued("tmux_send"), None, snapshot(seen),
                                         later(120), None, None, snapshot(seen)],
                           step=1.0, capture_fails=True, params={"CarrotException": failed})
  assert state.posted == ["https://collector.invalid", "https://collector.invalid/api/v1/tmux/upload"]
  # A canceled CAN capture is never retried; any other failed kind still is.
  assert seen == [(2, ""), (2 if failed == "can_error" else 3, "")]


def test_failed_capture_is_retried_after_its_delay_and_frees_the_slot(monkeypatch, network):
  seen = []
  run_command_loop(monkeypatch, [None, snapshot(seen), recover, None, snapshot(seen), later(120), None, None, snapshot(seen)],
                   step=1.0, capture_fails=True, params={"CarrotException": "log"})
  assert seen == [(1, ""), (1, ""), (2, "")]


def test_user_request_is_not_subject_to_the_cooldown(monkeypatch, network):
  state = run_command_loop(monkeypatch, [None, queued("tmux_send"), None], step=1.0, params={"CarrotException": "tmux_send"})
  assert captures(state) == 2 and state.posted == []


@pytest.mark.parametrize("meanwhile", ["log", "tmux_send"])
def test_finishing_a_user_upload_keeps_a_request_queued_meanwhile(monkeypatch, network, meanwhile):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  real_send = carrot_man.CarrotMan.send_tmux_web

  arrivals = [meanwhile]

  def send_while_another_request_arrives(self, reason, path):
    response = real_send(self, reason, path)
    if arrivals:
      self.params.put("CarrotException", arrivals.pop())
    return response

  monkeypatch.setattr(carrot_man.CarrotMan, "send_tmux_web", send_while_another_request_arrives)
  state = run_command_loop(monkeypatch, [None] * 3, params={"CarrotException": "tmux_send"})
  assert captures(state) == 2
  assert state.values["CarrotException"] == ""
  upload = ["https://collector.invalid", "https://collector.invalid/api/v1/tmux/upload"]
  assert state.posted == upload * (2 if meanwhile == "tmux_send" else 1)


def failing_navi_handler(_state):
  def broken():
    raise ValueError("bad navigation packet")

  object.__new__(carrot_man.CarrotMan)._safe_dispatch_handler("route", broken)


def test_internal_error_producer_never_uploads_even_with_a_collector(monkeypatch, network):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  carrot_man.reset_carrot_exception_tmux_send_queue()
  state = run_command_loop(monkeypatch, [failing_navi_handler, None, None, None])
  assert ("CarrotException", carrot_man.CARROT_ERROR_REASON) in state.writes
  assert captures(state) == 1
  assert state.values["CarrotException"] == ""
  assert state.posted == [] and network == []


def test_no_internal_caller_can_queue_a_user_request():
  tree = ast.parse(Path(carrot_man.__file__).read_text(encoding="utf-8"))
  calls = [node for node in ast.walk(tree)
           if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "queue_carrot_exception_tmux_send"]
  assert len(calls) >= 9
  for call in calls:
    reasons = call.args[1:] + [keyword.value for keyword in call.keywords if keyword.arg == "reason"]
    assert all(isinstance(reason, ast.Constant) and reason.value != "tmux_send" for reason in reasons), call.lineno
  default = inspect.signature(carrot_man.queue_carrot_exception_tmux_send).parameters["reason"].default
  assert default != "tmux_send" and default in carrot_man.CARROT_EXCEPTION_TMUX_REASONS


UPLOAD = ["https://collector.invalid", "https://collector.invalid/api/v1/tmux/upload"]


def test_request_written_between_read_and_clear_is_not_erased(monkeypatch, network):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  seen = []
  state = run_command_loop(monkeypatch, [lambda s: s.written_after_read.append("tmux_send"), None, snapshot(seen), None, None],
                           step=1.0, params={"CarrotException": "spi_error"})
  assert seen == [(1, "tmux_send")]
  assert captures(state) == 2 and state.posted == UPLOAD
  assert state.values["CarrotException"] == ""


def inbox(params):
  return carrot_man.read_param_with_token(params, "CarrotException")


def test_every_write_has_its_own_token_even_with_the_same_value(tmp_path):
  params = Params(str(tmp_path))
  assert inbox(params) == (None, None)
  params.put("CarrotException", "tmux_send")
  value, first = inbox(params)
  assert value == "tmux_send" and inbox(params) == (value, first)
  params.put("CarrotException", "tmux_send")
  second = inbox(params)[1]
  assert second != first
  assert not carrot_man.clear_param_if_unchanged(params, "CarrotException", first)
  assert params.get("CarrotException") == "tmux_send"
  assert carrot_man.clear_param_if_unchanged(params, "CarrotException", second)
  assert not params.get("CarrotException")


def test_token_changes_with_either_the_file_or_its_mtime(tmp_path):
  first, second = tmp_path / "first", tmp_path / "second"
  for path in (first, second):
    path.write_text("tmux_send")
    os.utime(path, ns=(1_000, 1_000))
  token = carrot_man.param_token(str(first))
  assert carrot_man.param_token(str(second)) != token  # another file, same mtime
  os.utime(first, ns=(2_000, 2_000))
  assert carrot_man.param_token(str(first)) != token  # a reused inode, written later


def test_clear_param_if_unchanged_holds_off_other_writers(monkeypatch, tmp_path):
  params = Params(str(tmp_path))
  params.put("CarrotException", "spi_error")
  token = inbox(params)[1]
  writer = threading.Thread(target=lambda: Params(str(tmp_path)).put("CarrotException", "tmux_send"))
  blocked = []
  real_token = carrot_man.param_token

  def write_during_compare(path):
    current = real_token(path)
    writer.start()
    writer.join(0.3)
    blocked.append(writer.is_alive())
    return current

  monkeypatch.setattr(carrot_man, "param_token", write_during_compare)
  assert carrot_man.clear_param_if_unchanged(params, "CarrotException", token)
  writer.join(5)
  assert blocked == [True] and not writer.is_alive()
  assert params.get("CarrotException") == "tmux_send"


def test_clear_param_if_unchanged_works_with_a_read_only_lock_file(tmp_path):
  params = Params(str(tmp_path))
  params.put("CarrotException", "spi_error")
  lock = Path(params.get_param_path()).parent / ".lock"
  lock.chmod(0o444)
  assert carrot_man.clear_param_if_unchanged(params, "CarrotException", inbox(params)[1])
  assert not params.get("CarrotException")


def reconnect(state):
  state.device.networkType = log.DeviceState.NetworkType.wifi


def spooled(state):
  return sorted(path.name for path in state.spool.glob("*"))


@pytest.fixture
def collector_set(monkeypatch):
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")


def test_request_stays_in_the_inbox_until_it_can_be_spooled(monkeypatch, tmp_path, network, collector_set):
  (tmp_path / "spool").write_text("not a directory")
  seen = []

  def space_freed(state):
    seen.append((state.values["CarrotException"], captures(state), list(state.posted)))
    state.spool.unlink()

  state = run_command_loop(monkeypatch, [None, None, space_freed, None, None, None], media=tmp_path,
                           params={"CarrotException": "tmux_send"})
  assert seen == [("tmux_send", 0, [])]
  assert captures(state) == 1 and state.posted == UPLOAD
  assert state.values["CarrotException"] == "" and spooled(state) == []


def test_unwritable_spool_is_not_retried_on_every_poll(monkeypatch, network, collector_set):
  attempts = []
  monkeypatch.setattr(upload_spool, "create_request", lambda *_args: attempts.append(1))
  state = run_command_loop(monkeypatch, [None] * 100, step=0.1, params={"CarrotException": "tmux_send"})
  assert 2 <= len(attempts) <= 3  # 10 s of polls
  assert state.values["CarrotException"] == "tmux_send"


def test_failed_rename_admits_nothing(monkeypatch, tmp_path):
  monkeypatch.setattr(upload_spool, "SPOOL_DIR", str(tmp_path))

  def full(*_args):
    raise OSError(28, "No space left on device")

  monkeypatch.setattr(upload_spool.os, "replace", full)
  assert upload_spool.create_request("https://collector.invalid") is None
  assert list(tmp_path.iterdir()) == []


def test_empty_capture_leaves_the_request_waiting(monkeypatch, tmp_path):
  monkeypatch.setattr(upload_spool, "SPOOL_DIR", str(tmp_path))
  request = upload_spool.create_request("https://collector.invalid")

  def empty(path):
    Path(path).write_text("")
    return True

  assert not upload_spool.capture_into(request, empty)
  assert upload_spool.pending_requests("https://collector.invalid") == [request] and not upload_spool.is_captured(request)
  assert list(tmp_path.iterdir()) == [Path(request)]


def test_local_spi_capture_is_never_what_gets_uploaded(monkeypatch, tmp_path, network, collector_set):
  state = run_command_loop(monkeypatch, [None, queued("spi_error"), None, None, reconnect, None, None],
                           online=False, media=tmp_path, params={"CarrotException": "tmux_send"})
  user_capture, spi_capture = state.captured_paths
  assert user_capture.parent == state.spool and spi_capture == state.shared_log
  assert state.posted == UPLOAD and state.sent_paths[0].parent == state.spool
  assert state.sent[0] != state.shared_log.read_text()


def test_nothing_is_captured_or_sent_again_after_the_collector_accepted(monkeypatch, tmp_path, network, collector_set):
  first = run_command_loop(monkeypatch, [None] * 2, media=tmp_path, params={"CarrotException": "tmux_send"})
  assert first.posted == UPLOAD and spooled(first) == []
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=first.values)
  assert captures(after) == 0 and after.posted == []


def test_crash_before_the_sent_request_is_removed_resends_the_same_snapshot(monkeypatch, tmp_path, network, collector_set):
  def crash(_path):
    raise Stop

  with monkeypatch.context() as patch:
    patch.setattr(upload_spool, "remove_request", crash)
    before = run_command_loop(monkeypatch, [None] * 2, media=tmp_path, params={"CarrotException": "tmux_send"})
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=before.values)
  assert captures(after) == 0 and after.sent == before.sent and spooled(after) == []


@pytest.mark.parametrize("sent_before_restart", [0, 1])
def test_two_offline_requests_each_upload_their_own_snapshot_across_a_restart(monkeypatch, tmp_path, network,
                                                                             collector_set, sent_before_restart):
  script = [None, queued("tmux_send"), None, None]
  if sent_before_restart:
    script += [reconnect, None]  # stop right after the first upload
  before = run_command_loop(monkeypatch, script, online=False, step=1.0, media=tmp_path,
                            params={"CarrotException": "tmux_send"})
  assert captures(before) == 2 and len(before.sent) == sent_before_restart
  assert len(spooled(before)) == 2 - sent_before_restart

  after = run_command_loop(monkeypatch, [None] * 4, media=tmp_path, params=before.values)
  sent = before.sent + after.sent
  assert captures(after) == 0 and len(sent) == 2 and len(set(sent)) == 2
  assert sent == sorted(sent, key=lambda text: int(text.split()[1])) and spooled(after) == []


def test_request_admitted_before_capture_is_captured_after_a_restart(monkeypatch, tmp_path, network, collector_set):
  before = run_command_loop(monkeypatch, [None] * 2, media=tmp_path, capture_fails=True,
                            params={"CarrotException": "tmux_send"})
  assert before.posted == [] and before.values["CarrotException"] == "" and len(spooled(before)) == 1
  (before.spool / (spooled(before)[0] + ".tmp")).write_text("half written")
  (before.spool / "notes.log").write_text("not a request")
  (before.shared_log).write_text("an unrelated local capture")
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=before.values)
  assert captures(after) == 1 and after.posted == UPLOAD and after.sent[0].startswith("snapshot ")
  assert spooled(after) == []


def test_restart_without_a_collector_preserves_pending_uploads_until_restored(monkeypatch, tmp_path, network, collector_set):
  before = run_command_loop(monkeypatch, [None] * 2, online=False, media=tmp_path, params={"CarrotException": "tmux_send"})
  pending, = spooled(before)
  payload = (before.spool / pending).read_text()
  monkeypatch.delenv(optional_endpoints.COLLECTOR_URL_ENV)
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=before.values)
  assert after.posted == [] and network == []
  assert spooled(after) == [pending]
  assert (after.spool / pending).read_text() == payload

  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://collector.invalid")
  restored = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=after.values)
  assert restored.posted == UPLOAD and restored.sent == [payload]
  assert captures(restored) == 0 and spooled(restored) == []


def test_port_7710_tmux_send_uploads_a_private_capture(monkeypatch, tmp_path, network, collector_set):
  state = run_command_loop(monkeypatch, [json.dumps({"tmux_send": True}).encode()], media=tmp_path)
  assert state.posted == UPLOAD and state.replies[0]["web_ok"]
  private = state.sent_paths[0]
  assert private != state.shared_log and private.parent != state.spool and not private.exists()
  assert state.shared_log.read_text() == state.sent[0]


def test_crash_between_storing_a_request_and_clearing_the_inbox_uploads_once(monkeypatch, tmp_path, network, collector_set):
  def crash(_self, _value):
    raise Stop

  with monkeypatch.context() as patch:
    patch.setattr(carrot_man.CarrotMan, "_release_carrot_exception", crash)
    before = run_command_loop(monkeypatch, [None], media=tmp_path, params={"CarrotException": "tmux_send"})
  assert before.values["CarrotException"] == "tmux_send" and len(spooled(before)) == 1
  after = run_command_loop(monkeypatch, [None] * 4, media=tmp_path, params=before.values)
  assert captures(after) == 1 and after.posted == UPLOAD
  assert after.values["CarrotException"] == "" and spooled(after) == []


def test_crash_leftover_is_still_reused_when_a_7710_message_arrives_first(monkeypatch, tmp_path, network, collector_set):
  def crash(_self, _value):
    raise Stop

  with monkeypatch.context() as patch:
    patch.setattr(carrot_man.CarrotMan, "_release_carrot_exception", crash)
    before = run_command_loop(monkeypatch, [None], media=tmp_path, params={"CarrotException": "tmux_send"})
  after = run_command_loop(monkeypatch, [b"{}", None, None], media=tmp_path, params=before.values)
  assert captures(after) == 1 and after.posted == UPLOAD and spooled(after) == []


def test_new_press_gets_its_own_request_while_an_older_one_awaits_capture(monkeypatch, tmp_path, network, collector_set):
  seen = []

  def look(state):
    seen.append((captures(state), len(state.posted), len(spooled(state))))

  state = run_command_loop(monkeypatch, [None, recover, queued("tmux_send"), None, look, later(120), None, None],
                           step=1.0, media=tmp_path, capture_fails=True, params={"CarrotException": "tmux_send"})
  assert seen == [(2, 2, 1)]  # the new one was captured and sent at once; the older one still waits
  assert captures(state) == 3 and state.posted == UPLOAD * 2 and spooled(state) == []


def test_press_made_while_stopped_is_distinct_from_an_older_waiting_request(monkeypatch, tmp_path, network, collector_set):
  before = run_command_loop(monkeypatch, [None] * 2, media=tmp_path, capture_fails=True,
                            params={"CarrotException": "tmux_send"})
  assert len(spooled(before)) == 1 and before.values["CarrotException"] == ""
  before.values["CarrotException"] = "tmux_send"
  after = run_command_loop(monkeypatch, [None] * 4, media=tmp_path, params=before.values)
  assert captures(after) == 2 and after.posted == UPLOAD * 2 and spooled(after) == []


def test_same_value_written_between_read_and_clear_is_a_second_request(monkeypatch, tmp_path, network, collector_set):
  state = run_command_loop(monkeypatch, [lambda s: s.written_after_read.append("tmux_send"), None, None, None],
                           step=1.0, media=tmp_path, params={"CarrotException": "tmux_send"})
  assert captures(state) == 2 and state.posted == UPLOAD * 2
  assert state.values["CarrotException"] == "" and spooled(state) == []


@pytest.mark.parametrize("rename_works", [True, False])
def test_accepted_request_that_cannot_be_unlinked_does_not_block_the_next(monkeypatch, tmp_path, network, collector_set,
                                                                         rename_works):
  before = run_command_loop(monkeypatch, [None, queued("tmux_send"), None], online=False, step=1.0, media=tmp_path,
                            params={"CarrotException": "tmux_send"})
  stuck = str(before.spool / spooled(before)[0].rsplit(".", 1)[0])
  real_unlink = upload_spool._unlink
  monkeypatch.setattr(upload_spool, "_unlink", lambda path: False if path.startswith(stuck) else real_unlink(path))
  if not rename_works:
    real_rename = upload_spool._rename
    monkeypatch.setattr(upload_spool, "_rename", lambda path, target: not target.endswith(".done") and real_rename(path, target))

  after = run_command_loop(monkeypatch, [None] * 5, step=1.0, media=tmp_path, params=before.values)
  assert after.posted == UPLOAD * 2 and len(set(after.sent)) == 2
  assert [name.rsplit(".", 1)[-1] for name in spooled(after)] == ["done" if rename_works else "pub"]

  monkeypatch.setattr(upload_spool, "_unlink", real_unlink)
  restarted = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=after.values)
  # Only if it could not even be renamed is the accepted snapshot sent once more.
  assert restarted.sent == ([] if rename_works else after.sent[:1]) and spooled(restarted) == []


@pytest.mark.parametrize("removable", [True, False])
def test_requests_for_one_collector_never_go_to_another(monkeypatch, tmp_path, network, collector_set, removable):
  def break_capture(state):
    state.capture_fails = True

  before = run_command_loop(monkeypatch, [None, break_capture, queued("tmux_send"), None], online=False, step=1.0,
                            media=tmp_path, params={"CarrotException": "tmux_send"})
  assert sorted(upload_spool.is_captured(str(before.spool / name)) for name in spooled(before)) == [False, True]

  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, "https://other.invalid")
  if not removable:
    monkeypatch.setattr(upload_spool, "remove_request", lambda _path: False)
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=before.values)
  assert captures(after) == 0 and after.posted == []
  assert len(spooled(after)) == (0 if removable else 2)

  if removable:
    fresh = run_command_loop(monkeypatch, [None] * 2, media=tmp_path, params={"CarrotException": "tmux_send"})
    assert fresh.posted == ["https://other.invalid", "https://other.invalid/api/v1/tmux/upload"]


def test_user_upload_capture_is_also_saved_locally(monkeypatch, tmp_path, network, collector_set):
  state = run_command_loop(monkeypatch, [None, queued("tmux_send"), None], step=1.0, media=tmp_path,
                           params={"CarrotException": "spi_error"})
  spi_capture, user_capture = state.captured_paths
  assert spi_capture == state.shared_log and user_capture.parent == state.spool
  assert state.sent_paths[0].parent == state.spool
  assert state.shared_log.read_text() == state.sent[0]
  assert list(state.media.glob(".publish-*")) == []


def test_port_7710_reports_when_the_local_copy_cannot_be_saved(monkeypatch, network, collector_set):
  monkeypatch.setattr(upload_spool, "publish_copy", lambda *_args: False)
  state = run_command_loop(monkeypatch, [json.dumps({"tmux_send": True}).encode()])
  assert state.replies[0]["local_ok"] is False and state.replies[0]["web_ok"] is True


def block_publication(state):
  state.shared_log.mkdir()  # os.replace cannot put a file over a directory


def allow_publication(state):
  state.shared_log.rmdir()


def suffixes(state):
  return [name.rsplit(".", 1)[-1] for name in spooled(state)]


def test_failed_local_publish_is_retried_without_delaying_or_repeating_the_upload(monkeypatch, tmp_path, network,
                                                                                collector_set):
  seen = []

  def look(state):
    seen.append((len(state.posted), suffixes(state)))

  state = run_command_loop(monkeypatch, [block_publication, None, None, None, look, allow_publication, later(10), None, None],
                           step=1.0, media=tmp_path, params={"CarrotException": "tmux_send"})
  assert seen == [(2, ["ack"])]  # sent at once, kept until the local log holds it
  assert state.posted == UPLOAD and state.shared_log.read_text() == state.sent[0] and spooled(state) == []


def test_publish_is_not_retried_on_every_poll(monkeypatch, tmp_path, network, collector_set):
  attempts = []
  monkeypatch.setattr(upload_spool, "publish_snapshot", lambda *_args: attempts.append(1))
  run_command_loop(monkeypatch, [None] * 100, step=0.1, media=tmp_path, params={"CarrotException": "tmux_send"})
  assert 2 <= len(attempts) <= 3


@pytest.mark.parametrize("online", [True, False])
def test_publish_still_happens_after_a_restart(monkeypatch, tmp_path, network, collector_set, online):
  before = run_command_loop(monkeypatch, [block_publication, None, None], online=online, media=tmp_path,
                            params={"CarrotException": "tmux_send"})
  assert suffixes(before) == ["ack" if online else "log"]
  allow_publication(before)
  snapshot_text = (before.spool / spooled(before)[0]).read_text()
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=before.values)
  assert captures(after) == 0 and after.posted == ([] if online else UPLOAD)
  assert after.shared_log.read_text() == snapshot_text and spooled(after) == []


def test_snapshots_are_published_oldest_first(monkeypatch, tmp_path, network, collector_set):
  state = run_command_loop(monkeypatch, [block_publication, None, queued("tmux_send"), None, allow_publication, later(10),
                                         None, None], online=False, step=1.0, media=tmp_path,
                           params={"CarrotException": "tmux_send"})
  newest = sorted(spooled(state))[-1]
  assert suffixes(state) == ["pub", "pub"] and state.shared_log.read_text() == (state.spool / newest).read_text()


@pytest.mark.parametrize("collector", ["", "https://collector.invalid"])
def test_startup_leaves_no_foreign_file_in_the_spool(monkeypatch, tmp_path, network, collector):
  spool = tmp_path / "spool"
  monkeypatch.setattr(upload_spool, "SPOOL_DIR", str(spool))
  current = Path(upload_spool.create_request("https://collector.invalid")).name
  legacy = f"upload-{1:020d}-0badcafe"
  for name, text in ((legacy + ".log", "old"), (legacy + "0.log", ""), ("notes.log", "x"), ("a.done", "x"), ("b.tmp", "x"),
                     (current + ".tmp", "x"), ("egpu_diagnostics.json", "{}"), (".egpu-abc", "x"), ("c.unknown", "x")):
    (spool / name).write_text(text)
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, collector)
  state = run_command_loop(monkeypatch, [b"{}"], media=tmp_path)
  assert spooled(state) == [current]
  assert state.posted == [] and network == []


@pytest.mark.parametrize("umask, mode", [(0o077, 0o600), (0o022, 0o644)])
def test_published_tmux_log_follows_the_umask(monkeypatch, tmp_path, umask, mode):
  from openpilot.selfdrive.carrot.recovery import server as recovery
  source = tmp_path / "source"
  source.write_text("snapshot")
  monkeypatch.setattr(recovery, "TMUX_LOG_PATH", str(tmp_path / "recovery.log"))
  previous = os.umask(umask)
  try:
    assert upload_spool.publish_copy(str(source), str(tmp_path / "carrot.log"))
    recovery._publish_tmux_log(str(source))
  finally:
    os.umask(previous)
  for name in ("carrot.log", "recovery.log"):
    assert (tmp_path / name).stat().st_mode & 0o777 == mode
    assert (tmp_path / name).read_text() == "snapshot"
  assert list(tmp_path.glob(".publish-*")) == []


@pytest.mark.parametrize("accepted", [False, True])
@pytest.mark.parametrize("collector_now", ["https://other.invalid", ""])
def test_another_collectors_snapshot_never_reaches_the_local_log(monkeypatch, tmp_path, network, collector_set,
                                                                 accepted, collector_now):
  before = run_command_loop(monkeypatch, [block_publication, None, None], online=accepted, media=tmp_path,
                            params={"CarrotException": "tmux_send"})
  assert suffixes(before) == ["ack" if accepted else "log"]
  allow_publication(before)
  monkeypatch.setenv(optional_endpoints.COLLECTOR_URL_ENV, collector_now)
  monkeypatch.setattr(upload_spool, "remove_request", lambda _path: False)  # startup cannot delete it
  after = run_command_loop(monkeypatch, [None] * 3, media=tmp_path, params=before.values)
  assert not after.shared_log.exists() and after.posted == [] and len(spooled(after)) == 1


@pytest.mark.parametrize("online", [True, False])
def test_unreadable_snapshot_does_not_hold_back_newer_ones(monkeypatch, tmp_path, network, collector_set, online):
  before = run_command_loop(monkeypatch, [block_publication, None, queued("tmux_send"), None], online=False, step=1.0,
                            media=tmp_path, params={"CarrotException": "tmux_send"})
  oldest, newest = (str(before.spool / name) for name in spooled(before))
  newest_text = Path(newest).read_text()
  allow_publication(before)
  reads = []
  real_read = upload_spool.read_snapshot

  def read(path):
    if upload_spool.request_id(path) == upload_spool.request_id(oldest):
      reads.append(path)
      raise PermissionError(13, "Permission denied", path)
    return real_read(path)

  monkeypatch.setattr(upload_spool, "read_snapshot", read)
  after = run_command_loop(monkeypatch, [None] * 20, online=online, step=10.0, media=tmp_path, params=before.values)
  assert len(reads) >= 3 and len(reads) <= 4  # 200 s of polls, one attempt per 60 s
  assert after.shared_log.read_text() == newest_text
  assert after.sent == ([newest_text] if online else [])
  assert Path(oldest).exists()


def test_snapshot_that_becomes_readable_is_uploaded_without_replacing_the_newer_log(monkeypatch, tmp_path, network,
                                                                                    collector_set):
  before = run_command_loop(monkeypatch, [block_publication, None, queued("tmux_send"), None], online=False, step=1.0,
                            media=tmp_path, params={"CarrotException": "tmux_send"})
  oldest, newest = (str(before.spool / name) for name in spooled(before))
  oldest_text, newest_text = Path(oldest).read_text(), Path(newest).read_text()
  past = time.time_ns() - 100 * 10**9
  for age, path in enumerate((newest, oldest)):  # distinct capture times, whatever the filesystem's granularity
    os.utime(path, ns=(past - age * 10**9, past - age * 10**9))
  allow_publication(before)
  reads, readable, seen = [], [], []
  real_read = upload_spool.read_snapshot

  def read(path):
    if upload_spool.request_id(path) == upload_spool.request_id(oldest) and not readable:
      reads.append(path)
      raise PermissionError(13, "Permission denied", path)
    return real_read(path)

  def recover_access(state):
    seen.append((len(reads), list(state.sent), state.shared_log.read_text()))
    readable.append(True)

  monkeypatch.setattr(upload_spool, "read_snapshot", read)
  after = run_command_loop(monkeypatch, [None] * 3 + [recover_access] + [None] * 10, step=10.0, media=tmp_path,
                           params=before.values)
  assert seen == [(1, [newest_text], newest_text)]  # at once, with a single try at the bad file
  assert after.sent == [newest_text, oldest_text] and spooled(after) == []
  assert after.shared_log.read_text() == newest_text


@pytest.mark.parametrize("value", [b"tmux_send\xff", b"\xfftmux_send", b"tmux_send", b""])
def test_inbox_value_is_decoded_like_stock_params(tmp_path, value):
  params = Params(str(tmp_path))
  params.put("CarrotException", "x")
  Path(params.get_param_path("CarrotException")).write_bytes(value)
  assert (inbox(params)[0] or None) == params.get("CarrotException")


def spooled_snapshot(tmp_path, captured_ns):
  source = tmp_path / "snapshot"
  source.write_text("snapshot")
  os.utime(source, ns=(captured_ns, captured_ns))
  return str(source)


def local_log(tmp_path, text, written_ns):
  target = tmp_path / "carrot.log"
  target.write_text(text)
  os.utime(target, ns=(written_ns, written_ns))
  return target


@pytest.mark.parametrize("snapshot_age, log_age, text, replaced", [
  (200, 100, "newer", False),
  (100, 200, "older", True),
  (100, 100, "same moment", True),
  (200, 100, "", True),             # a failed capture left nothing worth keeping
  (200, -3600, "future", True),     # the clock was set back since the log was written
])
def test_only_a_newer_log_is_kept(tmp_path, snapshot_age, log_age, text, replaced):
  now = time.time_ns()
  captured = now - snapshot_age * 10**9
  target = local_log(tmp_path, text, now - log_age * 10**9)
  assert upload_spool.publish_copy(spooled_snapshot(tmp_path, captured), str(target))
  assert target.read_text() == ("snapshot" if replaced else text)
  if replaced:
    assert target.stat().st_mtime_ns == captured  # so snapshots published late still compare by capture time


@pytest.mark.parametrize("online", [True, False])
def test_log_written_after_a_waiting_snapshot_survives_and_the_snapshot_is_still_sent(monkeypatch, tmp_path, network,
                                                                                      collector_set, online):
  before = run_command_loop(monkeypatch, [block_publication, None], online=False, media=tmp_path,
                            params={"CarrotException": "tmux_send"})
  waiting = before.spool / spooled(before)[0]
  snapshot_text = waiting.read_text()
  past = time.time_ns() - 100 * 10**9
  os.utime(waiting, ns=(past, past))
  allow_publication(before)
  before.shared_log.write_text("automatic capture")  # any other writer of the local log
  after = run_command_loop(monkeypatch, [None] * 4, online=online, media=tmp_path, params=before.values)
  assert after.shared_log.read_text() == "automatic capture"
  assert after.sent == ([snapshot_text] if online else [])
  assert suffixes(after) == ([] if online else ["pub"])


def test_something_that_is_not_a_log_file_never_counts_as_published(tmp_path):
  target = tmp_path / "carrot.log"
  target.mkdir()
  (target / "file").write_text("x")
  assert not upload_spool.publish_copy(spooled_snapshot(tmp_path, time.time_ns() - 100 * 10**9), str(target))
