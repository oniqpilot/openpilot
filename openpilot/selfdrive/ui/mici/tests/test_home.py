import json
from functools import partial

import pytest
import pyray as rl

from openpilot.selfdrive.hioniq.release_info import RELEASE_PATH, local_release
from openpilot.selfdrive.ui.mici.layouts import home
from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
from openpilot.system.ui.lib.application import MousePos


class FakeParamsMemory:
  def __init__(self, network_address):
    self.network_address = network_address
    self.requested_keys = []

  def get(self, key):
    self.requested_keys.append(key)
    return self.network_address


@pytest.mark.parametrize(
  "network_address,expected",
  [
    (None, "Offline"),
    ("", "Offline"),
    ("0.0.0.0", "Offline"),
    (" 192.168.43.10\n", "192.168.43.10"),
  ],
)
def test_read_network_address(network_address, expected):
  params_memory = FakeParamsMemory(network_address)

  assert MiciHomeLayout._read_network_address(params_memory) == expected
  assert params_memory.requested_keys == ["NetworkAddress"]


@pytest.mark.parametrize("pos,expected", [
  (MousePos(120, 120), ["web"]),      # on the symbol
  (MousePos(101, 239), ["web"]),      # its edge
  (MousePos(300, 120), ["settings"]),  # the title, version and IP: tap-for-settings as before
  (MousePos(120, 260), ["settings"]),  # below the symbol
  (MousePos(239, 120), ["web"]),       # just inside the right edge
  (MousePos(120, 238), ["web"]),       # just inside the bottom edge
  (MousePos(241, 120), ["settings"]),  # just outside the right edge
  (MousePos(120, 241), ["settings"]),  # just outside the bottom edge
])
def test_the_symbol_opens_the_web_dialog_and_the_rest_settings(pos, expected):
  calls = []
  layout = object.__new__(MiciHomeLayout)
  layout._web_entry_rect = rl.Rectangle(100, 100, 140, 140)
  layout._on_carrot_web_click = lambda: calls.append("web")
  layout._on_settings_click = lambda: calls.append("settings")
  layout._did_long_press = False
  layout._carrot_web_pressed = False

  layout._handle_mouse_press(pos)
  layout._handle_mouse_release(pos)

  assert calls == expected
  assert not layout._carrot_web_pressed


@pytest.mark.parametrize("branch,metadata,expected", [
  ("release", "valid", "Release 2026.12.1"),
  ("ionpilot-beta", "valid", "Beta 2026.12.1"),
  ("feature/home-version", "valid", "feature/home-version v0.11.1"),
  ("release", "missing", "Release v0.11.1"),
  ("release", "invalid", "Release v0.11.1"),
  ("release", "nested", "Release v0.11.1"),
  ("release", "blank", "Release v0.11.1"),
  (None, "missing", "-"),
])
def test_home_version_line(monkeypatch, tmp_path, branch, metadata, expected):
  path = tmp_path / RELEASE_PATH
  path.parent.mkdir(parents=True)
  if metadata in ("valid", "blank"):
    version = "2026.12.1" if metadata == "valid" else " "
    path.write_text(json.dumps({"version": version, "channel": "release", "carrot": "0.11.1", "notes_ko": []}))
  elif metadata == "invalid":
    path.write_text("{")
  elif metadata == "nested":
    path.write_text("[" * 2000 + "]" * 2000)

  monkeypatch.setattr(home, "local_release", partial(local_release, tmp_path))
  monkeypatch.setattr(home.ui_state, "params", {"GitBranch": branch, "Version": "0.11.1" if branch else None})
  layout = object.__new__(MiciHomeLayout)

  assert layout._get_version_text() == expected


