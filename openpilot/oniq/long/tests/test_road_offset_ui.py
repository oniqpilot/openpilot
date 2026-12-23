"""The road speed allowance screen driven like the device: real mici widgets in an offscreen window, taps as mouse events."""
import itertools
import time

import pytest

PARAM = "SpeedLimitOffsetKph"
FRAME = 1 / 60


@pytest.fixture(scope="module")
def ui():
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.common.params import Params
  with pytest.MonkeyPatch.context() as patch, OpenpilotPrefix():
    patch.setenv("OFFSCREEN", "1")
    import raylib_nb as rl
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    from openpilot.selfdrive.ui.ui_state import ui_state
    from openpilot.system.ui.lib.application import gui_app
    from openpilot.system.ui.lib.multilang import multilang
    patch.setattr(ui_state, "params", Params())
    patch.setattr(multilang, "_params", Params())
    previous_language = multilang.language
    multilang.change_language("ko")
    clock = [1000.0]
    patch.setattr(rl, "get_time", lambda: clock[0])
    patch.setattr(rl, "get_frame_time", lambda: FRAME)
    gui_app.init_window("road offset tests", fps=60)
    driver = Driver(gui_app, ui_state, clock)
    try:
      yield driver
    finally:
      del gui_app._nav_stack[:]  # later window tests share this app
      gui_app.close()
      multilang.change_language(previous_language)


class Driver:
  def __init__(self, gui_app, ui_state, clock):
    from openpilot.system.ui.widgets import Widget

    class Root(Widget):
      def _render(self, rect):
        pass

    self.app, self.params, self.clock = gui_app, ui_state.params, clock
    gui_app.push_widget(Root())
    self._frames = gui_app.render()

  def frames(self, n: int = 1):
    for _ in range(n):
      next(self._frames)
      self.clock[0] += FRAME

  def seconds(self, s: float):
    self.frames(round(s / FRAME))

  def mouse(self, x, y, pressed=False, released=False):
    from openpilot.system.ui.lib.application import MouseEvent, MousePos
    self.app._mouse._events.append(MouseEvent(MousePos(x, y), 0, pressed, released, not released, time.monotonic()))
    self.frames(1)

  def centre(self, widget):
    r = widget.rect
    return r.x + r.width / 2, r.y + r.height / 2

  def tap(self, widget):
    x, y = self.centre(widget)
    self.mouse(x, y, pressed=True)
    self.frames(2)
    self.mouse(x, y, released=True)
    self.frames(2)

  def hold(self, widget, seconds: float):
    x, y = self.centre(widget)
    self.mouse(x, y, pressed=True)
    self.seconds(seconds)
    self.mouse(x, y, released=True)
    self.frames(2)

  def drag(self, x, y, dy):
    self.mouse(x, y, pressed=True)
    for i in range(1, 9):
      self.mouse(x, y + dy * i / 8)
    self.mouse(x, y + dy, released=True)
    self.seconds(1.0)


@pytest.fixture
def screen(ui):
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import RoadOffsetPicker
  ui.params.put_bool("FollowRoadSpeedLimit", True, block=True)
  ui.params.put(PARAM, 0, block=True)
  seen = []
  picker = RoadOffsetPicker(lambda: seen.append(ui.params.get(PARAM)))
  ui.app.push_widget(picker)
  ui.seconds(1.0)
  yield ui, picker
  while len(ui.app._nav_stack) > 1:
    ui.app.pop_widget()


def saved(ui):
  return ui.params.get(PARAM)


def test_five_step_buttons_go_through_zero_to_both_limits(screen):
  ui, picker = screen
  values = []
  for _ in range(7):
    ui.tap(picker._decrease)
    values.append(saved(ui))
  assert values == [-5, -10, -15, -20, -25, -30, -30]
  assert picker._value.text == "−30" and picker._example.text == "제한 50 → 20까지"
  assert not picker._decrease.enabled and not picker._decrease_one.enabled
  for _ in range(13):
    ui.tap(picker._increase)
  assert saved(ui) == 30 and picker._value.text == "+30" and not picker._increase.enabled


