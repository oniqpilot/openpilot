"""Wi-Fi metered: the SSID keyfile's connection.metered wins; unset, NetworkManager's runtime verdict over D-Bus decides.

D-Bus is faked at the connection: the fake answers GetDeviceByIpIface and the device's Metered property
with real jeepney replies, so the code's message building and reply unwrapping run for real.
"""
from pathlib import Path

import pytest
from jeepney import new_error, new_method_return
from jeepney.low_level import HeaderFields

from openpilot.cereal import log
from openpilot.system.hardware.tici import hardware
from openpilot.system.hardware.tici.hardware import Tici

NetworkType = log.DeviceState.NetworkType
DEVICE_PATH = "/org/freedesktop/NetworkManager/Devices/3"
SSID = "Galaxy S25 hotspot"


class FakeBus:
  def __init__(self, metered=None, error_on=None, raise_on=None):
    self.metered = metered
    self.error_on = error_on    # member name answered with a D-Bus error reply
    self.raise_on = raise_on    # member name whose send raises (timeout, broken socket)
    self.calls: list[tuple[str, tuple]] = []
    self.closed = False

  def send_and_get_reply(self, msg, *, timeout=None):
    member = msg.header.fields[HeaderFields.member]
    self.calls.append((member, msg.body))
    assert timeout is not None and timeout <= 1.0, "hardwared polls every 10 s: never block on D-Bus"
    if member == self.raise_on:
      raise TimeoutError("no reply")
    if member == self.error_on:
      return new_error(msg, "org.freedesktop.NetworkManager.UnknownDevice")
    if member == "GetDeviceByIpIface":
      return new_method_return(msg, "o", (DEVICE_PATH,))
    if member == "Get":
      assert msg.header.fields[HeaderFields.path] == DEVICE_PATH
      assert msg.body == ("org.freedesktop.NetworkManager.Device", "Metered")
      return new_method_return(msg, "v", (("u", self.metered),))
    raise AssertionError(member)

  def close(self):
    self.closed = True

  def __enter__(self):
    return self

  def __exit__(self, *exc):
    self.close()


@pytest.fixture
def wifi(monkeypatch, tmp_path):
  """A device on Wi-Fi SSID, its keyfile written by the test, the default route on wlan0."""
  monkeypatch.setattr(hardware, "NM_CONNECTION_DIRS", (str(tmp_path),))
  monkeypatch.setattr(hardware, "sudo_read", lambda path: Path(path).read_text())
  monkeypatch.setattr(hardware, "wpa_supplicant_cmd", lambda cmd: {"ssid": SSID})
  monkeypatch.setattr(hardware, "get_default_route_iface", lambda: "wlan0")

  def keyfile(metered: int | None):
    line = "" if metered is None else f"metered={metered}\n"
    (tmp_path / "hotspot.nmconnection").write_text(f"[connection]\nid=hotspot\n{line}\n[wifi]\nssid={SSID}\n")
  return keyfile


def use_bus(monkeypatch, bus: FakeBus) -> FakeBus:
  monkeypatch.setattr(hardware, "open_dbus_connection", lambda *args, **kwargs: bus)
  return bus


@pytest.mark.parametrize("keyfile_value,metered", [(1, True), (2, False)])
def test_the_keyfile_still_wins_without_asking_networkmanager(monkeypatch, wifi, keyfile_value, metered):
  wifi(keyfile_value)
  bus = use_bus(monkeypatch, FakeBus(metered=1 if not metered else 2))
  assert Tici().get_network_metered(NetworkType.wifi) is metered
  assert bus.calls == []


# NMMetered: UNKNOWN 0, YES 1, NO 2, GUESS_YES 3 (Android hotspot's DHCP option 43), GUESS_NO 4
@pytest.mark.parametrize("nm_value,metered", [(0, False), (1, True), (2, False), (3, True), (4, False)])
@pytest.mark.parametrize("keyfile_value", [None, 0])
def test_an_unset_keyfile_asks_networkmanager(monkeypatch, wifi, keyfile_value, nm_value, metered):
  wifi(keyfile_value)
  bus = use_bus(monkeypatch, FakeBus(metered=nm_value))
  assert Tici().get_network_metered(NetworkType.wifi) is metered
  assert [m for m, _ in bus.calls] == ["GetDeviceByIpIface", "Get"]
  assert bus.closed


def test_an_unknown_ssid_asks_networkmanager(monkeypatch, wifi):
  monkeypatch.setattr(hardware, "wpa_supplicant_cmd", lambda cmd: {"ssid": "some other network"})
  wifi(1)
  use_bus(monkeypatch, FakeBus(metered=3))
  assert Tici().get_network_metered(NetworkType.wifi) is True


def test_the_device_is_the_default_routes_interface(monkeypatch, wifi):
  wifi(None)
  monkeypatch.setattr(hardware, "get_default_route_iface", lambda: "wlan1")
  bus = use_bus(monkeypatch, FakeBus(metered=3))
  assert Tici().get_network_metered(NetworkType.wifi) is True
  assert bus.calls[0] == ("GetDeviceByIpIface", ("wlan1",))


@pytest.mark.parametrize("bus", [
  FakeBus(error_on="GetDeviceByIpIface"),
  FakeBus(metered=3, error_on="Get"),
  FakeBus(raise_on="GetDeviceByIpIface"),
  FakeBus(metered=3, raise_on="Get"),
], ids=["device error reply", "property error reply", "timeout", "timeout on the property"])
def test_a_dbus_failure_falls_back_to_wifi_is_not_metered(monkeypatch, wifi, bus):
  wifi(None)
  use_bus(monkeypatch, bus)
  assert Tici().get_network_metered(NetworkType.wifi) is False
  assert bus.closed


def test_no_system_bus_falls_back(monkeypatch, wifi):
  wifi(None)

  def refuse(*args, **kwargs):
    raise ConnectionRefusedError("no system bus")
  monkeypatch.setattr(hardware, "open_dbus_connection", refuse)
  assert Tici().get_network_metered(NetworkType.wifi) is False


def test_wpa_supplicant_down_still_asks_networkmanager(monkeypatch, wifi):
  def down(cmd):
    raise FileNotFoundError("/run/wpa_supplicant/wlan0")
  monkeypatch.setattr(hardware, "wpa_supplicant_cmd", down)
  use_bus(monkeypatch, FakeBus(metered=3))
  assert Tici().get_network_metered(NetworkType.wifi) is True


@pytest.mark.parametrize("network_type", [NetworkType.ethernet, NetworkType.none])
def test_other_networks_never_ask(monkeypatch, wifi, network_type):
  wifi(None)
  bus = use_bus(monkeypatch, FakeBus(metered=1))
  assert Tici().get_network_metered(network_type) is False
  assert bus.calls == []