@pytest.fixture
def home_render(monkeypatch, mocker):
  """Render the home layout with stub labels; returns the layout and the draw call of the brand mark."""
  layout = object.__new__(MiciHomeLayout)
  layout._rect = rl.Rectangle(0, 0, 536, 240)
  layout._version_text = "feature/a-very-long-branch-name-that-keeps-scrolling-past-the-edge-of-the-screen v0.11.1"
  layout._ip_address = "192.168.43.10"
  layout._experimental_mode = True
  layout._symbol = object()
  layout._symbol_source = rl.Rectangle(*home.SYMBOL_SOURCE)
  labels = {}
  for name, size in (("_openpilot_label", 55), ("_version_label", 30), ("_ip_label", 26)):
    label = mocker.Mock(font_size=size)
    label.set_max_width.side_effect = lambda w, n=name: labels.setdefault(n, {}).update(width=w)
    label.set_position.side_effect = lambda x, y, n=name: labels.setdefault(n, {}).update(x=x, y=y)
    setattr(layout, name, label)
  layout._experimental_icon = mocker.Mock()
  layout._mic_icon = mocker.Mock()
  layout._status_bar_layout = mocker.Mock()
  layout._update_badge = home.UpdateBadge(lambda: None)
  monkeypatch.setattr(home.ui_state, "recording_audio", False, raising=False)
  draw = mocker.patch.object(rl, "draw_texture_pro")
  layout._render(layout._rect)
  return layout, labels, draw


def test_brand_mark_sits_bottom_right_at_35_percent(home_render):
  layout, _, draw = home_render
  _, source, dest, _, _, tint = draw.call_args.args
  assert (dest.width, dest.height) == (120, 82)
  assert dest.x + dest.width == 536 - 10 and dest.y + dest.height == 240 - 8
  assert tint.a == int(255 * 0.35)
  assert source.width / source.height == pytest.approx(dest.width / dest.height, rel=0.02)
  assert (layout._web_entry_rect.x, layout._web_entry_rect.y) == (dest.x, dest.y)


def test_title_starts_at_the_left_padding_and_text_stays_clear_of_the_mark(home_render):
  layout, labels, _ = home_render
  mark = layout._web_entry_rect
  assert labels["_openpilot_label"]["x"] == home.HOME_PADDING
  for name, label in labels.items():
    mock = getattr(layout, name)
    reaches_mark_rows = label["y"] + mock.font_size + 8 > mark.y
    if reaches_mark_rows:
      assert label["x"] + label["width"] <= mark.x - home.SYMBOL_TEXT_GAP + 1e-6
  footer = layout._status_bar_layout.render.call_args.args[0]
  assert footer.x + footer.width <= mark.x



# --- the update mark beside the network icon


def test_update_badge_polls_and_hides(monkeypatch):
  from openpilot.selfdrive.ui import ionpilot_update as upd
  reads = []
  answers = iter([upd.BADGE_AVAILABLE, upd.BADGE_READY, None, "bogus"])

  def read():
    reads.append(True)
    value = next(answers)
    return value
  monkeypatch.setattr(home, "measure_text_cached", lambda font, text, size: rl.Vector2(10 * len(text), size))
  monkeypatch.setattr(home.UpdateBadge, "_font", lambda self: None)
  badge = home.UpdateBadge(read)
  assert not badge.is_visible and not badge.enabled  # hidden until read; taps go to the home screen
  badge.poll(10.0)
  assert badge.badge == upd.BADGE_AVAILABLE and badge.is_visible
  badge.poll(11.0)  # throttled: the staged check can run git
  assert len(reads) == 1
  badge.poll(12.0)
  assert badge.badge == upd.BADGE_READY and badge.is_visible
  badge.poll(14.0)
  assert badge.badge is None and not badge.is_visible
  badge.poll(16.0)
  assert badge.badge is None and not badge.is_visible  # anything unknown shows nothing


def test_update_badge_survives_a_failing_read(monkeypatch):
  def read():
    raise OSError("git")
  badge = home.UpdateBadge(read)
  badge.set_visible(True)
  badge.poll(0.0)
  assert badge.badge is None and not badge.is_visible


