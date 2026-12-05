import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("failure", [None, "build", "model"])
def test_build_entrypoint_finishes_only_after_both_build_phases(failure):
  calls = []

  class Spinner:
    def __enter__(self):
      return self

    def __exit__(self, *_):
      calls.append("close")

    def update_progress(self, cur, total):
      assert (cur, total) == (0, 100)
      calls.append("progress")

    def finish(self):
      calls.append("finish")

  def phase(name):
    def run(spinner, *_args, **_kwargs):
      assert isinstance(spinner, Spinner)
      calls.append(name)
      if failure == name:
        raise RuntimeError(name)
    return run

  path = ROOT / "system/manager/build.py"
  entrypoint = ast.parse(path.read_text()).body[-1]
  program = compile(ast.Module(body=[entrypoint], type_ignores=[]), str(path), "exec")
  scope = {"__name__": "__main__", "Spinner": Spinner, "build": phase("build"), "build_usbgpu_model": phase("model"),
           "get_build_metadata": lambda: SimpleNamespace(openpilot=SimpleNamespace(is_dirty=False)), "AGNOS": False}

  if failure is None:
    exec(program, scope)
    assert calls == ["progress", "build", "model", "finish", "close"]
  else:
    with pytest.raises(RuntimeError, match=failure):
      exec(program, scope)
    assert calls == (["progress", "build", "close"] if failure == "build" else ["progress", "build", "model", "close"])
