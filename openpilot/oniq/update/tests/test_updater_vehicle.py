import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import updater
from openpilot.oniq.update.tests.fakes import FakeSM


@pytest.fixture(autouse=True)
def quick(monkeypatch):
  monkeypatch.setattr(updater, "EVIDENCE_TIMEOUT_S", 0.05)
  monkeypatch.setattr(updater.vehicle_allows, "__defaults__", (0.05,))


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path / "params"))


@pytest.mark.parametrize("sample, block", [
  ({"started": False, "ignition": False, "car_state": False, "network": "cell4G"}, None),  # desk on LTE: the toggle decides
  ({"started": True, "ignition": True, "gear": "park", "network": "wifi"}, None),          # garage Wi-Fi in P
  ({"started": True, "ignition": True, "gear": "park", "network": "wifi", "metered": True}, "ignition on without unmetered Wi-Fi"),
  ({"started": True, "ignition": True, "gear": "park", "network": "cell4G"}, "ignition on without unmetered Wi-Fi"),
  ({"started": False, "ignition": True, "gear": "park", "network": "cell4G"}, "ignition on without unmetered Wi-Fi"),  # started lags
  ({"started": True, "ignition": True, "gear": "drive", "network": "wifi"}, "car is not parked"),
  ({"started": True, "ignition": True, "gear": "park", "speed": 2.0, "network": "wifi"}, "car is not parked"),
  ({"started": False, "ignition": None, "car_state": False}, "car is not parked"),     # no panda report, not NOBOARD
])
def test_auto_fetch_block(params, sample, block):
  assert updater.auto_fetch_block(FakeSM(**sample), params) == block


def test_agnos_flash_allowed(params):
  assert updater.agnos_flash_allowed(FakeSM(started=False, ignition=False, car_state=False), params)
  assert not updater.agnos_flash_allowed(FakeSM(started=True, ignition=True, gear="drive"), params)
