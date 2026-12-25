"""The owner's comma (oniq/owner.py): his file and nothing else keeps 1.0.30's behaviour, and he is told when it cannot be read."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import owner
from openpilot.oniq.ko.event_texts import OWNER_ALERT_TEXTS
from openpilot.oniq.owner_alert import MIN_FRAMES, OWNER_LOST_ALERT, SHOW_FRAMES, OwnerAlert
from openpilot.oniq.tests.test_public_defaults import IONIQ_9, OTHER, STARTING, boot, lane_change, make_card, modeld_helper, monitor
from openpilot.selfdrive.monitoring.test_monitoring import msg_ATTENTIVE, msg_DISTRACTED
from openpilot.cereal import log

HIS = {"OniqLeverLaneChange": True, "OniqCloseUp": True, "OniqGarageSpeed": True, "OniqAlleySpeed": False, "OniqSteadyHand": True, "OniqSteerSmooth": True}
GOOD = {"version": 1, "allow": ["monitoring_off", "developer_items"], "defaults": HIS}
BAD = {
  "empty": b"", "cut": json.dumps(GOOD).encode()[:-5], "not utf-8": b"\xff\xfe", "null": b"null", "list": b"[]", "deep": b"[" * 4000,
  "long": json.dumps(GOOD).encode() + b" " * 5000,
  "version": GOOD | {"version": 2}, "version bool": GOOD | {"version": True}, "more": GOOD | {"x": 1}, "less": {"version": 1, "allow": []},
  "allow text": GOOD | {"allow": "monitoring_off"}, "allow unknown": GOOD | {"allow": ["monitoring_off", "all"]}, "allow nested": GOOD | {"allow": [[]]},
  "default unknown": GOOD | {"defaults": {"AlwaysOnDM": False}}, "default type": GOOD | {"defaults": {"OniqLeverLaneChange": 1}},
}


@pytest.fixture
def params(monkeypatch):
  monkeypatch.delenv(owner.ENV, raising=False)
  with OpenpilotPrefix():
    yield Params()
  os.environ.pop(owner.ENV, None)


def start(params, path):
  """What manager_init does with it"""
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  owner.init(params, path)
  boot(params)


def write(path, content):
  path.write_bytes(content if type(content) is bytes else json.dumps(content).encode())


@pytest.mark.parametrize("key", [*owner.DEFAULTS, owner.SEEN, owner.OFFROAD_ALERT])
def test_the_params_exist(params, key):
  assert params.check_key(key)


def test_the_manager_reads_it_before_the_defaults_and_before_any_process():
  from openpilot.system.manager import manager
  import inspect
  source = inspect.getsource(manager.manager_init)
  assert source.index("clear_all") < source.index("owner.init(params)") < source.index("get_default_value")


def test_without_a_file_nothing_is_special_and_nothing_is_said(params, tmp_path):
  os.environ[owner.ENV] = '["monitoring_off"]'  # from outside
  start(params, tmp_path / "owner.json")
  assert not any(owner.allows(name) for name in owner.ALLOW) and not owner.lost(params)
  assert params.get(owner.OFFROAD_ALERT) is None and params.get("OniqLeverLaneChange") is False


def test_his_file(params, tmp_path):
  write(tmp_path / "owner.json", GOOD)
  params.put_bool("OniqLeverLaneChange", False, block=True)  # the public default, stored by a start before the file was there
  start(params, tmp_path / "owner.json")
  assert all(owner.allows(name) for name in owner.ALLOW) and not owner.lost(params)
  assert params.get("OniqLeverLaneChange") is True and params.get(owner.OFFROAD_ALERT) is None
  params.put_bool("OniqLeverLaneChange", False, block=True)  # now his own choice
  start(params, tmp_path / "owner.json")
  assert params.get("OniqLeverLaneChange") is False


@pytest.mark.parametrize("content", [None, *BAD.values()], ids=["gone", *BAD])
def test_a_lost_or_broken_file_is_public_and_is_told(params, tmp_path, content):
  path = tmp_path / "owner.json"
  write(path, GOOD)
  start(params, path)
  path.unlink() if content is None else write(path, content)
  start(params, path)
  assert owner.ENV not in os.environ and not any(owner.allows(name) for name in owner.ALLOW)
  assert owner.lost(params) and "Driver monitoring is on" in params.get(owner.OFFROAD_ALERT)["text"]
  assert params.get("OniqLeverLaneChange") is True  # stored as his choice, and one everybody has
  write(path, GOOD)
  start(params, path)
  assert not owner.lost(params) and params.get(owner.OFFROAD_ALERT) is None


@pytest.mark.parametrize("content", BAD.values(), ids=BAD)
def test_a_broken_file_from_the_start_is_public(params, tmp_path, content):
  write(tmp_path / "owner.json", content)
  start(params, tmp_path / "owner.json")
  assert not any(owner.allows(name) for name in owner.ALLOW)


def test_an_unreadable_file_is_public(params, tmp_path):
  (tmp_path / "owner.json").mkdir()
  start(params, tmp_path / "owner.json")
  assert not any(owner.allows(name) for name in owner.ALLOW)


@pytest.mark.parametrize("value", ["", "x", "1", '"monitoring_off"', "null", '{"monitoring_off": 1}'])
def test_a_strange_environment_is_public(monkeypatch, value):
  monkeypatch.setenv(owner.ENV, value)
  assert not owner.allows(owner.MONITORING_OFF)


def as_owner(params, tmp_path):
  write(tmp_path / "owner.json", GOOD)
  start(params, tmp_path / "owner.json")


def test_monitoring_off_is_off_for_him(params, tmp_path):
  as_owner(params, tmp_path)
  params.put_bool("AlwaysOnDM", False, block=True)
  sent = monitor([(3, msg_ATTENTIVE, True), (15, msg_DISTRACTED, True)])
  assert all(s.alertLevel == log.DriverMonitoringState.AlertLevel.none and not s.lockout and not s.noResponseForceDecel for s in sent)
  params.put_bool("AlwaysOnDM", True, block=True)
  sent = monitor([(3, msg_ATTENTIVE, False), (15, msg_DISTRACTED, False)])
  assert all(s.alwaysOn for s in sent) and sent[-1].alertLevel != log.DriverMonitoringState.AlertLevel.none


def test_his_lane_change_starts_by_the_signal(params, tmp_path):
  as_owner(params, tmp_path)
  assert lane_change(modeld_helper(IONIQ_9), 25, nudge=False) == STARTING
  assert lane_change(modeld_helper(IONIQ_9), 60, nudge=False) == STARTING
  assert lane_change(modeld_helper(OTHER), 60, nudge=False) != STARTING


def test_his_card(params, tmp_path):
  as_owner(params, tmp_path)
  params.put_bool("OpenpilotEnabledToggle", True, block=True)
  card = make_card()
  assert card.hides_unwatched and card.standstill_steer is card.CI.CC.standstill_steer and card.CI.CC.driver_watched


SETTINGS = """
import json
from openpilot.oniq.settings.registry import BY_KEY
from openpilot.oniq.settings.store import ParamsContext
from types import SimpleNamespace as NS
ctx = ParamsContext(CP=NS(carFingerprint="HYUNDAI_IONIQ_9"), has_long=True)
keys = ("JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode", "StandstillSteerTest")
print(json.dumps([BY_KEY["AlwaysOnDM"].title, BY_KEY["AlwaysOnDM"].description, [BY_KEY[k].visible(ctx) for k in keys]]))
"""


@pytest.mark.parametrize("env,title,text,shown", [
  ('["monitoring_off", "developer_items"]', "Driver Monitoring Alerts", "Turning this off also disables", True),
  ("", "always-on driver monitor", "Monitor the driver even when openpilot is not engaged.", False)])
def test_the_settings_say_what_the_switch_does_here(env, title, text, shown):
  out = subprocess.run([sys.executable, "-c", SETTINGS], cwd=BASEDIR, env=os.environ | {owner.ENV: env}, capture_output=True, text=True, check=True)
  got = json.loads(out.stdout.splitlines()[-1])
  assert got[0] == title and text in got[1] and got[2] == [shown] * 4


def test_the_notice():
  from openpilot.selfdrive.selfdrived.events import EmptyAlert, Priority
  assert (OWNER_LOST_ALERT.alert_text_1, OWNER_LOST_ALERT.alert_text_2) == OWNER_ALERT_TEXTS
  assert all(OwnerAlert(False).update(False, EmptyAlert) is EmptyAlert for _ in range(10))

  alert = OwnerAlert(True)
  assert [alert.update(False, EmptyAlert) is OWNER_LOST_ALERT for _ in range(SHOW_FRAMES + 100)] == [True] * SHOW_FRAMES + [False] * 100
  alert = OwnerAlert(True)  # he engages at once
  assert [alert.update(True, EmptyAlert) is OWNER_LOST_ALERT for _ in range(MIN_FRAMES + 100)] == [True] * MIN_FRAMES + [False] * 100
  assert alert.update(False, EmptyAlert) is EmptyAlert  # once, not after every stop

  alert, urgent = OwnerAlert(True), NS(priority=Priority.HIGHEST, visual_alert=OWNER_LOST_ALERT.visual_alert)
  assert all(alert.update(False, urgent) is urgent for _ in range(SHOW_FRAMES * 2))
  assert alert.update(False, EmptyAlert) is OWNER_LOST_ALERT  # it waited
