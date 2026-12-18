"""The two call sites that hand off to the boot light: a successful build finishes the spinner, ui main plays the splash."""
import ast
import subprocess
from pathlib import Path

from openpilot.system.manager import build as build_module

ROOT = Path(__file__).resolve().parents[3]


class _Scons:
  returncode = 0
  stderr = type("E", (), {"readline": lambda s: b"", "read": lambda s: b""})()

  def __enter__(self):
    return self

  def __exit__(self, *_):
    pass

  def poll(self):
    return 0


def test_successful_build_finishes_the_spinner(monkeypatch):
  calls = []

  class FakeSpinner:
    def update_progress(self, *_):
      calls.append("progress")

    def finish(self):
      calls.append("finish")

    def close(self):
      calls.append("close")

  monkeypatch.setattr(build_module, "Spinner", FakeSpinner)
  monkeypatch.setattr(build_module, "HARDWARE", type("H", (), {"set_power_save": lambda *_: None}))
  monkeypatch.setattr(build_module, "AGNOS", False)
  monkeypatch.setattr(build_module.os, "sync", lambda: None)
  monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Scons())
  build_module.build()
  assert calls == ["progress", "finish"]


def test_ui_main_plays_the_splash_after_building_the_layout():
  main = next(n for n in ast.parse((ROOT / "selfdrive/ui/ui.py").read_text()).body if isinstance(n, ast.FunctionDef) and n.name == "main")
  calls = [(n.lineno, ast.unparse(n.func)) for n in ast.walk(main) if isinstance(n, ast.Call)]
  line = {name: no for no, name in reversed(calls)}
  assert line["start_boot_splash"] < line["MiciMainLayout"] < line["splash.play"]
