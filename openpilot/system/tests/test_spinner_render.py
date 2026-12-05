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


def test_progress_and_motto_while_stalled(drawn):
  fill, scan, lit = (drawn[name] for name in ("fill", "scan", "lit"))
  assert fill["bar"] == scan["bar"] == lit["bar"] == [[101, 159, 255]] * 2 + [[26, 41, 57]] * 2
  assert fill["texts"] == ["품질 검사 중"]
  assert scan["texts"] == ["품질 검사 중"]
  assert lit["texts"] == ["품질 검사 중"]
  assert not drawn["missing"]


def test_scan_and_lit_pixels(drawn):
  assert drawn["fill"]["eyes"] == [[5, 7, 11]] * 6
  assert drawn["scan"]["eyes"] == [[153, 190, 250]] + [[15, 34, 64]] * 4 + [[153, 190, 250]]
  assert drawn["lit"]["eyes"] == [[114, 165, 249]] * 6


def test_drive_off_hides_captions_and_ends_black(drawn):
  for frame in range(6):
    capture = drawn[f"zoom-{frame}"]
    assert capture["texts"] == (["조립 완료, 출발!"] if frame < 2 else [])
  assert drawn["zoom-0"]["bar"] == [[101, 159, 255]] * 4
  assert drawn["zoom-1"]["bar"] == [[5, 7, 11]] * 4
  assert drawn["black"] == {"texts": [], "bar": [[0, 0, 0]] * 4, "eyes": [[0, 0, 0]] * 6,
                            "corner": [0, 0, 0], "center": [0, 0, 0], "body": [0, 0, 0]}


def test_zoom_one_and_a_half_logo_clears_the_motto(drawn):
  frame = drawn["zoom-1"]
  assert frame["mark_bottom"] <= frame["caption_top"]


def test_the_cache_lock_error_is_drawn_in_full_instead_of_the_bar(drawn):
  from openpilot.system.tests.spinner_render_driver import CACHE_LOCK
  error = drawn["error"]
  assert error["bar"] == [error["corner"]] * 4
  assert error["texts"][:2] == ["192.0.2.1:6999", "빌드 캐시를 쓸 수 없어요"]
  assert " ".join(error["texts"][2:]) == CACHE_LOCK


def test_boot_starts_with_complete_body_and_hands_over_without_zoom(drawn):
  start, camera, lit, fade, black = (drawn[f"boot-{name}"] for name in ("start", "camera", "lit", "fade", "black"))
  assert start["body"] == camera["body"] == lit["body"] == [174, 189, 211]
  assert start["bar"] == camera["bar"] == [[5, 7, 11]] * 4
  assert start["texts"] == ["전원 켜는 중"]
  assert camera["texts"] == ["카메라를 확인하는 중"]
  assert lit["eyes"] == [[114, 165, 249]] * 6
  assert fade["texts"] == ["준비 완료"]
  assert 0 < fade["body"][0] < lit["body"][0]
  assert black == drawn["black"]


@pytest.mark.parametrize("language,motto,instruction,ready", [
  ("main_ko", "품질 검사 중", "eGPU 모델 컴파일 중 · 03:{} · 시동을 켜 두세요", "조립 완료, 출발!"),
  ("main_en", "Checking quality", "Compiling eGPU model - 03:{} - keep the ignition on", "Assembly complete. Let's go!"),
])
def test_compile_instructions_and_build_mottos_render_in_selected_language(drawn, language, motto, instruction, ready):
  assert drawn[f"{language}-motto"] == [motto]
  for second in (12, 13):
    assert drawn[f"{language}-compile-{second}"] == [instruction.format(second)]
  assert drawn[f"{language}-ready"] == [ready]


@pytest.mark.parametrize("language, caption", [
  ("main_ko", "카메라를 확인하는 중"),
  ("main_en", "Checking the cameras"),
])
def test_boot_caption_renders_in_selected_language(drawn, language, caption):
  assert drawn[f"{language}-boot-camera"] == [caption]


def test_longest_mottos_are_large_high_contrast_and_fit(drawn):
  def luminance(rgb):
    linear = [(channel / 255 / 12.92 if channel <= 10 else ((channel / 255 + 0.055) / 1.055) ** 2.4)
              for channel in rgb]
    return sum(weight * channel for weight, channel in zip((0.2126, 0.7152, 0.0722), linear, strict=True))

  for language in ("main_ko", "main_en"):
    capture = drawn[f"{language}-widest"]
    line, = drawn[f"{language}-widest-type"]
    assert len(capture["texts"]) == 1
    assert line["size"] == 24
    assert line["x"] >= 16 and line["x"] + line["width"] <= 520
    assert 175 < line["y"] < line["y"] + line["size"] < 239
    assert (luminance(line["rgb"]) + 0.05) / (luminance(capture["corner"]) + 0.05) >= 7

  wide = drawn["wide-type"]
  assert wide["size"] < 24
  assert wide["x"] >= 15.5 and wide["x"] + wide["width"] <= 520.5