def test_one_step_buttons_and_multiple_of_five_snap(screen):
  ui, picker = screen
  for _ in range(3):
    ui.tap(picker._decrease_one)
  assert saved(ui) == -3
  ui.tap(picker._decrease)
  assert saved(ui) == -5
  ui.params.put(PARAM, 13, block=True)
  ui.seconds(1.0)
  ui.tap(picker._increase)
  assert saved(ui) == 15 and picker._example.text == "제한 50 → 65까지"
  ui.tap(picker._increase_one)
  ui.tap(picker._decrease)
  assert saved(ui) == 15


def test_hold_repeats_and_release_adds_nothing(screen):
  ui, picker = screen
  ui.hold(picker._decrease, 0.3)
  assert saved(ui) == -5  # shorter than the hold delay: one tap
  ui.params.put(PARAM, 0, block=True)
  ui.seconds(1.0)
  ui.hold(picker._decrease, 1.2)  # first repeat at 0.5 s, then every 0.3 s
  assert saved(ui) == -15
  ui.seconds(1.0)
  assert saved(ui) == -15
  ui.hold(picker._increase_one, 0.9)
  assert -13 <= saved(ui) <= -11
  ui.hold(picker._decrease, 4.0)
  assert saved(ui) == -30


@pytest.mark.parametrize("leave", ["release", "slide off"])
def test_no_extra_step_when_the_finger_leaves_on_a_repeat_frame(screen, leave):
  ui, picker = screen
  x, y = ui.centre(picker._decrease)
  ui.mouse(x, y, pressed=True)
  while saved(ui) == 0:
    ui.frames(1)
  while ui.clock[0] < picker._decrease._next_repeat:  # the next frame is the one the second repeat is due on
    ui.frames(1)
  if leave == "release":
    ui.mouse(x, y, released=True)
  else:
    ui.mouse(x, y + 200)
    ui.mouse(x, y + 200, released=True)
  ui.seconds(1.0)
  assert saved(ui) == -5


def test_change_from_elsewhere_shows_without_a_touch(screen):
  ui, picker = screen
  told = []
  picker._on_change = lambda: told.append(saved(ui))
  ui.params.put(PARAM, 13, block=True)
  ui.seconds(1.0)
  assert picker._value.text == "+13" and picker._example.text == "제한 50 → 63까지"
  assert told and told[-1] == 13


def test_finger_sliding_down_on_a_button_keeps_the_screen_open(screen):
  ui, picker = screen
  x, y = ui.centre(picker._decrease)
  ui.drag(x, y, 45)  # ends inside the button: a tap
  assert ui.app.get_active_widget() is picker and saved(ui) == -5
  ui.drag(x, y, 150)  # slides off the button: neither a tap nor a swipe away
  assert ui.app.get_active_widget() is picker and saved(ui) == -5


def test_swipe_down_from_the_top_strip_still_closes(screen):
  ui, picker = screen
  ui.drag(268, 8, 170)
  assert ui.app.get_active_widget() is not picker and saved(ui) == 0


def test_follow_off_blocks_the_buttons_and_says_so(screen):
  ui, picker = screen
  ui.params.put_bool("FollowRoadSpeedLimit", False, block=True)
  ui.seconds(1.0)
  for button in (picker._decrease, picker._increase, picker._decrease_one, picker._increase_one):
    ui.tap(button)
  assert saved(ui) == 0 and picker._note.text == "제한속도 따르기가 꺼져 있습니다"
  assert picker._example.text == ""


def test_buttons_are_large_apart_and_on_screen(screen):
  _, picker = screen
  big = (picker._decrease.rect, picker._increase.rect)
  small = (picker._decrease_one.rect, picker._increase_one.rect)
  assert big[0].width == big[1].width >= 160 and big[0].height == big[1].height >= 130
  assert all(r.width >= 80 and r.height >= 60 for r in small)
  rects = sorted((*big, *small), key=lambda r: r.x)
  assert rects[0].x >= 0 and rects[-1].x + rects[-1].width <= 536
  assert all(a.x + a.width < b.x for a, b in itertools.pairwise(rects))
