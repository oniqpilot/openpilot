"""The settings that are gone since 2026-12-25 (user decision): built in, or removed with their feature. Whatever an older version left
stored changes nothing, and going back to that version still finds it."""
import ast
from pathlib import Path

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import HyundaiSafetyFlags as F
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.blinker.tests.test_piggyback import ioniq9_params
from openpilot.oniq.settings import store

# key: its default, which an older version expects
BUILT_IN = {"SmoothStop": True, "SmoothModelStop": False, "CloserLeadStop": True, "EarlyLeadDecel": True, "OniqRampBoostGate": False,
            "OniqLaneChangeLamp": True, "OniqLaneChangeIcon": True, "OniqClusterCars": True, "OniqHudExtras": False, "OniqLaneCenterBias": True,
            "OniqUpdateAuto": False, "OniqNoAutoOnMetered": True, "InitialCruiseSpeedKph": 40}
REPLACED = {"LaneChangeLeverOnly": True}  # by OniqLeverLaneChange: every comma has this one stored, chosen or not
GONE = {"OniqLeadSmooth": False, "OniqCornerRadarActivate": False, "OniqHotspotLogs": False, "OniqSignalShadow": False, "OniqPersonShadow": False}
RETIRED = BUILT_IN | GONE | REPLACED
NOT_RUN = {"logsendd.py", "process.py", "ui.py"}  # oniq/logsend: the manager no longer starts it


@pytest.fixture
def params():
  with OpenpilotPrefix():
    yield Params()


def store_all(params, value: bool):
  for key, default in RETIRED.items():
    params.put(key, value if type(default) is bool else 100 if value else 20, block=True)


def test_an_older_version_finds_what_it_stored(params):
  assert len(RETIRED) == 19
  for key, default in RETIRED.items():
    assert params.check_key(key) and params.get_default_value(key) == default, key
    assert key not in store.KEYS
  for value in (True, False):
    store_all(params, value)
    params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)  # also drops the files of keys nobody knows
    assert all(params.get(key) == (value if type(default) is bool else 100 if value else 20) for key, default in RETIRED.items())


def test_nothing_reads_them():
  root, found = Path(BASEDIR) / "openpilot", {}
  for path in root.rglob("*.py"):
    parts = path.relative_to(root).parts
    if "tests" in parts or "test" in parts or path.name.startswith("test_") or (parts[:2] == ("oniq", "logsend") and path.name in NOT_RUN):
      continue
    text = path.read_text()
    if any(key in text for key in RETIRED):
      used = {n.value for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Constant) and n.value in RETIRED}
      if used:
        found["/".join(parts)] = used
  assert found == {}


@pytest.mark.parametrize("stored", [None, False, True])
@pytest.mark.parametrize("openpilot_long", [True, False])
def test_the_car_and_the_panda_get_the_same_whatever_is_stored(params, stored, openpilot_long):
  from openpilot.selfdrive.car.card import V_CRUISE_INITIAL, Car
  params.put_bool("OpenpilotEnabledToggle", True, block=True)
  if stored is not None:
    store_all(params, stored)
  CP = ioniq9_params()
  CP.openpilotLongitudinalControl = openpilot_long
  if not openpilot_long:
    CP.safetyConfigs[-1].safetyParam &= ~int(F.CAMERA_SCC)
  CI = CarInterface(CP)
  before = CI.CP.safetyConfigs[-1].safetyParam
  car = Car(CI, interfaces[CI.CP.carFingerprint].RadarInterface(CI.CP))
  lamp = F.CANFD_SPAS_PIGGYBACK if openpilot_long else 0
  assert car.CP.safetyConfigs[-1].safetyParam == before | F.CANFD_CLUSTER_CARS | lamp
  standstill = ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_STANDSTILL_ENGAGE if openpilot_long else 0
  assert car.CP.alternativeExperience == ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_LCA_ICON | standstill
  assert car.CI.CC.lca_icon and car.CI.CC.smooth_stop.enabled and not car.CI.CS.lead_smooth.enabled
  assert V_CRUISE_INITIAL == 40
