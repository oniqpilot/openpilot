"""The build spinner's real render path, in a hidden window (spinner_render_driver.py, its own process)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

DRIVER = Path(__file__).with_name("spinner_render_driver.py")
REPO = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(sys.platform != "darwin" and not os.environ.get("DISPLAY"),
                                reason="needs a display for a hidden raylib window")


@pytest.fixture(scope="module")
def drawn() -> dict:
  proc = subprocess.run([sys.executable, str(DRIVER)], capture_output=True, text=True, timeout=120,
                        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (str(REPO), os.environ.get("PYTHONPATH"))))})
  lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
  assert proc.returncode == 0 and lines, proc.stdout[-2000:] + proc.stderr[-4000:]
  return json.loads(lines[-1][len("RESULT "):])


def test_progress_draws_the_bar_and_the_status(drawn):
  assert drawn["progress"]["bars"] >= 2, "track and fill"
  assert "시작 준비 중 · 40%" in drawn["progress"]["texts"]


def test_the_cache_lock_error_is_drawn_in_full_instead_of_the_bar(drawn):
  from openpilot.system.tests.spinner_render_driver import CACHE_LOCK
  error = drawn["error"]
  assert error["bars"] == 0, "no progress bar on the error screen"
  assert "빌드 캐시를 쓸 수 없어요" in error["texts"]
  body = error["texts"][error["texts"].index("빌드 캐시를 쓸 수 없어요") + 1:]
  assert " ".join(body) == CACHE_LOCK, "the message, wrapped but whole"



def test_pixel_horizon_sweeps_the_lamps_while_the_silhouette_stays_fixed(drawn):
  pixels = drawn["pixels"]
  rest = pixels["rest"]
  assert pixels["static"] == rest
  for stage in ("inner", "center", "outer"):
    assert [cell[:4] for cell in pixels[stage]] == [cell[:4] for cell in rest]
    assert sum(a != b for a, b in zip(pixels[stage], rest, strict=True)) == (6 if stage == "center" else 4)
  assert pixels["inner"] != pixels["center"] != pixels["outer"]



def test_the_mark_is_static_after_completion_and_on_error(drawn):
  assert drawn["progress"]["animated"] == [True]
  assert drawn["complete"]["animated"] == [False]
  assert drawn["error"]["animated"] == [False]
