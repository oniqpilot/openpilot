"""Exercise the phone and web writers in separate processes with one state directory."""
import asyncio
import json
import multiprocessing
from types import SimpleNamespace

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.carrot.server.services import param_changes
from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9
from openpilot.selfdrive.hioniq_setup.tests.rig import GOOD, Rig


def _phone_failure(params_path, paused, release, write_car_before_pause=False):
  class FailingParams:
    def __init__(self):
      self.params = Params(params_path)

    def __getattr__(self, key):
      return getattr(self.params, key)

    def put(self, key, value):
      if key == "CarSelected3" and value == IONIQ9:
        assert self.params.get("SpeedFromPCM") == 0
        if write_car_before_pause:
          self.params.put(key, value)
        paused.set()
        assert release.wait(10)
        raise OSError("injected phone write failure")
      self.params.put(key, value)

  assert Rig(params=FailingParams()).apply({**GOOD, "car": IONIQ9})[0] == 500


def _web_save(params_path, starting):
  from openpilot.selfdrive.carrot.server.features import params as routes
  from openpilot.selfdrive.carrot.server.services import params as service

  service.Params = lambda: Params(params_path)

  async def body():
    return {"name": "SpeedFromPCM", "value": 1, "source": "web_ui"}

  starting.set()
  response = asyncio.run(routes.api_param_set(SimpleNamespace(json=body, app={})))
  assert response.status == 200


def _append_history(source, starting, release):
  if release is not None:
    last_record = param_changes.last_record

    def pause_after_read():
      tail = last_record()
      starting.set()
      assert release.wait(10)
      return tail

    param_changes.last_record = pause_after_read
  else:
    starting.set()
  assert param_changes.append_param_change("SpeedFromPCM", 2, 1, source=source) is not None


def _run_in_sequence(first, second, paused, starting, release):
  first.start()
  try:
    assert paused.wait(10), "first writer did not reach the pause"
    second.start()
    try:
      assert starting.wait(10), "second writer did not start"
      second.join(timeout=0.25)
      assert second.is_alive(), "second writer must wait for the first writer's lock"
    finally:
      release.set()
      second.join(timeout=10)
      if second.is_alive():
        second.terminate()
        second.join()
  finally:
    release.set()
    first.join(timeout=10)
    if first.is_alive():
      first.terminate()
      first.join()
  assert first.exitcode == second.exitcode == 0


def test_phone_rollback_cannot_erase_a_concurrent_web_save(monkeypatch, tmp_path):
  monkeypatch.setenv("CARROT_DATA_DIR", str(tmp_path))
  path = str(tmp_path / "params")
  params = Params(path)
  params.put("SupportedCars", IONIQ9)
  params.put("CarSelected3", "MOCK")
  params.put_int("SpeedFromPCM", 2)
  ctx = multiprocessing.get_context("spawn")
  paused, starting, release = ctx.Event(), ctx.Event(), ctx.Event()
  phone = ctx.Process(target=_phone_failure, args=(path, paused, release))
  web = ctx.Process(target=_web_save, args=(path, starting))

  _run_in_sequence(phone, web, paused, starting, release)

  assert params.get("CarSelected3") == "MOCK"
  assert params.get("SpeedFromPCM") == 1


def test_history_tail_and_append_are_serialized_across_processes(monkeypatch, tmp_path):
  monkeypatch.setenv("CARROT_DATA_DIR", str(tmp_path))
  monkeypatch.setattr(param_changes, "CARROT_PARAM_CHANGES_PATH", str(tmp_path / "state" / "param_changes.jsonl"))
  ctx = multiprocessing.get_context("spawn")
  paused, starting, release = ctx.Event(), ctx.Event(), ctx.Event()
  phone = ctx.Process(target=_append_history, args=("intro", paused, release))
  web = ctx.Process(target=_append_history, args=("web_ui", starting, None))

  _run_in_sequence(phone, web, paused, starting, release)

  assert param_changes.verify_param_changes()["valid"]
  assert [entry["source"] for entry in param_changes.read_param_changes()] == ["web_ui", "intro"]


def _queued_phone_apply(params_path, waiting):
  from contextlib import contextmanager

  from openpilot.selfdrive.hioniq_setup import app
  from openpilot.selfdrive.hioniq_setup.intro import IntroRecord

  real_lock = app.connection_settings_lock

  @contextmanager
  def signal_lock_attempt():
    waiting.set()
    with real_lock():
      yield

  app.connection_settings_lock = signal_lock_attempt
  rig = Rig(params=Params(params_path), record=IntroRecord())
  assert rig.apply({**GOOD, "car": IONIQ9}) == (410, {"error": "done"})
  assert not rig.window.closed


