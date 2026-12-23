"""What a phone may change: only registered settings, under the comma's rules, based on the stored value."""
import fcntl
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.settings import store
from openpilot.oniq.settings.registry import (BAD_VALUE, BY_KEY, CAR_OFF, DISENGAGE, FOLLOW_OFF, LOCKED, NOT_AVAILABLE, NOT_SAVED, OFFROAD, ON_COMMA, READ_ONLY,
                                              SETTINGS, STALE)

OFFSET, FOLLOW, IONIQ_9 = "SpeedLimitOffsetKph", "FollowRoadSpeedLimit", "HYUNDAI_IONIQ_9"
FORBIDDEN = ("GithubSshKeys", "HioniqBridgeToken", "DoReboot", "DoUninstall", "CalibrationParams", "OnroadCycleRequested", "AccessToken")


def car_params(**fields) -> bytes:
  from opendbc.car.structs import car
  return car.CarParams.new_message(**({"carFingerprint": IONIQ_9, "openpilotLongitudinalControl": True, "brand": "hyundai"} | fields)).to_bytes()


@pytest.fixture
def params():
  with OpenpilotPrefix():
    params = Params()
    params.put("CarParamsPersistent", car_params(), block=True)
    params.put_bool("IsOffroad", True, block=True)
    params.put_bool("IsEngaged", False, block=True)
    params.put_bool("HioniqFrame", True, block=True)
    yield params


def reader(params) -> store.ParamsReader:
  out = store.ParamsReader(params)
  out.refresh()
  return out


def driving(params, engaged=False):
  params.put_bool("IsOffroad", False, block=True)
  params.put_bool("IsEngaged", engaged, block=True)


def change(params, key, value, base=...):
  r = reader(params)
  return store.change(params, r.ctx, key, value, r.values.get(key) if base is ... else base)


def another(setting, r):
  value = r.values[setting.key]
  if setting.kind == "bool":
    return not value
  if setting.kind == "choice":
    return next(v for v, _ in setting.options(r.ctx) if not store.same(v, value))
  return "internet.apn"


def test_every_registered_param_exists_with_the_kind_of_its_setting(params):
  r = reader(params)
  for setting in SETTINGS:
    assert params.check_key(setting.key), setting.key
    assert r.values[setting.key] is not None, setting.key
    assert store.valid(setting, r.ctx, r.values[setting.key]), setting.key  # the default can be put back


def test_with_the_car_off_everything_but_the_read_only_ones_changes_and_reads_back(params):
  changed = 0
  for setting in SETTINGS:
    r = reader(params)
    if not setting.visible(r.ctx):
      continue
    value = another(setting, r)
    reason = change(params, setting.key, value)
    if setting.phone == READ_ONLY:
      assert reason == ON_COMMA, setting.key
      assert store.same(reader(params).values[setting.key], r.values[setting.key])
    elif setting.key == OFFSET and not r.ctx.flag(FOLLOW):
      assert reason == FOLLOW_OFF
    else:
      assert reason is None, setting.key
      assert store.same(reader(params).values[setting.key], value), setting.key
      changed += 1
  assert changed >= 27


def test_offroad_only_settings_are_refused_with_the_car_on(params):
  driving(params)
  for setting in SETTINGS:
    if setting.phone == OFFROAD:
      r = reader(params)
      assert change(params, setting.key, another(setting, r)) == CAR_OFF, setting.key
  assert change(params, "OniqSignalShadow", True) == CAR_OFF
  driving(params, engaged=True)
  assert change(params, "OpenpilotEnabledToggle", False) == DISENGAGE
  assert change(params, "SmoothStop", not reader(params).values["SmoothStop"]) is None


def test_unknown_drive_state_counts_as_engaged(params):
  params.remove("IsOffroad")
  params.remove("IsEngaged")
  assert change(params, "OpenpilotEnabledToggle", False) == DISENGAGE


