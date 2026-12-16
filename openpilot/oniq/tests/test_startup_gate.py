"""Our device goes onroad with DongleId = UnregisteredDevice (user decision 2026-12-17).

Stock v1.0 hardwared adds a `registered_device` startup condition on comma hardware, so with registration blocked
(test_registration_block.py) deviceState.started never turns True and card, controlsd and camerad never start.
We drop that one condition. This drives the real hardware_thread with the device policy and checks:
  - every other startup condition true -> started, with our DongleId
  - each remaining startup condition false on its own -> not started, and that condition is the one reported
  - the condition set is exactly the stock set minus registered_device, so an upstream bump that adds one fails here
"""
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import PropertyMock

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.parameterized import parameterized
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.common.version import terms_version, training_version
from openpilot.system.hardware import hardwared

from openpilot.oniq.tests.test_registration_block import POLICY_DONGLE_ID

STARTUP_CONDITIONS = {
  "up_to_date", "no_excessive_actuation", "not_uninstalling", "accepted_terms", "free_space",
  "completed_training", "not_driver_view", "device_temp_engageable", "not_flashing_chestnut",
}


class _Stop(BaseException):
  pass


class _FakeSubMaster:
  """pandaStates with ignition on, nothing else alive. frame starts past the onroad-cycle hold-off."""

  def __init__(self, *args, **kwargs):
    self.frame = 1000
    self.updated = defaultdict(bool, pandaStates=True)
    self.alive: defaultdict[str, bool] = defaultdict(bool)
    self.valid: defaultdict[str, bool] = defaultdict(bool)
    self.recv_time = {"pandaStates": 0.}
    msg = messaging.new_message("pandaStates", 1)
    ps = msg.pandaStates[0]
    ps.pandaType = log.PandaState.PandaType.cuatro
    ps.ignitionLine = True
    ps.harnessStatus = log.PandaState.HarnessStatus.normal
    self._msgs = {
      "pandaStates": msg.pandaStates,
      "peripheralState": messaging.new_message("peripheralState").peripheralState,
      "chestnutState": messaging.new_message("chestnutState").chestnutState,
      "selfdriveState": messaging.new_message("selfdriveState").selfdriveState,
      "gpsLocationExternal": messaging.new_message("gpsLocationExternal").gpsLocationExternal,
    }

  def update(self, timeout=0):
    self.frame += 5

  def __getitem__(self, key):
    return self._msgs[key]


def _first_device_state(mocker) -> tuple[bool, dict[str, bool] | None]:
  """Run the real hardware_thread on the comma-hardware path until its first deviceState.
  Returns (started, the startup_conditions it logged as blocking, or None)."""
  sent = []
  blocked: list[dict[str, bool]] = []

  def send(service, msg):
    sent.append(msg.deviceState.started)
    raise _Stop

  def event(name, *args, **kwargs):
    if name == "Startup blocked":
      blocked.append(dict(kwargs["startup_conditions"]))

  mocker.patch.object(hardwared.messaging, "SubMaster", _FakeSubMaster)
  mocker.patch.object(hardwared.messaging, "PubMaster", return_value=SimpleNamespace(send=send))
  mocker.patch.object(hardwared.cloudlog, "event", side_effect=event)
  # stock applies the registration gate only off PC; run as the device does (create=True: our hardwared no longer has PC)
  mocker.patch.object(hardwared, "PC", False, create=True)
  # never touch this machine's devices: no live USB state (an attached Chestnut would be flashed), no flash, no power changes
  mocker.patch.object(hardwared, "get_usb_state", return_value=[])
  flash = mocker.patch.object(hardwared.Chestnut, "flash")
  mocker.patch.object(hardwared.HARDWARE, "initialize_hardware")
  mocker.patch.object(hardwared.HARDWARE, "set_power_save")
  hardwared.prev_offroad_states.clear()
  try:
    hardwared.hardware_thread(SimpleNamespace(is_set=lambda: False), SimpleNamespace(get_nowait=_empty))
  except _Stop:
    pass
  assert len(sent) == 1
  assert not flash.called
  return sent[0], (blocked[-1] if blocked else None)


def _empty():
  raise hardwared.queue.Empty


def _hot_thermal_config():
  return SimpleNamespace(get_msg=lambda: {"cpuTempC": [hardwared.OFFROAD_DANGER_TEMP + 10.]})


# one way to make each remaining startup condition false
BLOCKERS = {
  "up_to_date": lambda p, m: p.put("Offroad_ConnectivityNeeded", {"text": "x"}, block=True),
  "no_excessive_actuation": lambda p, m: p.put("Offroad_ExcessiveActuation", {"text": "x"}, block=True),
  "not_uninstalling": lambda p, m: p.put_bool("DoUninstall", True, block=True),
  "accepted_terms": lambda p, m: p.put("HasAcceptedTerms", "0", block=True),
  "free_space": lambda p, m: m.patch.object(hardwared, "get_available_percent", return_value=1.),
  "completed_training": lambda p, m: p.put("CompletedTrainingVersion", "0", block=True),
  "not_driver_view": lambda p, m: p.put_bool("IsDriverViewEnabled", True, block=True),
  "device_temp_engageable": lambda p, m: m.patch.object(hardwared.HARDWARE, "get_thermal_config", side_effect=_hot_thermal_config),
  "not_flashing_chestnut": lambda p, m: m.patch.object(hardwared.Chestnut, "flashing", new_callable=PropertyMock, return_value=True),
}


class TestStartupGate(OpenpilotTestCase):
  def setup_method(self):
    self.params = Params()
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    self.params.put("HasAcceptedTerms", terms_version, block=True)
    self.params.put("CompletedTrainingVersion", training_version, block=True)

  def test_unregistered_device_goes_onroad(self, mocker):
    started, blocked = _first_device_state(mocker)
    assert blocked is None, f"startup blocked with only the registration policy in place: {blocked}"
    assert started

  def test_blockers_cover_every_condition(self):
    assert set(BLOCKERS) == STARTUP_CONDITIONS

  @parameterized.expand(sorted(STARTUP_CONDITIONS), names=("condition",), ids=lambda c: c)
  def test_each_other_condition_still_blocks(self, condition, mocker):
    BLOCKERS[condition](self.params, mocker)
    started, blocked = _first_device_state(mocker)
    assert not started
    assert blocked is not None
    assert set(blocked) == STARTUP_CONDITIONS, "stock startup conditions changed: review this gate"
    assert [k for k, v in blocked.items() if not v] == [condition]