@pytest.fixture
def mici_window(monkeypatch):
  from openpilot.system.ui.lib.application import FontWeight, gui_app
  from openpilot.system.ui.lib.multilang import multilang
  monkeypatch.setattr(type(gui_app), "big_ui", staticmethod(lambda: False))
  for attr, value in (("_width", 536), ("_height", 240), ("_scaled_width", 536), ("_scaled_height", 240), ("_scale", 1)):
    monkeypatch.setattr(gui_app, attr, value)
  set_flags = rl.set_config_flags
  monkeypatch.setattr(rl, "set_config_flags", lambda flags: set_flags(flags | rl.ConfigFlags.FLAG_WINDOW_HIDDEN))
  previous = multilang.language
  multilang.change_language("ko", persist=False)
  gui_app.init_window("mici home badge", font_weights=(FontWeight.BOLD, FontWeight.DISPLAY, FontWeight.ROMAN, FontWeight.SEMI_BOLD))
  target = rl.load_render_texture(536, 240)
  try:
    yield target
  finally:
    rl.unload_render_texture(target)
    gui_app.close()
    multilang.change_language(previous, persist=False)


@pytest.mark.parametrize("experimental,mic,label", [
  (False, False, True),
  (True, False, True),    # experimental mode on: every Korean label still fits
  (True, True, None),     # and recording audio too: a label that does not fit leaves the dot alone
])
def test_every_update_badge_fits_beside_the_icons_and_left_of_the_mark(monkeypatch, mici_window, experimental, mic, label):
  """Korean labels: the footer row stays left of the brand mark, the badge drops its label only when it must."""
  from openpilot.selfdrive.ui import ionpilot_update as upd
  layout = MiciHomeLayout()
  layout.set_rect(rl.Rectangle(0, 0, 536, 240))
  monkeypatch.setattr(home.ui_state, "recording_audio", mic, raising=False)
  for badge in upd.BADGE_LABELS:
    layout._update_badge.set_badge(badge)
    layout._experimental_mode = experimental
    rl.begin_texture_mode(mici_window)
    try:
      rl.clear_background(rl.BLACK)
      layout._render(layout._rect)
    finally:
      rl.end_texture_mode()
    shown = [w for w in layout._status_bar_layout.widgets if w.is_visible]
    assert layout._update_badge in shown and len(shown) == 3 + experimental + mic
    assert shown[2] is layout._update_badge  # right beside the network icon
    right = max(w.rect.x + w.rect.width for w in shown)
    assert right <= layout._web_entry_rect.x - home.SYMBOL_TEXT_GAP + 1e-6, badge
    if label is not None:
      assert layout._update_badge._show_text is label, badge
    assert layout._update_badge.rect.height >= 36


def test_the_home_screen_reads_the_update_badge_through_its_own_update(monkeypatch, mici_window):
  """Through MiciHomeLayout.render (its _update_state polls the badge): an update shows beside the network icon without
  anyone calling the badge directly, and goes away again."""
  from openpilot.selfdrive.ui import ionpilot_update as upd
  layout = MiciHomeLayout()
  answer = [upd.BADGE_READY]
  layout._update_badge._read_badge = lambda: answer[0]
  monkeypatch.setattr(home.ui_state, "recording_audio", False, raising=False)
  clock = [100.0]
  monkeypatch.setattr(rl, "get_time", lambda: clock[0])

  def frame():
    rl.begin_texture_mode(mici_window)
    try:
      rl.clear_background(rl.BLACK)
      layout.render(rl.Rectangle(0, 0, 536, 240))
    finally:
      rl.end_texture_mode()
    return [w for w in layout._status_bar_layout.widgets if w.is_visible]

  shown = frame()
  assert layout._update_badge.badge == upd.BADGE_READY and shown[2] is layout._update_badge
  answer[0] = None
  clock[0] += home.UpdateBadge.POLL_S
  assert layout._update_badge not in frame()