@pytest.mark.parametrize("key", [*FORBIDDEN, "", None, 3, [], {}, "smoothstop"])
def test_nothing_outside_the_registry_is_written(params, key):
  assert store.change(params, reader(params).ctx, key, True, None) == NOT_AVAILABLE
  if isinstance(key, str) and key in FORBIDDEN and params.check_key(key):
    assert params.get(key) is None


@pytest.mark.parametrize("key,value", [
  ("SmoothStop", 1), ("SmoothStop", "1"), ("SmoothStop", None), ("LongitudinalPersonality", True), ("LongitudinalPersonality", 3),
  ("LongitudinalPersonality", 1.0), (OFFSET, 35), (OFFSET, 7), ("InitialCruiseSpeedKph", 0), ("OniqUpdateAuto", 1),
  ("GsmApn", "a" * 101), ("GsmApn", "한글"), ("GsmApn", "a\nb"), ("GsmApn", " a"), ("GsmApn", 5)])
def test_values_the_comma_could_not_store_are_refused(params, key, value):
  before = reader(params).values[key]
  assert change(params, key, value) == BAD_VALUE
  assert store.same(reader(params).values[key], before)


def test_a_change_based_on_an_old_value_is_refused(params):
  params.put("LongitudinalPersonality", 2, block=True)  # on the comma
  assert change(params, "LongitudinalPersonality", 0, base=1) == STALE
  assert params.get("LongitudinalPersonality") == 2
  assert change(params, "SmoothStop", True, base=1) == STALE  # 1 is not True


def test_locks_and_hidden_settings(params):
  params.put_bool("RecordFrontLock", True, block=True)
  assert change(params, "RecordFront", True) == LOCKED
  params.put("CarParamsPersistent", car_params(openpilotLongitudinalControl=False, carFingerprint="HYUNDAI_KONA"), block=True)
  for key in ("SmoothStop", "OniqClusterCars", FOLLOW):
    assert change(params, key, True) == NOT_AVAILABLE, key
  params.put("PrimeType", 1, block=True)
  assert change(params, "GsmRoaming", True) == NOT_AVAILABLE


def test_an_empty_text_clears_the_param(params):
  assert change(params, "GsmApn", "a.b") is None
  assert change(params, "GsmApn", "") is None
  assert params.get("GsmApn") is None


def test_a_mode_switches_the_others_off(params):
  params.put_bool("LateralManeuverMode", True, block=True)
  store.put(params, BY_KEY["JoystickDebugMode"], True)
  assert params.get_bool("JoystickDebugMode") and not params.get_bool("LateralManeuverMode")


def test_polling_reports_only_what_changed(params):
  stamps = store.Watch(params, ("SmoothStop", "IsMetric"))
  assert stamps.poll() == {"SmoothStop", "IsMetric"}
  assert stamps.poll() == set()
  params.put_bool("SmoothStop", True, block=True)
  assert stamps.poll() == {"SmoothStop"}
  params.remove("SmoothStop")
  assert stamps.poll() == {"SmoothStop"}
  assert stamps.poll() == set()


def test_a_stored_value_off_the_steps_is_shown_as_it_is(params):
  params.put(OFFSET, 13, block=True)
  r = reader(params)
  item = store.item(BY_KEY[OFFSET], r.ctx, r.values[OFFSET])
  assert item["value"] == 13 and item["valueText"] == "+13 km/h"
  assert change(params, OFFSET, 15) is None


def test_a_broken_file_reads_as_the_default_like_on_the_comma(params):
  Path(params.get_param_path("LongitudinalPersonality")).write_text("broken")
  assert reader(params).values["LongitudinalPersonality"] == 1
  assert change(params, "LongitudinalPersonality", 2) is None
  assert params.get("LongitudinalPersonality") == 2


def test_a_write_the_disk_refused_is_not_called_stored(params, monkeypatch):
  monkeypatch.setattr(store, "put", lambda *_: None)
  assert change(params, "SmoothStop", not reader(params).values["SmoothStop"]) == NOT_SAVED


CAR_OFF_KEYS = ("RecordAudio", "RecordFront", "OpenpilotEnabledToggle", "OniqLaneChangeLamp", "OniqSignalShadow", "OniqCornerRadarActivate",
                "HioniqRoadVideo")


