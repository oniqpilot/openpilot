"""The same API over the real Params (a per-test prefix from the root conftest): the declared keys, their types and lifetimes."""

import json
import os

import pytest

from openpilot.common.params import Params, ParamKeyFlag
from openpilot.selfdrive.hioniq_setup.intro import IntroRecord
from openpilot.selfdrive.hioniq_setup.stub import TYPES
from openpilot.selfdrive.hioniq_setup.tests.rig import GOOD, HKG, OTHER, PRESET_KEYS, SMALL_LIST, WRITTEN, Rig
from openpilot.selfdrive.hioniq_setup.tests.test_setup_api import PRESETS
from openpilot.system.manager.process_config import managed_processes
from openpilot.cereal import car


def device() -> Rig:
  params = Params()
  params.put("SupportedCars", "\n".join(SMALL_LIST) + "\n")
  params.put("CarSelected3", "MOCK")
  params.put("LanguageSetting", "en")  # the manager writes the defaults at boot
  return Rig(params=params)


def test_apply_writes_the_typed_values_and_closes_the_window():
  rig = device()
  rig.params.put_bool("HioniqSetupOpen", True)
  assert rig.apply() == (200, {"ok": True, "written": WRITTEN})
  params = Params()
  assert params.get("LanguageSetting") == "main_ko"
  assert params.get("CarSelected3") == HKG
  assert params.get("CanfdHDA2") == 1
  assert params.get_bool("HioniqSetupOpen") is False
  assert rig.closed == ["applied"]


@pytest.mark.parametrize("preset", list(PRESETS))
def test_each_preset_lands_on_the_real_params_and_reads_back(preset):
  rig = device()
  assert rig.apply({**GOOD, "preset": preset})[0] == 200
  assert [Params().get(k) for k in PRESET_KEYS] == PRESETS[preset]


def test_the_stubs_param_types_are_the_real_ones():
  assert {key: Params().get_type(key) for key in TYPES} == TYPES


def test_state_and_cars_read_the_real_params():
  rig = device()
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "en", "car": None, "hda": None})
  rig.apply()
  assert rig.request("GET", "/setup/state") == (410, {"error": "done"})
  rig.record.is_done = False
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "main_ko", "car": HKG, "hda": 1})
  Params().put("CarSelected3", OTHER)
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "main_ko", "car": OTHER, "hda": None})
  assert rig.request("GET", "/setup/cars")[1]["makers"]["Kia"] == ["Kia EV6 2022"]


def test_onroad_refuses_and_writes_nothing_to_the_real_params():
  rig = device()
  Params().put_bool("IsOnroad", True)
  assert rig.apply() == (409, {"error": "onroad"})
  assert Params().get("CarSelected3") == "MOCK"
  assert Params().get("LanguageSetting") != GOOD["language"]


def test_the_window_key_is_not_persistent_and_the_gate_reads_the_real_keys():
  params = Params()
  assert params.get_bool("HioniqSetupOpen") is False
  params.put_bool("HioniqSetupOpen", True)
  params.put_bool("HioniqBridgeEnabled", True)
  gate = managed_processes["hioniq_setupd"]
  cp = car.CarParams.new_message()
  assert gate.should_run(False, params, cp) and not gate.should_run(True, params, cp)
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  assert params.get_bool("HioniqSetupOpen") is False and not gate.should_run(False, params, cp)
  params.put_bool("HioniqSetupOpen", True)
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert params.get_bool("HioniqSetupOpen") is False
  assert params.get_bool("HioniqBridgeEnabled") is True, "the bridge switch is persistent"


class SilentHdaWrite(Params):
  """Real Params whose CanfdHDA2 write never lands and reports nothing, as the native bindings drop I/O errors."""

  def put_int(self, key, val):
    if key != "CanfdHDA2":
      super().put_int(key, val)


def test_an_absent_hda_whose_write_fails_silently_is_a_500_not_a_zero():
  device()
  params = SilentHdaWrite()
  params.remove("CanfdHDA2")
  params.put_bool("HioniqSetupOpen", True)
  rig = Rig(params=params)
  status, body = rig.apply({**GOOD, "hda": 0})
  assert (status, body["bad"]) == (500, ["CanfdHDA2"])
  assert Params().get_bool("HioniqSetupOpen") is True and rig.closed == []