def test_queued_phone_apply_rechecks_setup_completion_under_the_lock(monkeypatch, tmp_path):
  from openpilot.selfdrive.carrot.server.services import link_check
  from openpilot.selfdrive.hioniq_setup.intro import IntroRecord

  state_dir = tmp_path / "state"
  monkeypatch.setenv("CARROT_DATA_DIR", str(tmp_path))
  monkeypatch.setattr(link_check, "CARROT_STATE_DIR", str(state_dir))
  path = str(tmp_path / "params")
  params = Params(path)
  before = {
    "SupportedCars": IONIQ9, "CarSelected3": "MOCK", "LanguageSetting": "main_en",
    "CanfdHDA2": 0, "SpeedFromPCM": 2, "HyundaiCameraSCC": 3, "EnableRadarTracks": 1,
  }
  for key, value in before.items():
    params.put(key, value)

  ctx = multiprocessing.get_context("spawn")
  waiting = ctx.Event()
  phone = ctx.Process(target=_queued_phone_apply, args=(path, waiting))
  try:
    with link_check.connection_settings_lock():
      phone.start()
      # The phone middleware has already admitted the request. Only the
      # post-lock check can see the completion record the other writer saves.
      assert waiting.wait(10)
      IntroRecord(str(state_dir / "intro.json")).mark()
  finally:
    if phone.pid is not None:
      phone.join(timeout=10)
      if phone.is_alive():
        phone.terminate()
        phone.join()
  assert phone.exitcode == 0
  assert {key: params.get(key) for key in before} == before
  assert params.get(CONNECTION_METHOD_PARAM) is None


def _export_paused_after_scc(params_path, paused, release):
  from openpilot.selfdrive.carrot.server.services import params as service

  class PausedExport:
    def __init__(self):
      self.params = Params(params_path)

    def __getattr__(self, key):
      return getattr(self.params, key)

    def all_keys(self):
      return ["HyundaiCameraSCC", CONNECTION_METHOD_PARAM, "SpeedFromPCM"]

    def get(self, key, **kwargs):
      value = self.params.get(key, **kwargs)
      if key == "HyundaiCameraSCC":
        paused.set()
        assert release.wait(10)
      return value

  service.Params = PausedExport
  assert service.get_all_param_values_for_backup() == {
    "HyundaiCameraSCC": "1", CONNECTION_METHOD_PARAM: "adas", "SpeedFromPCM": "0",
  }


def _apply_stock_preset(params_path, starting):
  from openpilot.selfdrive.carrot.server.features.intro import routes

  routes.Params = lambda: Params(params_path)

  async def body():
    return {"preset": "stock"}

  starting.set()
  response = asyncio.run(routes.api_apply_preset(SimpleNamespace(json=body)))
  assert response.status == 200


def test_backup_snapshot_waits_out_connection_preset_changes(monkeypatch, tmp_path):
  monkeypatch.setenv("CARROT_DATA_DIR", str(tmp_path))
  path = str(tmp_path / "params")
  params = Params(path)
  params.put("CarSelected3", IONIQ9)
  params.put(CONNECTION_METHOD_PARAM, "adas")
  params.put_int("HyundaiCameraSCC", 1)
  params.put_int("SpeedFromPCM", 0)
  ctx = multiprocessing.get_context("spawn")
  paused, starting, release = ctx.Event(), ctx.Event(), ctx.Event()
  export = ctx.Process(target=_export_paused_after_scc, args=(path, paused, release))
  preset = ctx.Process(target=_apply_stock_preset, args=(path, starting))

  _run_in_sequence(export, preset, paused, starting, release)

  assert params.get(CONNECTION_METHOD_PARAM) == "stock"
  assert params.get("HyundaiCameraSCC") == 0
  assert params.get("SpeedFromPCM") == 2


def _bootstrap_then_phone_retry(params_path, starting, expected_reason):
  from openpilot.selfdrive.carrot.server.features.intro import routes, state
  from openpilot.selfdrive.hioniq_setup.intro import IntroRecord

  state.Params = lambda: Params(params_path)
  state._web_state_files = lambda: ""
  starting.set()
  response = asyncio.run(routes.api_state(None))
  bootstrap = json.loads(response.text)
  assert bootstrap["shouldShow"] and bootstrap["shouldSelectCar"]
  assert bootstrap["reason"] == expected_reason
  assert not bootstrap["state"]["completed"]
  record = IntroRecord()
  assert not record.done()
  rig = Rig(params=Params(params_path), record=record)
  assert rig.apply({**GOOD, "car": IONIQ9})[0] == 200
  assert record.done()


@pytest.mark.parametrize("in_progress", [False, True], ids=["fresh", "in-progress"])
def test_bootstrap_waits_for_phone_rollback_before_reading_onboarding_evidence(monkeypatch, tmp_path, in_progress):
  monkeypatch.setenv("CARROT_DATA_DIR", str(tmp_path))
  if in_progress:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "intro.json").write_text(json.dumps({"version": 1, "inProgress": "wizard"}))
  path = str(tmp_path / "params")
  params = Params(path)
  for key in params.all_keys():
    default = params.get_default_value(key)
    if default is not None:
      params.put(key, default)
  params.put("SupportedCars", IONIQ9)
  params.put("CarSelected3", "MOCK")
  ctx = multiprocessing.get_context("spawn")
  paused, starting, release = ctx.Event(), ctx.Event(), ctx.Event()
  phone = ctx.Process(target=_phone_failure, args=(path, paused, release, in_progress))
  expected_reason = "setup_in_progress" if in_progress else "fresh_install"
  bootstrap = ctx.Process(target=_bootstrap_then_phone_retry, args=(path, starting, expected_reason))

  _run_in_sequence(phone, bootstrap, paused, starting, release)

  assert params.get("CarSelected3") == IONIQ9
  assert params.get("CanfdHDA2") == 1
  assert params.get("SpeedFromPCM") == 0
