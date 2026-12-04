import pytest
import pyray as rl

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
