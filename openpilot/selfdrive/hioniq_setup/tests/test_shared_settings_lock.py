"""Exercise the phone and web writers in separate processes with one state directory."""
import asyncio
import multiprocessing
from types import SimpleNamespace

from openpilot.common.params import Params
from openpilot.selfdrive.carrot.server.services import param_changes
from openpilot.selfdrive.hioniq_setup.cars import IONIQ9
from openpilot.selfdrive.hioniq_setup.tests.rig import GOOD, Rig


def _phone_failure(params_path, paused, release):
  class FailingParams:
    def __init__(self):
      self.params = Params(params_path)

    def __getattr__(self, key):
      return getattr(self.params, key)

    def put(self, key, value):
      if key == "CarSelected3" and value == IONIQ9:
        assert self.params.get("SpeedFromPCM") == 0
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

  assert param_changes.verify_param_changes()["ok"]
  assert [entry["source"] for entry in param_changes.read_param_changes()] == ["web_ui", "intro"]
