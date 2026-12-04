"""Carrot web has no language of its own: LanguageSetting decides, and the web's toggle writes it."""
import errno
import json
import re
import select
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.carrot.server.features import static
from openpilot.selfdrive.carrot.server.services import web_settings


@pytest.fixture(autouse=True)
def settings_file(tmp_path, monkeypatch):
  path = tmp_path / "web_settings.json"
  monkeypatch.setattr(web_settings, "CARROT_WEB_SETTINGS_PATH", str(path))
  return path


@pytest.mark.parametrize("device,stored_on_web,shown", [("main_ko", "en", "ko"), ("main_en", "ko", "en"), ("main_en", "zh", "en"),
                                                         ("main_ko", "", "ko"), ("main_en", "", "en"), ("en", "ko", "en")])
def test_a_stored_web_language_never_overrules_the_device(settings_file, device, stored_on_web, shown):
  settings_file.write_text(json.dumps({"web_language": stored_on_web}))
  Params().put("LanguageSetting", device)
  assert web_settings.read_web_settings()["web_language"] == shown
  assert static._build_bootstrap_payload()["webSettings"]["web_language"] == shown


def test_the_web_toggle_writes_the_device_setting():
  params = Params()
  params.put("LanguageSetting", "main_ko")
  assert web_settings.update_web_settings({"web_language": "en"})["web_language"] == "en"
  assert params.get("LanguageSetting") == "main_en"
  assert web_settings.update_web_settings({"web_language": "ko"})["web_language"] == "ko"
  assert params.get("LanguageSetting") == "main_ko"


@pytest.mark.parametrize(("requested", "shown"), [("main_en", "en"), ("en-US", "en"), ("main_ko", "ko")])
def test_supported_aliases_update_params_without_creating_a_settings_file(settings_file, requested, shown):
  params = Params()
  params.put("LanguageSetting", "main_ko" if shown == "en" else "main_en")
  assert web_settings.update_web_settings({"web_language": requested})["web_language"] == shown
  assert not settings_file.exists()
  assert params.get("LanguageSetting") == f"main_{shown}"


@pytest.mark.parametrize("unsupported", ["zh", "main_zh-CHT", "zh-TW"])
def test_the_web_never_saves_an_unsupported_language(settings_file, unsupported):
  Params().put("LanguageSetting", "main_ko")
  assert web_settings.update_web_settings({"web_language": unsupported})["web_language"] == "ko"
  assert not settings_file.exists()
  assert Params().get("LanguageSetting") == "main_ko"


@pytest.mark.asyncio
async def test_failed_mixed_post_json_save_never_mutates_params(settings_file, monkeypatch):
  from aiohttp import web
  from aiohttp.test_utils import TestClient, TestServer

  from openpilot.selfdrive.carrot.server.features import web_settings as routes

  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", "ko")
  keys = ("LanguageSetting", "SoundLanguageSetting")
  revisions = tuple(web_settings._param_revision(params, key) for key in keys)
  web_settings.write_web_settings({"web_sound_volume": "0.3"})
  original = settings_file.read_bytes()
  replace = web_settings.os.replace

  def fail_settings_replace(source, target):
    if target == settings_file:
      assert params.get("LanguageSetting") == "main_ko"
      assert params.get("SoundLanguageSetting") == "ko"
      raise OSError("settings disk write failed")
    return replace(source, target)

  monkeypatch.setattr(web_settings.os, "replace", fail_settings_replace)
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/web_settings", json={"web_language": "main_en", "web_sound_volume": "0.8"})
    assert response.status == 500
    response = await client.get("/api/web_settings")
    assert (await response.json())["settings"]["web_sound_volume"] == "0.30"

  assert settings_file.read_bytes() == original
  assert not settings_file.with_suffix(".json.tmp").exists()
  assert tuple(web_settings._param_revision(params, key) for key in keys) == revisions
  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("SoundLanguageSetting") == "ko"


def test_other_web_settings_remove_legacy_language_and_leave_params_alone(settings_file):
  settings_file.write_text(json.dumps({"web_language": "ko", "web_sound_volume": "0.6"}))
  params = Params()
  params.put("LanguageSetting", "main_en")
  settings = web_settings.update_web_settings({"web_sound_volume": "0.5"})
  assert settings["web_language"] == "en" and settings["web_sound_volume"] == "0.50"
  stored = json.loads(settings_file.read_text())
  assert stored["web_sound_volume"] == "0.50"
  assert "web_language" not in stored
  assert params.get("LanguageSetting") == "main_en"


