"""ONIQPILOT boot light on a normal boot: the logo is drawn as soon as the window exists, then lights up and fades into Home.

The splash is the last thing between a ready Home and the screen, so everything here fails open: if anything raises,
the splash is dropped and Home shows at once. It plays only within BOOT_UPTIME_LIMIT_S of boot (a car-start boot may already be onroad),
never on a later UI restart.
"""
import os
import time

import raylib_nb as rl

from openpilot.common.spinner import FINISH
from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.application import gui_app
from openpilot.oniq.boot.spinner import Spinner
from openpilot.oniq.boot.spinner_animation import Stage
from openpilot.system.ui.widgets import Widget

FORCE_ENV = "ONIQ_BOOT_SPLASH"  # 1 plays regardless of uptime (desktop checks), 0 turns the splash off
BOOT_UPTIME_LIMIT_S = 120.0  # a UI that starts later than this is a restart, not a boot
MAX_PLAY_S = 1.5  # hard stop; the animation itself is 0.88 s from the moment Home is ready


def should_play(uptime_s: float, force: str | None) -> bool:
  if force == "0":
    return False
  if force == "1":
    return True
  return uptime_s < BOOT_UPTIME_LIMIT_S


class BootSplash(Widget):
  def __init__(self):
    super().__init__()
    self._spinner = Spinner(boot=True)
    self._started = 0.0

  @property
  def covers_screen(self) -> bool:
    return True

  def paint_first_frame(self) -> None:
    scale = gui_app._scale  # the render loop draws in logical units under this scale; so must this frame
    rl.begin_drawing()
    try:
      rl.clear_background(rl.BLACK)
      if scale != 1.0:
        rl.rl_push_matrix()
        rl.rl_scalef(scale, scale, 1.0)
      self._spinner.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
      if scale != 1.0:
        rl.rl_pop_matrix()
    finally:
      rl.end_drawing()

  def play(self) -> None:
    """Home is built: restart the clock so the light-up plays in full over the first Home frame, then release."""
    self._spinner.restart()
    self._spinner.set_text(FINISH)
    self._started = time.monotonic()
    gui_app.push_widget(self)

  def _render(self, rect: rl.Rectangle):
    try:
      self._spinner.render(rect)
      done = self._spinner.animation.stage is Stage.BLACK or time.monotonic() - self._started > MAX_PLAY_S
    except Exception:
      cloudlog.exception("boot splash failed while drawing; showing Home")
      done = True
    if done:
      stack = gui_app._nav_stack  # a nav tick may have pushed a dialog above us: pop ourselves, not the top
      if self in stack:
        gui_app.pop_widget(stack.index(self))


def start_boot_splash() -> BootSplash | None:
  try:
    if not should_play(time.monotonic(), os.environ.get(FORCE_ENV)):
      return None
    splash = BootSplash()
    splash.paint_first_frame()
    return _SafeSplash(splash)
  except Exception:
    cloudlog.exception("boot splash unavailable; continuing without it")
    return None


class _SafeSplash:
  """play() must never stop Home from showing."""

  def __init__(self, splash: BootSplash):
    self._splash = splash

  def play(self) -> None:
    try:
      self._splash.play()
    except Exception:
      cloudlog.exception("boot splash failed; continuing without it")
