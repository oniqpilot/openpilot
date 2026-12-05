import os

import pytest

from openpilot.system.ui.spinner import _show_elapsed, _stdin_lines
from openpilot.system.ui.spinner_animation import BODY, FADE_COLORS, SCAN_COLOR, SCAN_PAIRS, Stage, WelcomeLight
from openpilot.system.ui.spinner_status import GLYPHS, MOTTOS, SpinnerStatus


@pytest.mark.parametrize("finish_at", [320, 2160, 3400])
def test_success_finishes_current_cycle_before_drive_off(finish_at):
  animation = WelcomeLight()
  stages = []
  scan = []
  fade = []
  zoom = []
  for now in range(0, 5200, 40):
    if now == finish_at:
      animation.finish(now)
    animation.advance(now)
    if not stages or stages[-1] is not animation.stage:
      stages.append(animation.stage)
    if animation.stage is Stage.SCAN and len(scan) == animation.level:
      scan.append(tuple(i for i, color in enumerate(animation.eyes()) if color == SCAN_COLOR))
    if animation.stage is Stage.SOLID and len(fade) == animation.level:
      assert animation.eyes() == (FADE_COLORS[animation.level],) * 6
      fade.append(animation.level)
    if animation.stage is Stage.FINALE and len(zoom) == animation.level:
      zoom.append(animation.level)
  assert stages == [Stage.INTRO, Stage.SCAN, Stage.SOLID, Stage.FINALE, Stage.BLACK]
  assert tuple(scan) == SCAN_PAIRS
  assert fade == list(range(8))
  assert zoom == list(range(6))


def test_intro_reveals_one_tile_per_tick_even_after_a_render_stall():
  animation = WelcomeLight()
  animation.advance(2000)
  assert animation.stage is Stage.INTRO
  assert animation.level == 1
  animation.advance(2039)
  assert animation.level == 1
  animation.advance(2040)
  assert animation.level == 2
  assert len(BODY) == 48
  assert BODY[:4] == [(318, 107), (206, 107), (332, 107), (248, 149)]


def test_build_motto_does_not_regress_on_retry_or_change_to_optional_download():
  status = SpinnerStatus()
  assert status.motto == MOTTOS[3]
  for percent, rank in ((33, 3), (34, 4), (66, 4), (67, 5), (100, 5), (0, 5)):
    status.feed(str(percent))
    assert status.motto == MOTTOS[rank]
  status.feed("Downloading precompiled model 10%")
  assert status.progress == 10
  assert status.motto == MOTTOS[5]
  assert set("".join(MOTTOS)) <= GLYPHS


def test_elapsed_prefers_saved_params_and_accepts_only_explicit_opt_in(monkeypatch, tmp_path):
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path))
  monkeypatch.delenv("OPENPILOT_PREFIX", raising=False)
  monkeypatch.delenv("BOOT_SPINNER_SHOW_ELAPSED", raising=False)
  assert not _show_elapsed()
  monkeypatch.setenv("BOOT_SPINNER_SHOW_ELAPSED", "bad")
  assert not _show_elapsed()
  monkeypatch.setenv("BOOT_SPINNER_SHOW_ELAPSED", "1")
  assert _show_elapsed()
  saved = tmp_path / "d" / "BootSpinnerShowElapsed"
  saved.parent.mkdir()
  saved.write_bytes(b"0")
  assert not _show_elapsed()
  saved.write_bytes(b"1")
  monkeypatch.delenv("BOOT_SPINNER_SHOW_ELAPSED")
  assert _show_elapsed()


def test_input_does_not_leave_completion_behind_buffered_status():
  read_fd, write_fd = os.pipe()
  try:
    messages = _stdin_lines(read_fd)
    assert next(messages) == ()
    os.write(write_fd, b"93\nspinner:com")
    assert next(messages) == ("93",)
    os.write(write_fd, b"plete\n")
    assert next(messages) == ("spinner:complete",)
  finally:
    os.close(read_fd)
    os.close(write_fd)


@pytest.mark.parametrize("ready_before_first_frame", [False, True])
def test_boot_finishes_only_the_active_sweep_then_fades(ready_before_first_frame):
  animation = WelcomeLight(boot=True)
  if ready_before_first_frame:
    animation.finish(0)
    assert animation.stage is Stage.SOLID
  stages = []
  fades = []
  for now in range(0, 3000, 40):
    if now == 400:
      animation.finish(now)
    animation.advance(now)
    if not stages or stages[-1] is not animation.stage:
      stages.append(animation.stage)
    if animation.stage is Stage.FADE and len(fades) == animation.level:
      fades.append(animation.level)
  assert stages == ([] if ready_before_first_frame else [Stage.SCAN]) + [Stage.SOLID, Stage.FADE, Stage.BLACK]
  assert fades == [0, 1, 2]