def test_unset_or_unavailable_params_defaults_to_korean(settings_file, monkeypatch):
  from openpilot.common import params as params_module

  settings_file.write_text(json.dumps({"web_language": "en"}))
  Params().remove("LanguageSetting")
  assert web_settings.read_web_settings()["web_language"] == "ko"

  def unavailable():
    raise OSError("Params unavailable")

  monkeypatch.setattr(params_module, "Params", unavailable)
  assert web_settings.read_web_settings()["web_language"] == "ko"


def test_pure_language_change_does_not_rewrite_an_existing_settings_file(settings_file):
  original = b'{ "web_language": "ko", "web_sound_volume": "0.3" }\n'
  settings_file.write_bytes(original)
  params = Params()
  params.put("LanguageSetting", "main_ko")
  assert web_settings.update_web_settings({"web_language": "en"})["web_language"] == "en"
  assert settings_file.read_bytes() == original
  assert params.get("LanguageSetting") == "main_en"


@pytest.mark.parametrize(("fixed", "expected"), [("ko", "auto"), ("zh-CHS", "auto"), ("en-US", "en-US"), ("auto", "auto")])
def test_language_updates_only_reset_an_incompatible_voice(fixed, expected):
  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", fixed)
  assert web_settings.update_web_settings({"web_language": "en"})["web_language"] == "en"
  assert params.get("SoundLanguageSetting") == expected


def test_the_device_language_list_offers_only_the_two_values():
  assert static._load_device_languages() == [{"code": "main_ko", "name": "한국어"}, {"code": "main_en", "name": "English"}]


def test_the_web_offers_korean_and_english_only():
  web = Path(web_settings.__file__).resolve().parents[2] / "web"
  assert 'CARROT_WEB_LANGUAGE_CODES = Object.freeze(["en", "ko"])' in (web / "js/shared/i18n.js").read_text(encoding="utf-8")
  for name in ("src/features/tools/runtime.js", "js/generated/tools.js"):
    text = (web / name).read_text(encoding="utf-8")
    assert re.search(r'CARROT_WEB_LANGUAGE_CODES\s*\|\|\s*\["ko",\s*"en"\]', text), name  # the tools page's language list
    assert not re.search(r'CARROT_WEB_LANGUAGE_CODES\s*\|\|\s*\["ko",\s*"en",\s*"zh"\]', text), name


@pytest.mark.parametrize("existing", [False, True])
def test_device_language_failure_does_not_touch_the_settings_file(settings_file, monkeypatch, existing):
  original = b'{ "web_language" : "ko", "unrecognized_legacy_key": true }\n'
  if existing:
    settings_file.write_bytes(original)

  def fail_device_write(language):
    assert language == "en"
    raise OSError("device Params unavailable")

  monkeypatch.setattr(web_settings, "_apply_device_language", fail_device_write)
  with pytest.raises(OSError, match="device Params unavailable"):
    web_settings.update_web_settings({"web_language": "main_en"})
  if existing:
    assert settings_file.read_bytes() == original
  else:
    assert not settings_file.exists()


def test_voice_write_failure_restores_language_and_web_settings(settings_file, monkeypatch):
  from openpilot.common import params as params_module

  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", "ko")
  web_settings.write_web_settings({"web_language": "ko"})
  original = settings_file.read_bytes()

  class FailingVoiceParams:
    get = params.get
    get_param_path = params.get_param_path

    def put(self, key, value):
      if key == "SoundLanguageSetting" and value == "auto":
        raise OSError("voice param write failed")
      params.put(key, value)

  monkeypatch.setattr(params_module, "Params", FailingVoiceParams)
  with pytest.raises(OSError, match="voice param write failed"):
    web_settings.update_web_settings({"web_language": "en"})
  assert settings_file.read_bytes() == original
  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("SoundLanguageSetting") == "ko"


