import pytest

from openpilot.oniq.boot import splash as boot_splash
from openpilot.oniq.boot.spinner_animation import Stage, WelcomeLight


@pytest.mark.parametrize("uptime, force, expected", [
  (20.0, None, True),     # normal boot, onroad or not
  (600.0, None, False),   # a UI restart long after boot
  (600.0, "1", True),     # desktop check
  (20.0, "0", False),     # switched off
])
def test_should_play(uptime, force, expected):
  assert boot_splash.should_play(uptime, force) is expected


def test_light_up_ends_within_a_second_of_home_being_ready():
  animation = WelcomeLight(boot=True)
  animation.finish(0)  # play() finishes a fresh animation before its first frame: no scan sweep
  for now in range(0, 1001, 20):
    animation.advance(now)
    if animation.stage is Stage.BLACK:
      assert now <= 1000
      return
  pytest.fail("boot light did not finish within 1 s")


def test_failure_drops_the_splash(monkeypatch):
  def boom(*args, **kwargs):
    raise RuntimeError("no display")
  monkeypatch.setenv(boot_splash.FORCE_ENV, "1")
  monkeypatch.setattr(boot_splash, "BootSplash", boom)
  assert boot_splash.start_boot_splash() is None


def test_late_ui_restart_does_not_create_a_window(monkeypatch):
  monkeypatch.delenv(boot_splash.FORCE_ENV, raising=False)
  monkeypatch.setattr(boot_splash.time, "monotonic", lambda: 600.0)
  monkeypatch.setattr(boot_splash, "BootSplash", lambda: pytest.fail("created late"))
  assert boot_splash.start_boot_splash() is None
