import pytest

from openpilot.oniq.boot import splash as boot_splash
from openpilot.oniq.boot.spinner_animation import Stage, WelcomeLight


@pytest.mark.parametrize("onroad, uptime, force, expected", [
  (False, 20.0, None, True),     # normal boot
  (True, 20.0, None, False),     # never over the road view
  (False, 600.0, None, False),   # a UI restart long after boot
  (True, 600.0, "1", True),      # desktop check
  (False, 20.0, "0", False),     # switched off
])
def test_should_play(onroad, uptime, force, expected):
  assert boot_splash.should_play(onroad, uptime, force) is expected


def test_light_up_ends_within_a_second_of_home_being_ready():
  animation = WelcomeLight(boot=True)
  animation.finish(0)  # play() finishes a fresh animation before its first frame: no scan sweep
  for now in range(0, 1001, 20):
    animation.advance(now)
    if animation.stage is Stage.BLACK:
      assert now <= 1000
      return
  pytest.fail("boot light did not finish within 1 s")


class _Params:
  def __init__(self, onroad: bool):
    self._offroad = not onroad

  def get_bool(self, key):
    assert key == "IsOffroad"
    return self._offroad


def test_failure_drops_the_splash(monkeypatch):
  def boom(*args, **kwargs):
    raise RuntimeError("no display")
  monkeypatch.setenv(boot_splash.FORCE_ENV, "1")
  monkeypatch.setattr(boot_splash, "BootSplash", boom)
  assert boot_splash.start_boot_splash(_Params(False)) is None


def test_onroad_skips_without_creating_a_window(monkeypatch):
  monkeypatch.delenv(boot_splash.FORCE_ENV, raising=False)
  monkeypatch.setattr(boot_splash, "BootSplash", lambda: pytest.fail("created onroad"))
  assert boot_splash.start_boot_splash(_Params(True)) is None