@pytest.mark.asyncio
@pytest.mark.parametrize(("ignored_key", "mixed"), [
  ("LanguageSetting", False),
  ("SoundLanguageSetting", False),
  ("LanguageSetting", True),
])
async def test_silent_param_write_failure_leaves_web_settings_untouched(settings_file, monkeypatch, ignored_key, mixed):
  from aiohttp import web
  from aiohttp.test_utils import TestClient, TestServer

  from openpilot.common import params as params_module
  from openpilot.selfdrive.carrot.server.features import web_settings as routes

  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", "ko")
  original = b'{ "web_language": "ko", "web_sound_volume": "0.3" }\n'
  settings_file.write_bytes(original)
  ignored = []

  class SilentFailureParams:
    get = params.get
    get_param_path = params.get_param_path

    def put(self, key, value):
      if key == ignored_key:
        ignored.append(value)
        return
      params.put(key, value)

  monkeypatch.setattr(params_module, "Params", SilentFailureParams)
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    body = {"web_language": "main_en"}
    if mixed:
      body["web_sound_volume"] = "0.8"
    response = await client.post("/api/web_settings", json=body)
    assert response.status == 500
    response = await client.get("/api/web_settings")
    assert response.status == 200
    settings = (await response.json())["settings"]
    assert settings["web_language"] == "ko"
    assert settings["web_sound_volume"] == "0.30"

  assert ignored == ["main_en" if ignored_key == "LanguageSetting" else "auto"]
  assert settings_file.read_bytes() == original
  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("SoundLanguageSetting") == "ko"


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", ["main_ko", "main_en"])
async def test_newer_device_language_survives_web_readback(settings_file, monkeypatch, initial):
  from aiohttp import web
  from aiohttp.test_utils import TestClient, TestServer

  from openpilot.common import params as params_module
  from openpilot.selfdrive.carrot.server.features import web_settings as routes

  params = Params()
  params.put("LanguageSetting", initial)
  attempts = []
  writes = []
  replace = web_settings.os.replace

  def observe_settings_save(source, target):
    if str(target) == str(settings_file):
      writes.append(json.loads(Path(source).read_text()))
    return replace(source, target)

  monkeypatch.setattr(web_settings.os, "replace", observe_settings_save)

  class ConcurrentDeviceParams:
    get_param_path = params.get_param_path

    def get(self, key, **kwargs):
      observed = params.get(key, **kwargs)
      if key == "LanguageSetting" and initial == "main_en" and observed == initial and not kwargs:
        # The request was already satisfied, but the device changed before the next read.
        params.put(key, "main_ko")
      return observed

    def put(self, key, value):
      attempts.append((key, value))
      params.put(key, value)
      if key == "LanguageSetting" and value == "main_en":
        # Same value as before the web write, but a distinct atomic replacement.
        params.put(key, "main_ko")
        params.put("SoundLanguageSetting", "ko")

  monkeypatch.setattr(params_module, "Params", ConcurrentDeviceParams)
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/web_settings", json={"web_language": "main_en", "web_sound_volume": "0.8"})
    assert response.status == 200
    saved = (await response.json())["settings"]
    assert saved["web_language"] == "ko"
    assert saved["web_sound_volume"] == "0.80"

  assert len(writes) == 1 and "web_language" not in writes[0]
  assert params.get("LanguageSetting") == "main_ko"
  assert attempts == ([("LanguageSetting", "main_en")] if initial == "main_ko" else [])
  if initial == "main_ko":
    assert params.get("SoundLanguageSetting") == "ko"


@pytest.mark.parametrize(("newer_voice", "expected_voice"), [(None, "ko"), ("en", "en"), ("auto", "auto")])
def test_failed_language_write_only_restores_the_requests_voice_revision(monkeypatch, newer_voice, expected_voice):
  from openpilot.common import params as params_module

  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", "ko")

  class ConcurrentVoiceParams:
    get = params.get
    get_param_path = params.get_param_path

    def put(self, key, value):
      if key == "LanguageSetting":
        if newer_voice is not None:
          params.put("SoundLanguageSetting", newer_voice)
        return
      params.put(key, value)

  monkeypatch.setattr(params_module, "Params", ConcurrentVoiceParams)
  with pytest.raises(OSError, match="Could not persist LanguageSetting"):
    web_settings.update_web_settings({"web_language": "en"})

  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("SoundLanguageSetting") == expected_voice


def test_same_value_device_language_write_restores_compatible_fixed_voice(monkeypatch):
  from openpilot.common import params as params_module

  params = Params()
  params.put("LanguageSetting", "main_en")
  params.put("SoundLanguageSetting", "en")
  language_path = Path(params.get_param_path("LanguageSetting"))
  initial_revision = language_path.stat().st_ino
  writes = []

  class ReaffirmedDeviceLanguage:
    get = params.get
    get_param_path = params.get_param_path

    def put(self, key, value):
      writes.append((key, value))
      params.put(key, value)
      if key == "SoundLanguageSetting" and value == "auto":
        params.put("LanguageSetting", "main_en")

  monkeypatch.setattr(params_module, "Params", ReaffirmedDeviceLanguage)
  assert web_settings.update_web_settings({"web_language": "ko"})["web_language"] == "en"
  assert params.get("LanguageSetting") == "main_en"
  assert language_path.stat().st_ino != initial_revision
  assert params.get("SoundLanguageSetting") == "en"
  assert writes == [("SoundLanguageSetting", "auto"), ("SoundLanguageSetting", "en")]