def test_a_nonnumeric_hda_whose_overwrite_fails_is_a_500_and_the_process_lives_on():
  device()
  params = SilentHdaWrite()
  with open(params.get_param_path("CanfdHDA2"), "wb") as f:
    f.write(b"not-a-number")
  params.put_bool("HioniqSetupOpen", True)
  rig = Rig(params=params)
  status, body = rig.apply(GOOD)
  assert (status, body["bad"]) == (500, ["CanfdHDA2"])
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "main_ko", "car": HKG, "hda": None})


def test_state_reads_a_missing_hda_on_the_real_params_as_0_for_hkg_and_null_otherwise():
  rig = device()
  params = Params()
  params.remove("CanfdHDA2")
  params.put("CarSelected3", HKG)
  assert rig.request("GET", "/setup/state")[1]["hda"] == 0
  params.put("CarSelected3", OTHER)
  assert rig.request("GET", "/setup/state")[1]["hda"] is None


def test_the_done_record_is_the_web_intros_file_and_the_web_reads_it_as_completed(tmp_path, monkeypatch):
  from openpilot.selfdrive.carrot.server.features.intro import state
  path = str(tmp_path / "state" / "intro.json")
  monkeypatch.setattr(state, "CARROT_INTRO_STATE_PATH", path)
  record = IntroRecord(path)
  assert not record.done() and state.read_intro_state()["completed"] is False
  record.mark()
  assert record.done()
  assert state.read_intro_state()["completed"] is True and state.read_intro_state()["reason"] == "hioniq_setup"
  assert state.intro_bootstrap() == {"shouldShow": False, "shouldSelectCar": True, "reason": "hioniq_setup"}

  Params().put("CarSelected3", OTHER)
  assert state.intro_bootstrap() == {"shouldShow": False, "shouldSelectCar": False, "reason": "hioniq_setup"}


@pytest.mark.parametrize("content,done", [
  (None, False), ("", False), ("{not json", False), ("[]", False), ('{"completed": false}', False),
  ('{"completed": true, "reason": "existing_install"}', True), ('{"completed": true, "reason": "skipped"}', True),
])
def test_any_completed_web_intro_counts_as_set_up_and_anything_unreadable_does_not(tmp_path, content, done):
  path = tmp_path / "intro.json"
  if content is not None:
    path.write_text(content)
  assert IntroRecord(str(path)).done() is done


def test_the_done_record_never_touches_the_webs_temp_file_even_when_the_web_writes_meanwhile(tmp_path, monkeypatch):
  from openpilot.selfdrive.hioniq_setup import intro
  path = tmp_path / "intro.json"
  web_tmp = tmp_path / "intro.json.tmp"
  web_tmp.write_text("half of the web's write")
  real_fsync = os.fsync

  def web_finishes_its_write_meanwhile(fd):
    real_fsync(fd)
    if web_tmp.exists():  # the web's own write lands while the phone's is in flight
      os.replace(web_tmp, path)
  monkeypatch.setattr(intro.os, "fsync", web_finishes_its_write_meanwhile)
  IntroRecord(str(path)).mark()
  record = json.loads(path.read_text())
  assert record["completed"] is True and record["reason"] == "hioniq_setup"
  assert sorted(p.name for p in tmp_path.iterdir()) == ["intro.json"], "no temp file is left behind"


def test_a_failed_done_write_leaves_no_temp_file_and_the_old_record(tmp_path, monkeypatch):
  from openpilot.selfdrive.hioniq_setup import intro
  path = tmp_path / "intro.json"
  (tmp_path / "intro.json.tmp").write_text("the web's")

  def full(fd):
    raise OSError("disk full")
  monkeypatch.setattr(intro.os, "fsync", full)
  with pytest.raises(OSError):
    IntroRecord(str(path)).mark()
  assert sorted(p.name for p in tmp_path.iterdir()) == ["intro.json.tmp"]
  assert (tmp_path / "intro.json.tmp").read_text() == "the web's"
