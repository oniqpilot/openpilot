"""Exercise production manager and UI entry-point wiring without device libraries."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

OPENPILOT = Path(__file__).resolve().parents[3]


def load_function(path, name, namespace):
  tree = ast.parse(path.read_text(encoding="utf-8"))
  method = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
  exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
  return namespace[name]


@pytest.mark.parametrize(("tici", "device", "big", "config", "expected"), [
  (True, "mici", None, True, True),
  (True, "mici", "1", True, False),
  (True, "mici", None, False, False),
  (True, "tici", None, True, False),
  (True, "tizi", None, True, False),
  (False, "mici", None, True, False),
])
def test_service_admission_requires_mici(tici, device, big, config, expected):
  path = OPENPILOT / "system/manager/process_config.py"
  ns = {"TICI": tici, "HARDWARE": SimpleNamespace(get_device_type=lambda: device),
        "os": SimpleNamespace(getenv=lambda _: big, path=SimpleNamespace(isfile=lambda _: config))}
  admission = load_function(path, "remote_debug_provisioned", ns)
  assert admission(False, None, None) is expected
  for name in ("oniq_remote_debug", "oniq_remote_debug_setup"):
    assert f'PythonProcess("{name}", ' in path.read_text()
    assert "remote_debug_provisioned" in next(line for line in path.read_text().splitlines() if f'PythonProcess("{name}"' in line)