@pytest.mark.parametrize("switch_during_restore", [False, True], ids=["before-restore", "during-restore"])
def test_newer_incompatible_language_keeps_voice_automatic(monkeypatch, switch_during_restore):
  from openpilot.common import params as params_module

  params = Params()
  params.put("LanguageSetting", "main_en")
  params.put("SoundLanguageSetting", "en")
  writes = []
  reads_after_reset = 0

  class DeviceLanguageChanges:
    get_param_path = params.get_param_path

    def get(self, key):
      nonlocal reads_after_reset
      if key == "LanguageSetting" and writes:
        reads_after_reset += 1
        if not switch_during_restore and reads_after_reset == 2:
          params.put("LanguageSetting", "main_ko")
      return params.get(key)

    def put(self, key, value):
      writes.append((key, value))
      params.put(key, value)
      if writes == [("SoundLanguageSetting", "auto")]:
        params.put("LanguageSetting", "main_en")
      elif switch_during_restore and key == "SoundLanguageSetting" and value == "en":
        params.put("LanguageSetting", "main_ko")

  monkeypatch.setattr(params_module, "Params", DeviceLanguageChanges)
  assert web_settings.update_web_settings({"web_language": "ko"})["web_language"] == "ko"
  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("SoundLanguageSetting") == "auto"
  if switch_during_restore:
    assert writes == [("SoundLanguageSetting", "auto"), ("SoundLanguageSetting", "en"), ("SoundLanguageSetting", "auto")]
  else:
    assert writes == [("SoundLanguageSetting", "auto")]


def test_concurrent_voice_write_before_reset_is_preserved(monkeypatch):
  from openpilot.common import params as params_module

  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", "ko")

  class ConcurrentVoiceParams:
    put = params.put
    get_param_path = params.get_param_path

    def get(self, key):
      current = params.get(key)
      if key == "SoundLanguageSetting" and current == "ko":
        params.put(key, "en")
      return current

  monkeypatch.setattr(params_module, "Params", ConcurrentVoiceParams)
  assert web_settings.update_web_settings({"web_language": "en"})["web_language"] == "en"
  assert params.get("SoundLanguageSetting") == "en"


def test_failed_language_write_removes_a_new_mixed_settings_file(settings_file, monkeypatch):
  def fail_language(_language):
    assert json.loads(settings_file.read_bytes())["web_sound_volume"] == "0.80"
    raise OSError("language write failed")

  monkeypatch.setattr(web_settings, "_apply_device_language", fail_language)
  with pytest.raises(OSError, match="language write failed"):
    web_settings.update_web_settings({"web_language": "en", "web_sound_volume": "0.8"})
  assert not settings_file.exists()
  assert not settings_file.with_suffix(".json.tmp").exists()

@pytest.mark.asyncio
@pytest.mark.parametrize("hard_links", [True, False], ids=["hard-link", "prewritten-copy"])
async def test_mixed_post_restores_prepared_backup_without_opening_for_write(settings_file, monkeypatch, hard_links):
  from aiohttp import web
  from aiohttp.test_utils import TestClient, TestServer

  from openpilot.common import params as params_module
  from openpilot.selfdrive.carrot.server.features import web_settings as routes

  params = Params()
  params.put("LanguageSetting", "main_ko")
  params.put("SoundLanguageSetting", "ko")
  original = b'{ "web_sound_volume": "0.3" }\n'
  settings_file.write_bytes(original)
  opened = Path.open
  full = False
  attempted_writes = []

  class FailingLanguageParams:
    get = params.get
    get_param_path = params.get_param_path

    def put(self, key, value):
      nonlocal full
      if key == "LanguageSetting":
        full = True
        return
      params.put(key, value)

  def refuse_open(path, mode="r", *args, **kwargs):
    if full and any(flag in mode for flag in "wax+"):
      attempted_writes.append(path)
      raise OSError(errno.ENOSPC, "settings disk is full")
    return opened(path, mode, *args, **kwargs)

  def unsupported_link(*_args):
    raise OSError(errno.ENOTSUP, "hard links unavailable")

  if not hard_links:
    monkeypatch.setattr(web_settings.os, "link", unsupported_link)
  monkeypatch.setattr(params_module, "Params", FailingLanguageParams)
  monkeypatch.setattr(Path, "open", refuse_open)
  app = web.Application()
  routes.register(app)
  async with TestClient(TestServer(app)) as client:
    response = await client.post("/api/web_settings", json={"web_language": "en", "web_sound_volume": "0.8"})
    assert response.status == 500
    response = await client.get("/api/web_settings")
    assert (await response.json())["settings"]["web_sound_volume"] == "0.30"

  def assert_original_file():
    assert settings_file.read_bytes() == original
    assert not list(settings_file.parent.glob("*.rollback"))

  assert full and attempted_writes == []
  assert_original_file()
  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("SoundLanguageSetting") == "ko"