def test_the_settings_a_phone_changes_only_with_the_car_off(params):
  r = reader(params)
  car_off = [s for s in SETTINGS if s.phone != READ_ONLY and s.phone_blocked(r.ctx) is None
             and s.phone_blocked(store.ParamsContext(CP=r.ctx.CP, flags=r.ctx.flags | {FOLLOW: True})) is not None]
  assert {s.key for s in car_off} == set(CAR_OFF_KEYS)
  assert not any(s.clears for s in car_off)  # put_parked writes one param


@pytest.mark.parametrize("key", CAR_OFF_KEYS)
def test_the_car_turned_on_before_the_write_never_shows_a_car_off_value(params, key):
  r, path = reader(params), Path(params.get_param_path(key))
  before = path.read_bytes() if path.exists() else None
  driving(params)  # after the rules were looked at
  shown, stop = set(), threading.Event()
  def drive_process():
    while not stop.is_set():
      try:
        shown.add(path.read_bytes())
      except FileNotFoundError:
        shown.add(None)
  thread = threading.Thread(target=drive_process)
  thread.start()
  try:
    assert store.change(params, r.ctx, key, not r.values[key], r.values[key]) == CAR_OFF
  finally:
    stop.set()
    thread.join()
  assert shown <= {before}
  assert (path.read_bytes() if path.exists() else None) == before  # not even written back
  assert not list(path.parent.parent.glob(".tmp_value_*"))


def test_the_car_turned_on_while_the_write_waits_for_the_lock(params):
  r, directory, answer = reader(params), Path(params.get_param_path()), []
  phone = threading.Thread(target=lambda: answer.append(store.change(params, r.ctx, "RecordAudio", True, False)))
  with open(directory.parent / ".lock", "rb") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    phone.start()
    deadline = time.monotonic() + 5
    while not list(directory.parent.glob(".tmp_value_*")) and time.monotonic() < deadline:
      time.sleep(0.01)
    time.sleep(0.2)  # now it waits
    assert phone.is_alive()
    (directory / "IsOffroad").write_bytes(b"0")  # Params would wait for the lock held here
  phone.join(5)
  assert answer == [CAR_OFF]
  assert not (directory / "RecordAudio").exists()


def test_the_car_cannot_turn_on_between_the_check_and_the_write(params, monkeypatch):
  """The car turns on at the rename: Params must wait for the lock, so the setting is stored before IsOffroad changes."""
  manager = threading.Thread(target=lambda: Params().put_bool("IsOffroad", False, block=True))
  replace, seen = os.replace, []
  def while_locked(src, dst):
    manager.start()
    manager.join(0.3)
    seen.append((manager.is_alive(), params.get("IsOffroad")))
    replace(src, dst)
  monkeypatch.setattr(store.os, "replace", while_locked)
  assert change(params, "RecordAudio", True) is None
  manager.join(5)
  assert seen == [(True, True)]
  assert params.get("IsOffroad") is False and params.get("RecordAudio") is True


def test_a_value_already_shown_counts_as_stored_when_the_directory_sync_fails(params, monkeypatch):
  fsync, failed = os.fsync, []
  def failing(fd):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
      failed.append(fd)
      raise OSError("disk")
    fsync(fd)
  monkeypatch.setattr(store.os, "fsync", failing)
  assert change(params, "RecordAudio", True) is None
  assert len(failed) == 1  # and not written a second time
  assert params.get("RecordAudio") is True


def test_a_car_off_write_that_fails_leaves_the_old_value_and_no_file(params, monkeypatch):
  def full(*_):
    raise OSError("disk")
  monkeypatch.setattr(store.os, "replace", full)
  with pytest.raises(OSError, match="disk"):  # settings_hub.py answers NOT_SAVED
    change(params, "RecordAudio", True)
  assert not params.get_bool("RecordAudio")
  assert not list(Path(params.get_param_path()).parent.glob(".tmp_value_*"))
  params.put_bool("RecordAudio", True, block=True)  # the lock is free again
