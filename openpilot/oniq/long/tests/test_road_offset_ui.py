"""The road speed allowance screen driven like the device: real mici widgets in an offscreen window, taps as mouse events."""
from pathlib import Path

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

  def mouse(self, x, y, pressed=False, released=False, step=True):
    from openpilot.system.ui.lib.application import MouseEvent, MousePos
    # t drives the fling velocity, so it follows the test clock
    self.app._mouse._events.append(MouseEvent(MousePos(x, y), 0, pressed, released, not released, self.clock[0]))
    if step:
      self.frames(1)

  def drag(self, x, y, dx, dy=0, frames=24, hold=12, settle=2.0):
    """A finger moving in a straight line, resting before it lifts unless hold is 0 (a flick)."""
    self.mouse(x, y, pressed=True)
    for i in range(1, frames + 1):
      self.mouse(x + dx * i / frames, y + dy * i / frames)
    self.frames(hold)  # the device reports nothing while a finger rests: MouseState only adds changes
    self.mouse(x + dx, y + dy, released=True)
    self.seconds(settle)

  def tap(self, x, y, settle=2.0):
    self.drag(x, y, 0, frames=2, hold=0, settle=settle)


@pytest.fixture
def screen(ui):
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import RoadOffsetPicker
  ui.params.put_bool("FollowRoadSpeedLimit", True, block=True)
  ui.params.put(PARAM, 0, block=True)
  opened = []

  def open_at(value):
    ui.params.put(PARAM, value, block=True)
    picker = RoadOffsetPicker(lambda: None)
    ui.app.push_widget(picker)
    ui.seconds(1.0)
    picker.writes = []
    save = picker._wheel._on_settled
    picker._wheel._on_settled = lambda offset: (picker.writes.append(offset), save(offset))
    opened.append(picker)
    return picker

  yield ui, open_at
  while len(ui.app._nav_stack) > 1:
    ui.app.pop_widget()


def saved(ui):
  return ui.params.get(PARAM)


Y = 130  # on the strip
LEFT, CENTRE, RIGHT = 98, 268, 438