@pytest.mark.parametrize("replace_at_publish", [False, True], ids=["during-params", "immediately-after-rename"])
def test_failed_mixed_post_preserves_external_settings_replacement(settings_file, monkeypatch, replace_at_publish):
  settings_file.write_text(json.dumps({"web_sound_volume": "0.3"}))
  replacement = settings_file.with_suffix(".external")
  newer_bytes = b'{ "web_sound_volume": "0.6" }\n'
  replacement.write_bytes(newer_bytes)
  os_replace = web_settings.os.replace
  params_started, external_done = Event(), Event()

  def replace_then_external(source, target):
    os_replace(source, target)
    if replace_at_publish and target == settings_file:
      os_replace(replacement, settings_file)

  def fail_language(_language):
    params_started.set()
    assert external_done.wait(5)
    raise OSError("language write failed")

  monkeypatch.setattr(web_settings.os, "replace", replace_then_external)
  monkeypatch.setattr(web_settings, "_apply_device_language", fail_language)
  with ThreadPoolExecutor(max_workers=1) as executor:
    request = executor.submit(web_settings.update_web_settings, {"web_language": "en", "web_sound_volume": "0.8"})
    try:
      assert params_started.wait(5)
      if not replace_at_publish:
        assert json.loads(settings_file.read_bytes())["web_sound_volume"] == "0.80"
        os_replace(replacement, settings_file)
    finally:
      external_done.set()
    with pytest.raises(OSError, match="language write failed"):
      request.result(timeout=5)

  assert settings_file.read_bytes() == newer_bytes
  assert not list(settings_file.parent.glob("*.rollback"))


def test_direct_settings_writer_waits_for_mixed_request_rollback(settings_file, monkeypatch):
  settings_file.write_text(json.dumps({"web_sound_volume": "0.3"}))
  params_started, resume_params = Event(), Event()
  write_started, write_finished = Event(), Event()

  def fail_language(_language):
    params_started.set()
    assert resume_params.wait(5)
    raise OSError("language write failed")

  def update_volume():
    write_started.set()
    try:
      return web_settings.write_web_settings({"web_sound_volume": "0.6"})
    finally:
      write_finished.set()

  monkeypatch.setattr(web_settings, "_apply_device_language", fail_language)
  with ThreadPoolExecutor(max_workers=2) as executor:
    request = executor.submit(web_settings.update_web_settings, {"web_language": "en", "web_sound_volume": "0.8"})
    try:
      assert params_started.wait(5)
      writer = executor.submit(update_volume)
      assert write_started.wait(5) and not write_finished.wait(0.1)
    finally:
      resume_params.set()
    with pytest.raises(OSError, match="language write failed"):
      request.result(timeout=5)
    assert writer.result(timeout=5)["web_sound_volume"] == "0.60"
  assert json.loads(settings_file.read_bytes())["web_sound_volume"] == "0.60"


@pytest.mark.skipif(web_settings.fcntl is None, reason="requires POSIX flock")
def test_flock_blocks_a_subprocess_writer_until_the_transaction_releases(settings_file):
  web_settings.write_web_settings({"web_sound_volume": "0.3"})
  command = """
import sys
from openpilot.selfdrive.carrot.server.services import web_settings

web_settings.CARROT_WEB_SETTINGS_PATH = sys.argv[1]
flock = web_settings.fcntl.flock

def report_and_lock(fd, operation):
  print("acquiring", flush=True)
  flock(fd, operation)

web_settings.fcntl.flock = report_and_lock
settings = web_settings.write_web_settings({"web_sound_volume": "0.6"})
print(settings["web_sound_volume"], flush=True)
"""
  process = None
  try:
    with web_settings._web_settings_lock():
      process = subprocess.Popen([sys.executable, "-c", command, str(settings_file)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
      assert process.stdout is not None
      assert select.select([process.stdout], [], [], 10)[0], "subprocess did not reach flock"
      assert process.stdout.readline() == b"acquiring\n"
      assert not select.select([process.stdout], [], [], 0.1)[0], "subprocess wrote under the held transaction lock"
      assert json.loads(settings_file.read_bytes())["web_sound_volume"] == "0.30"

    stdout, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr.decode()
    assert stdout == b"0.60\n"
    assert json.loads(settings_file.read_bytes())["web_sound_volume"] == "0.60"
  finally:
    if process is not None and process.poll() is None:
      process.kill()
      process.communicate()
