"""Our device is unregistered by policy (test_registration_block.py), so it shows no registration or pairing nags
(user request 2026-12-17: "기기 미등록 뭐 이런 게 뜨는데? 그리고 설정 마치기가 컴마 커넥트와 페어링 하면 최신 보자... 이것도 처리해야 될 것 같은데").

  - register() never raises Offroad_UnregisteredHardware ("Device not registered"), and clears a stale one
  - PrimeState raises Offroad_Pairing ("Finish setup") only on a registered device with uploads to comma.ai on, as stock does there
  - the comma four device panel hides its "pair to connect" button on an unregistered device
  - every other offroad alert still goes through: the alert params are the only source for the home cards, the alert
    icon and the alerts screen, so an alert that is never written is drawn nowhere
"""
import os
import subprocess
import sys
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.alertmanager import OFFROAD_ALERTS, set_offroad_alert
from openpilot.system.athena.registration import register

from openpilot.oniq.tests.test_registration_block import POLICY_DONGLE_ID, _no_network, _write_keys

HIDDEN = {"Offroad_UnregisteredHardware", "Offroad_Pairing"}
REGISTERED_DONGLE_ID = "0123456789abcdef"


def _shown(params: Params) -> set[str]:
  return {key for key in OFFROAD_ALERTS if params.get(key) is not None}


def _prime_state(mocker):
  from openpilot.selfdrive.ui.lib import prime_state
  mocker.patch.object(prime_state, "api_get", side_effect=_no_network)
  return prime_state.PrimeState()


def _pair_button_visible(dongle_id: str | None, uploads: bool = True) -> bool:
  """Build the real comma four device panel in a fresh process with this DongleId and report the pair button."""
  code = "\n".join([
    "import os, sys",
    "os.environ['SCALE'] = '1'",
    "os.environ['OFFSCREEN'] = '1'",
    "from openpilot.common.prefix import OpenpilotPrefix",
    "with OpenpilotPrefix():",
    "  from openpilot.common.params import Params",
    "  if sys.argv[1]:",
    "    Params().put('DongleId', sys.argv[1], block=True)",
    f"  Params().put_bool('OniqCommaUpload', {uploads}, block=True)",
    "  import raylib_nb as rl",
    "  from openpilot.system.ui.lib.application import gui_app",
    "  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)",
    "  gui_app.init_window('pair button')",
    "  from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici",
    "  print('VISIBLE', DeviceLayoutMici()._pairing_button.is_visible)",
  ])
  out = subprocess.run([sys.executable, "-c", code, dongle_id or ""], capture_output=True, text=True, env=dict(os.environ), timeout=120)
  assert out.returncode == 0, out.stderr[-3000:]
  line = next(line for line in out.stdout.splitlines() if line.startswith("VISIBLE "))
  return line.split()[1] == "True"


class TestRegistrationAlerts(OpenpilotTestCase):
  def setup_method(self):
    self.params = Params()
    self.params.put_bool("OniqCommaUpload", True, block=True)
    persist = Path(Paths.persist_root()) / "comma"
    persist.mkdir(parents=True, exist_ok=True)
    _write_keys(persist)

  def test_register_raises_no_unregistered_alert(self, mocker):
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    self.params.put_bool("OniqCommaUpload", False, block=True)
    set_offroad_alert("Offroad_UnregisteredHardware", True)  # a stale one from before this change
    mocker.patch("openpilot.system.athena.registration.api_get", side_effect=_no_network)
    # stock raises it only off PC; run as the device does
    mocker.patch("openpilot.system.athena.registration.PC", False)
    assert register() == POLICY_DONGLE_ID
    assert self.params.get("Offroad_UnregisteredHardware") is None

  def test_no_pairing_alert_while_unregistered(self, mocker):
    from openpilot.selfdrive.ui.lib.prime_state import PrimeType
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    set_offroad_alert("Offroad_Pairing", True)  # a stale one from before this change
    state = _prime_state(mocker)
    assert state.prime_type == PrimeType.UNKNOWN  # never fetched on our device
    assert self.params.get("Offroad_Pairing") is None
    state.set_type(PrimeType.UNPAIRED)
    assert self.params.get("Offroad_Pairing") is None

  def test_registered_unpaired_device_still_gets_the_pairing_alert(self, mocker):
    # stock behaviour where pairing is possible: the condition is registration, not a blanket mute
    self.params.put("DongleId", REGISTERED_DONGLE_ID, block=True)
    _prime_state(mocker)
    assert self.params.get("Offroad_Pairing") is not None

  def test_no_pairing_alert_while_uploads_are_off(self, mocker):
    self.params.put("DongleId", REGISTERED_DONGLE_ID, block=True)
    self.params.put_bool("OniqCommaUpload", False, block=True)
    _prime_state(mocker)
    assert self.params.get("Offroad_Pairing") is None

  def test_registered_device_that_becomes_unpaired_gets_the_pairing_alert(self, mocker):
    from openpilot.selfdrive.ui.lib.prime_state import PrimeType
    self.params.put("DongleId", REGISTERED_DONGLE_ID, block=True)
    self.params.put("PrimeType", int(PrimeType.NONE), block=True)  # paired, no prime
    state = _prime_state(mocker)
    assert self.params.get("Offroad_Pairing") is None
    state.set_type(PrimeType.UNPAIRED)
    assert self.params.get("Offroad_Pairing") is not None

  def test_other_offroad_alerts_still_show(self, mocker):
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    mocker.patch("openpilot.system.athena.registration.api_get", side_effect=_no_network)
    register()
    _prime_state(mocker)
    others = sorted(set(OFFROAD_ALERTS) - HIDDEN)
    for key in others:
      set_offroad_alert(key, True, extra_text="x")
    assert _shown(self.params) == set(others)
    assert {"Offroad_TemperatureTooHigh", "Offroad_ConnectivityNeeded", "Offroad_UpdateFailed"} <= set(others)

  def test_pair_button_hidden_only_while_unregistered(self):
    assert not _pair_button_visible(POLICY_DONGLE_ID)
    assert not _pair_button_visible(None)
    assert _pair_button_visible(REGISTERED_DONGLE_ID)
    assert not _pair_button_visible(REGISTERED_DONGLE_ID, uploads=False)