def test_dragging_left_and_right_picks_higher_and_lower_values(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.drag(400, Y, -170)
  assert saved(ui) == 5 and picker.writes == [5]
  assert picker._example.text == "제한 50 → 55까지" and picker._note.text == "올리면 바로 빨라질 수 있습니다."
  ui.drag(100, Y, 340)
  assert saved(ui) == -5 and picker.writes == [5, -5]


def test_nothing_is_written_until_the_strip_rests(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.mouse(450, Y, pressed=True)
  for i in range(1, 25):
    ui.mouse(450 - 340 * i / 24, Y)
  ui.seconds(1.0)  # finger still down two steps along
  assert saved(ui) == 0 and picker.writes == [] and picker._example.text == "제한 50 → 60까지"
  ui.mouse(110, Y, released=True)
  ui.seconds(2.0)
  assert saved(ui) == 10 and picker.writes == [10]


@pytest.mark.parametrize("dx", [-220, 220])
def test_flick_travels_past_one_step_and_writes_once(screen, dx):
  ui, open_at = screen
  picker = open_at(0)
  ui.drag(268, Y, dx, frames=6, hold=0, settle=3.0)
  assert abs(saved(ui)) >= 10 and (saved(ui) > 0) == (dx < 0) and saved(ui) % 5 == 0
  assert picker.writes == [saved(ui)]


@pytest.mark.parametrize(("start", "dx", "end"), [(20, -500, 30), (-20, 500, -30)])
def test_flick_stops_at_the_ends(screen, start, dx, end):
  ui, open_at = screen
  picker = open_at(start)
  ui.drag(268 - dx / 2, Y, dx, frames=5, hold=0, settle=4.0)
  assert saved(ui) == end and picker.writes == [end]


def test_tapping_a_neighbour_selects_it(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.tap(RIGHT, Y)
  ui.tap(RIGHT, Y)
  ui.tap(LEFT, Y)
  ui.tap(CENTRE, Y)
  assert saved(ui) == 5 and picker.writes == [5, 10, 5]


@pytest.mark.parametrize(("x", "expected"), [(LEFT, 10), (RIGHT, 15)])
def test_value_between_steps_stays_until_the_user_moves(screen, x, expected):
  ui, open_at = screen
  picker = open_at(13)
  ui.tap(CENTRE, Y)
  ui.drag(CENTRE, Y, 8)
  assert saved(ui) == 13 and picker.writes == [] and picker._wheel.shown_value == 13
  assert picker._example.text == "제한 50 → 63까지"
  ui.tap(x, Y)
  assert saved(ui) == expected and picker.writes == [expected]


def test_opening_writes_nothing(screen):
  ui, open_at = screen
  path = Path(ui.params.get_param_path(PARAM))
  ui.params.put(PARAM, 13, block=True)
  before = path.stat().st_mtime_ns
  picker = open_at(13)
  ui.seconds(3.0)
  assert picker.writes == [] and saved(ui) == 13
  ui.params.put(PARAM, -7, block=True)  # changed elsewhere while open
  before = path.stat().st_mtime_ns
  ui.seconds(2.0)
  assert picker._wheel.shown_value == -7 and picker._example.text == "제한 50 → 43까지"
  assert picker.writes == [] and path.stat().st_mtime_ns == before


def test_drag_that_drifts_down_scrolls_and_keeps_the_screen_open(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.drag(400, 100, -170, dy=110)
  assert ui.app.get_active_widget() is picker and saved(ui) == 5
  ui.drag(268, 100, 0, dy=130)
  assert ui.app.get_active_widget() is picker and picker.writes == [5]


def test_swipe_down_above_the_strip_closes_without_writing(screen):
  ui, open_at = screen
  picker = open_at(13)
  ui.drag(268, 30, 0, dy=170, hold=0)
  assert ui.app.get_active_widget() is not picker and saved(ui) == 13 and picker.writes == []


@pytest.mark.parametrize("after", [0, 2, 6, 12])
def test_closing_mid_scroll_keeps_the_old_value_or_the_settled_one(screen, after):
  ui, open_at = screen
  picker = open_at(0)
  ui.drag(400, Y, -300, frames=6, hold=0, settle=after / 60)
  moving = picker._wheel.shown_value
  ui.drag(268, 30, 0, dy=170, frames=6, hold=0)
  assert ui.app.get_active_widget() is not picker
  assert saved(ui) == 0 and picker.writes == [], f"value {moving} on the way was kept"


@pytest.mark.parametrize("after", [1, 10])
def test_popped_mid_scroll_writes_nothing(screen, after):
  ui, open_at = screen
  picker = open_at(0)
  ui.drag(400, Y, -300, frames=6, hold=0, settle=after / 60)
  ui.app.pop_widget()
  ui.seconds(1.0)
  assert saved(ui) == 0 and picker.writes == []


def test_follow_off_does_not_scroll(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.params.put_bool("FollowRoadSpeedLimit", False, block=True)
  ui.seconds(1.0)
  ui.drag(400, Y, -340)
  ui.tap(RIGHT, Y)
  assert saved(ui) == 0 and picker.writes == [] and picker._wheel.shown_value == 0
  assert picker._note.text == "제한속도 따르기가 꺼져 있습니다" and picker._example.text == ""


def flick_from_zero(ui, open_at):
  picker = open_at(0)
  ui.drag(400, Y, -220, frames=6, hold=0, settle=4 / 60)  # still coasting fast
  assert abs(picker._wheel.panel.velocity) > 300
  return picker


def test_touch_that_stops_a_coast_selects_nothing_beside_it(screen):
  ui, open_at = screen
  picker = flick_from_zero(ui, open_at)
  ui.mouse(RIGHT, Y, pressed=True)
  stopped_at = picker._wheel.shown_value
  for _ in range(20):
    ui.mouse(RIGHT, Y)
  ui.mouse(RIGHT, Y, released=True)
  ui.seconds(3.0)
  assert saved(ui) == stopped_at and picker.writes == [stopped_at]


def test_gesture_above_the_strip_leaves_a_coast_alone(screen):
  ui, open_at = screen
  picker = flick_from_zero(ui, open_at)
  ui.seconds(4.0)
  alone = saved(ui)
  ui.app.pop_widget()
  picker = flick_from_zero(ui, open_at)
  ui.drag(150, 40, 300, frames=6, hold=0, settle=4.0)
  assert saved(ui) == alone and picker.writes == [alone]


def test_swipe_reported_only_as_press_and_release_moves_and_settles(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.mouse(400, Y, pressed=True)
  ui.mouse(230, Y, released=True)
  ui.seconds(2.0)
  assert saved(ui) == 5 and picker.writes == [5]
  ui.tap(RIGHT, Y)
  assert saved(ui) == 10 and picker.writes == [5, 10]


def test_drag_that_rests_with_a_jitter_does_not_coast(screen):
  ui, open_at = screen
  picker = open_at(0)
  ui.mouse(400, Y, pressed=True)
  for i in range(1, 25):
    ui.mouse(400 - 170 * i / 24, Y)
  for i in range(30):
    ui.mouse(230 + i % 2, Y)
  ui.mouse(230, Y, released=True)
  ui.seconds(2.0)
  assert saved(ui) == 5 and picker.writes == [5]
