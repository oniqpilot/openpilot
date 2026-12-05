import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_device_list_elapsed_toggle_writes_the_spinner_setting(monkeypatch, tmp_path):
  from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl
  from openpilot.system.ui.spinner import _show_elapsed

  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path))
  monkeypatch.delenv("BOOT_SPINNER_SHOW_ELAPSED", raising=False)
  monkeypatch.setattr(BigButton, "__init__", lambda *args: None)
  monkeypatch.setattr(BigButton, "_handle_mouse_release", lambda *args: None)

  # The rest of DeviceLayoutMici requires a running UI and messaging stack.
  path = ROOT / "selfdrive/ui/mici/layouts/settings/device.py"
  tree = ast.parse(path.read_text())
  layout = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "DeviceLayoutMici")
  widget_list = next(node.args[0] for node in ast.walk(layout)
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_widgets")
  toggle = next(node for node in widget_list.elts if isinstance(node, ast.Call) and node.args
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "부팅 화면에 경과 시간 표시")
  control = eval(compile(ast.Expression(toggle), str(path), "eval"), {"BigParamControl": BigParamControl})

  assert not _show_elapsed()
  control._handle_mouse_release(None)
  assert _show_elapsed()
  control._handle_mouse_release(None)
  assert not _show_elapsed()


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
