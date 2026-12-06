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
  ("release", "valid", "Release v2026.12.1"),
  ("ionpilot-beta", "valid", "Beta v2026.12.1"),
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
