"""What a phone may change: only registered settings, under the comma's rules, based on the stored value."""
import fcntl
import os
import stat
import tempfile
import threading
import time
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import owner
from openpilot.oniq.settings import store
from openpilot.oniq.settings.parked import ParkedParam
from openpilot.oniq.settings.registry import (BAD_VALUE, BRIDGE_OFF, BY_KEY, CAR_OFF, DISENGAGE, FOLLOW_OFF, IN_PARK, LOCKED, NOT_AVAILABLE,
                                              NEXT_IGNITION, ON_COMMA, SETTINGS, STALE)
from openpilot.oniq.update.tests.fakes import FakeSM
from openpilot.system.hardware.hardwared import take_cycle_request

OFFSET, FOLLOW, IONIQ_9 = "SpeedLimitOffsetKph", "FollowRoadSpeedLimit", "HYUNDAI_IONIQ_9"
FORBIDDEN = ("GithubSshKeys", "HioniqBridgeToken", "DoReboot", "DoUninstall", "CalibrationParams", "OnroadCycleRequested", "AccessToken")


def car_params(**fields) -> bytes:
  from opendbc.car.structs import car
  return car.CarParams.new_message(**({"carFingerprint": IONIQ_9, "openpilotLongitudinalControl": True, "brand": "hyundai"} | fields)).to_bytes()


@pytest.fixture
def params(monkeypatch):
  monkeypatch.setenv(owner.ENV, '["monitoring_off", "developer_items"]')  # every setting there is; the public ones: oniq/tests/test_public_defaults.py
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


@pytest.mark.parametrize("fields", [{}, {"openpilotLongitudinalControl": False, "alphaLongitudinalAvailable": True}])
def test_with_the_car_off_everything_but_the_comma_only_ones_changes_and_reads_back(params, fields):
  params.put("CarParamsPersistent", car_params(**fields), block=True)
  params.put_bool("AlphaLongitudinalEnabled", bool(fields), block=True)
  refused, changed = set(), set()
  for setting in SETTINGS:
    r = reader(params)
    if not setting.visible(r.ctx):
      continue
    value = another(setting, r)
    reason = change(params, setting.key, value)
    if reason == ON_COMMA:
      refused.add(setting.key)
      assert store.same(reader(params).values[setting.key], r.values[setting.key])
    else:
      assert reason is None, setting.key
      assert store.same(reader(params).values[setting.key], value), setting.key
      changed.add(setting.key)
      if setting.key == FOLLOW:  # the allowance needs it on
        params.put_bool(FOLLOW, True, block=True)
  assert refused == {"HioniqFrame"}
  assert len(changed) >= 28


def test_what_needs_openpilot_off_changes_while_driving_by_hand_and_restarts_the_drive(params):
  keys = [s.key for s in SETTINGS if s.restart and s.blocked(store.ParamsContext(engaged=True)) == DISENGAGE]
  assert set(keys) == {"OpenpilotEnabledToggle", "RecordFront", "RecordAudio", "AlphaLongitudinalEnabled"}
  params.put("CarParamsPersistent", car_params(alphaLongitudinalAvailable=True), block=True)
  for key in keys:
    driving(params, engaged=True)
    params.put_bool("OnroadCycleRequested", False, block=True)
    before = reader(params).values[key]
    assert change(params, key, not before) == DISENGAGE, key
    assert reader(params).values[key] is before and not params.get_bool("OnroadCycleRequested"), key
    driving(params)
    assert change(params, key, not before) is None, key
    assert reader(params).values[key] is not before and params.get_bool("OnroadCycleRequested"), key


def test_only_a_stored_change_of_a_restart_setting_asks_for_a_restart(params, monkeypatch):
  assert change(params, "SpeedCameraSlowdown", not reader(params).values["SpeedCameraSlowdown"]) is None
  assert change(params, "OpenpilotEnabledToggle", reader(params).values["OpenpilotEnabledToggle"]) is None  # nothing changed
  assert not params.get_bool("OnroadCycleRequested")
  driving(params)
  staged = []
  mkstemp = tempfile.mkstemp
  def full(**kwargs):  # the disk takes the value but not the request
    staged.append(kwargs)
    if len(staged) == 2:
      raise OSError("disk")
    return mkstemp(**kwargs)
  monkeypatch.setattr(store.tempfile, "mkstemp", full)
  with pytest.raises(OSError, match="disk"):
    change(params, "RecordAudio", True)
  assert not params.get_bool("RecordAudio") and not params.get_bool("OnroadCycleRequested")  # all or nothing


@pytest.mark.parametrize("stored", [None, False])
def test_a_restart_setting_and_its_request_are_stored_together_or_not_at_all(params, monkeypatch, stored):
  """A value alone: the retry finds it stored and says it worked, with no restart. A request alone: a restart for nothing."""
  if stored is not None:
    params.put_bool("RecordAudio", stored, block=True)
  path = Path(params.get_param_path("RecordAudio"))
  before = path.read_bytes() if path.exists() else None
  driving(params)
  replace = os.replace
  def refuse(name):
    def fail(source, target):
      if Path(target).name == name:
        raise OSError("disk")
      replace(source, target)
    monkeypatch.setattr(store.os, "replace", fail)
  for name in ("OnroadCycleRequested", "RecordAudio"):
    refuse(name)
    with pytest.raises(OSError, match="disk"):
      change(params, "RecordAudio", True)
    assert (path.read_bytes() if path.exists() else None) == before, name
    assert not take_cycle_request(params, engaged=False), name
    assert not list(path.parent.parent.glob(".tmp_value_*")), name
  monkeypatch.setattr(store.os, "replace", replace)
  assert change(params, "RecordAudio", True) is None
  assert params.get_bool("RecordAudio") and take_cycle_request(params, engaged=False)


def test_a_leftover_file_that_cannot_be_removed_does_not_hide_that_the_value_is_stored(params, monkeypatch):
  params.put_bool("RecordAudio", False, block=True)
  driving(params)
  unlink, left = Path.unlink, []
  def refuse(path, missing_ok=False):
    if path.name.endswith("_old"):
      left.append(path)
      raise OSError("disk")
    unlink(path, missing_ok=missing_ok)
  monkeypatch.setattr(Path, "unlink", refuse)
  assert change(params, "RecordAudio", True) is None
  assert params.get_bool("RecordAudio") and take_cycle_request(params, engaged=False)
  for path in left:
    unlink(path)
  assert len(left) == 1


def test_an_unchanged_value_needs_no_disk(params, monkeypatch):
  def full(**_):
    raise OSError("disk")
  monkeypatch.setattr(store.tempfile, "mkstemp", full)
  assert change(params, "SpeedCameraSlowdown", reader(params).values["SpeedCameraSlowdown"]) is None


@pytest.mark.parametrize("key, needs, value, reason", [("LongitudinalManeuverMode", "AlphaLongitudinalEnabled", True, NOT_AVAILABLE),
                                                       (OFFSET, FOLLOW, 5, FOLLOW_OFF), ("IsMetric", "HioniqFrame", None, BRIDGE_OFF),
                                                       ("SpeedCameraSlowdown", "AlphaLongitudinalEnabled", None, NOT_AVAILABLE)])
def test_what_a_setting_needs_was_switched_off_on_the_comma_before_the_write(params, key, needs, value, reason):
  params.put("CarParamsPersistent", car_params(alphaLongitudinalAvailable=True), block=True)
  params.put_bool("AlphaLongitudinalEnabled", True, block=True)
  params.put_bool(FOLLOW, True, block=True)
  r = reader(params)
  value = not r.values[key] if value is None else value
  assert while_waiting(params, r, key, value, {needs: b"0"}) == reason
  assert store.same(reader(params).values[key], r.values[key])


def test_car_off_settings_are_refused_with_the_car_on(params):
  driving(params)
  assert change(params, "OniqLightNotice", True) == IN_PARK
  assert change(params, "JoystickDebugMode", True) == CAR_OFF
  driving(params, engaged=True)
  assert change(params, "OpenpilotEnabledToggle", False) == DISENGAGE
  assert change(params, "SpeedCameraSlowdown", not reader(params).values["SpeedCameraSlowdown"]) is None


def test_a_setting_that_needs_another_one_says_so(params):
  params.put_bool(FOLLOW, False, block=True)
  assert change(params, OFFSET, 5) == FOLLOW_OFF
  params.put_bool("HioniqFrame", False, block=True)
  assert change(params, "HioniqRoadVideo", True) == BRIDGE_OFF


def test_unknown_drive_state_counts_as_engaged(params):
  params.remove("IsOffroad")
  params.remove("IsEngaged")
  assert change(params, "OpenpilotEnabledToggle", False) == DISENGAGE


@pytest.mark.parametrize("key", [*FORBIDDEN, "", None, 3, [], {}, "speedcameraslowdown"])
def test_nothing_outside_the_registry_is_written(params, key):
  assert store.change(params, reader(params).ctx, key, True, None) == NOT_AVAILABLE
  if isinstance(key, str) and key in FORBIDDEN and params.check_key(key):
    assert params.get(key) is None


@pytest.mark.parametrize("key,value", [
  ("SpeedCameraSlowdown", 1), ("SpeedCameraSlowdown", "1"), ("SpeedCameraSlowdown", None), ("LongitudinalPersonality", True), ("LongitudinalPersonality", 3),
  ("LongitudinalPersonality", 1.0), (OFFSET, 35), (OFFSET, 7),
  ("GsmApn", "a" * 101), ("GsmApn", "한글"), ("GsmApn", "a\nb"), ("GsmApn", " a"), ("GsmApn", 5)])
def test_values_the_comma_could_not_store_are_refused(params, key, value):
  before = reader(params).values[key]
  assert change(params, key, value) == BAD_VALUE
  assert store.same(reader(params).values[key], before)


def test_a_change_based_on_an_old_value_is_refused(params):
  params.put("LongitudinalPersonality", 2, block=True)  # on the comma
  assert change(params, "LongitudinalPersonality", 0, base=1) == STALE
  assert params.get("LongitudinalPersonality") == 2
  assert change(params, "SpeedCameraSlowdown", True, base=1) == STALE  # 1 is not True


def test_locks_and_hidden_settings(params):
  params.put_bool("RecordFrontLock", True, block=True)
  assert change(params, "RecordFront", True) == LOCKED
  params.put("CarParamsPersistent", car_params(openpilotLongitudinalControl=False, carFingerprint="HYUNDAI_KONA"), block=True)
  for key in ("SpeedCameraSlowdown", "OniqCloseUp", FOLLOW):
    assert change(params, key, True) == NOT_AVAILABLE, key
  params.put("PrimeType", 1, block=True)
  assert change(params, "GsmRoaming", True) == NOT_AVAILABLE


MERGED = {"OniqGarageSpeed": "OniqAlleySpeed", "OniqSteadyHand": "OniqSteerSmooth"}


@pytest.mark.parametrize("key,other", MERGED.items())
@pytest.mark.parametrize("stored", [(False, False), (True, False), (False, True), (True, True)])
def test_one_switch_for_two_features_sets_both_and_never_hides_one_that_is_on(params, key, other, stored):
  """An older version, or a phone with an older app, can have left only one of the two on."""
  assert {s.key: s.also for s in SETTINGS if s.also} == {k: (v,) for k, v in MERGED.items()}
  for param, value in zip((key, other), stored, strict=True):
    params.put_bool(param, value, block=True)
  shown = reader(params).values[key]
  assert shown is any(stored)
  assert change(params, key, shown) is None  # the value it already shows: nothing is written
  assert (params.get_bool(key), params.get_bool(other)) == stored
  for value in (not shown, shown):
    assert change(params, key, value) is None
    assert params.get(key) is value and params.get(other) is value
  assert change(params, other, True) == NOT_AVAILABLE  # no setting of its own any more


def test_a_merged_switch_that_could_not_be_stored_whole_shows_what_is_on(params, monkeypatch):
  replace, done = os.replace, []
  def fail_second(src, dst):
    if done:
      raise OSError("disk")
    done.append(dst)
    replace(src, dst)
  for key in MERGED:
    for param in (key, MERGED[key]):
      params.put_bool(param, True, block=True)
    done.clear()
    with monkeypatch.context() as patch:
      patch.setattr(store.os, "replace", fail_second)
      with pytest.raises(OSError, match="disk"):
        change(params, key, False)
    assert reader(params).values[key] is (params.get_bool(key) or params.get_bool(MERGED[key]))
    assert change(params, key, False) is None
    assert not params.get_bool(key) and not params.get_bool(MERGED[key])


def test_an_empty_text_clears_the_param(params):
  assert change(params, "GsmApn", "a.b") is None
  assert change(params, "GsmApn", "") is None
  assert params.get("GsmApn") is None


MODES = ("JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode")


@pytest.mark.parametrize("key", MODES)
def test_a_mode_switches_the_others_off(params, key):
  for other in MODES:
    params.put_bool(other, other != key, block=True)
  assert change(params, key, True) is None
  assert [k for k in MODES if params.get_bool(k)] == [key]


def test_a_mode_that_could_not_be_stored_leaves_no_two_on(params, monkeypatch):
  params.put_bool("LateralManeuverMode", True, block=True)
  replace = os.replace
  def fail_last(src, dst):
    if Path(dst).name == "JoystickDebugMode":
      raise OSError("disk")
    replace(src, dst)
  monkeypatch.setattr(store.os, "replace", fail_last)
  with pytest.raises(OSError, match="disk"):
    change(params, "JoystickDebugMode", True)
  assert [k for k in MODES if params.get_bool(k)] == []
  assert not list(Path(params.get_param_path()).parent.glob(".tmp_value_*"))


def test_polling_reports_only_what_changed(params):
  stamps = store.Watch(params, ("SpeedCameraSlowdown", "IsMetric"))
  assert stamps.poll() == {"SpeedCameraSlowdown", "IsMetric"}
  assert stamps.poll() == set()
  params.put_bool("SpeedCameraSlowdown", True, block=True)
  assert stamps.poll() == {"SpeedCameraSlowdown"}
  params.remove("SpeedCameraSlowdown")
  assert stamps.poll() == {"SpeedCameraSlowdown"}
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


PARK_KEYS = ("OniqLightNotice", "HioniqRoadVideo", "AdbEnabled")
CAR_OFF_KEYS = (*PARK_KEYS, *MODES)


def test_the_settings_a_phone_changes_only_with_the_car_off(params):
  r = reader(params)
  car_off = [s for s in SETTINGS if s.phone_blocked(r.ctx) is None
             and s.phone_blocked(store.ParamsContext(CP=r.ctx.CP, flags=r.ctx.flags | {FOLLOW: True})) is not None]
  assert {s.key for s in car_off} == set(CAR_OFF_KEYS)
  assert {s.key for s in car_off if s.phone_blocked(store.ParamsContext(parked=True, CP=r.ctx.CP, flags=r.ctx.flags)) is None} == set(PARK_KEYS)


@pytest.mark.parametrize("key", CAR_OFF_KEYS)
@pytest.mark.parametrize("state,allowed", [({}, True), ({"gear": "drive"}, False), ({"gear": "neutral"}, False), ({"gear": "reverse"}, False),
                                           ({"gear": "unknown"}, False), ({"speed": 0.3}, False), ({"car_age_s": 1.0}, False),
                                           ({"car_state": False}, False), ({"car_valid": False}, False), ("engaged", False)])
def test_in_park_the_phone_may_change_them(params, key, state, allowed):
  """The way of the manager and the bridge: its messages, OniqParked, the rule, the write."""
  driving(params, engaged=state == "engaged")
  sm = FakeSM(started=True, ignition=True, **({} if state == "engaged" else state))
  sm["selfdriveState"].enabled = state == "engaged"
  ParkedParam().tick(sm, params)
  value = reader(params).values[key]
  if allowed and key in PARK_KEYS:
    assert change(params, key, not value) is None
    assert reader(params).values[key] is (not value) and not params.get_bool("OnroadCycleRequested")  # nothing restarts
  else:
    assert change(params, key, not value) == (CAR_OFF if key in MODES else IN_PARK)
    assert reader(params).values[key] is value


def test_engaged_wins_over_a_parked_that_is_not_yet_withdrawn(params):
  driving(params, engaged=True)
  params.put_bool("OniqParked", True, block=True)
  assert change(params, "OniqLightNotice", True) == IN_PARK


def test_leaving_park_while_the_write_waits_for_the_lock(params):
  driving(params)
  params.put_bool("OniqParked", True, block=True)
  assert while_waiting(params, reader(params), "AdbEnabled", True, {"OniqParked": b"0"}) == IN_PARK
  assert not params.get_bool("AdbEnabled")


def test_parked_is_written_on_a_change_only_and_survives_a_failure(params, monkeypatch):
  written, put_bool = [], params.put_bool
  monkeypatch.setattr(params, "put_bool", lambda key, value, **kwargs: (written.append(value), put_bool(key, value, **kwargs)))
  parked = ParkedParam()
  for gear in ("park", "park", "drive", "drive", "park"):
    parked.tick(FakeSM(started=True, ignition=True, gear=gear), params)
  assert written == [True, False, True]
  parked.tick({}, params)  # no messages at all
  assert params.get("OniqParked") is False
  monkeypatch.setattr(params, "put_bool", lambda *_, **__: (_ for _ in ()).throw(OSError("disk")))
  parked.tick(FakeSM(started=True, ignition=True), params)
  monkeypatch.setattr(params, "put_bool", put_bool)
  parked.tick(FakeSM(started=True, ignition=True), params)  # tried again
  assert params.get("OniqParked") is True


def test_what_changes_in_park_and_waits_for_the_ignition_says_so(params):
  r = reader(params)
  key = "OniqLightNotice"
  assert BY_KEY[key].applies == NEXT_IGNITION and not BY_KEY[key].restart
  assert "after the car is turned off and on" in store.item(BY_KEY[key], r.ctx, r.values[key])["description"]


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
    assert store.change(params, r.ctx, key, not r.values[key], r.values[key]) == (CAR_OFF if key in MODES else IN_PARK)
  finally:
    stop.set()
    thread.join()
  assert shown <= {before}
  assert (path.read_bytes() if path.exists() else None) == before  # not even written back
  assert not list(path.parent.parent.glob(".tmp_value_*"))


def while_waiting(params, r, key, value, happens) -> str | None:
  """The answer to a change whose write waits for the lock while the param files change."""
  directory, answer = Path(params.get_param_path()), []
  phone = threading.Thread(target=lambda: answer.append(store.change(params, r.ctx, key, value, r.values[key])))
  with open(directory.parent / ".lock", "rb") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    phone.start()
    deadline = time.monotonic() + 5
    while not list(directory.parent.glob(".tmp_value_*")) and time.monotonic() < deadline:
      time.sleep(0.01)
    time.sleep(0.2)  # now it waits
    assert phone.is_alive()
    for name, raw in happens.items():
      (directory / name).write_bytes(raw)  # Params would wait for the lock held here
  phone.join(5)
  return answer[0]


@pytest.mark.parametrize("key", ["RecordAudio", "OpenpilotEnabledToggle"])
def test_openpilot_engaged_before_the_write_keeps_the_old_value(params, key):
  driving(params)
  r = reader(params)
  assert while_waiting(params, r, key, not r.values[key], {"IsEngaged": b"1"}) == DISENGAGE
  assert reader(params).values[key] is r.values[key] and not params.get_bool("OnroadCycleRequested")


def test_a_tap_on_the_comma_before_the_write_wins(params):
  r = reader(params)
  assert while_waiting(params, r, "LongitudinalPersonality", 0, {"LongitudinalPersonality": b"2"}) == STALE
  assert params.get("LongitudinalPersonality") == 2


def test_video_switched_off_on_the_comma_cannot_be_switched_on_again_while_driving(params):
  """The rules were looked at with the video on, when it may be switched while driving. The file says off by now."""
  params.put_bool("HioniqRoadVideo", True, block=True)
  driving(params)
  r = reader(params)
  params.put_bool("HioniqRoadVideo", False, block=True)
  assert store.change(params, r.ctx, "HioniqRoadVideo", True, False) == IN_PARK
  assert not params.get_bool("HioniqRoadVideo")


def test_the_car_turned_on_while_the_write_waits_for_the_lock(params):
  assert while_waiting(params, reader(params), "OniqLightNotice", True, {"IsOffroad": b"0"}) == IN_PARK
  assert not params.get_bool("OniqLightNotice")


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
  assert change(params, "OniqLightNotice", True) is None
  manager.join(5)
  assert seen == [(True, True)]
  assert params.get("IsOffroad") is False and params.get("OniqLightNotice") is True


def test_a_value_already_shown_counts_as_stored_when_the_directory_sync_fails(params, monkeypatch):
  fsync, failed = os.fsync, []
  def failing(fd):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
      failed.append(fd)
      raise OSError("disk")
    fsync(fd)
  monkeypatch.setattr(store.os, "fsync", failing)
  assert change(params, "OniqLightNotice", True) is None
  assert len(failed) == 1  # and not written a second time
  assert params.get("OniqLightNotice") is True


def test_a_car_off_write_that_fails_leaves_the_old_value_and_no_file(params, monkeypatch):
  def full(*_):
    raise OSError("disk")
  monkeypatch.setattr(store.os, "replace", full)
  with pytest.raises(OSError, match="disk"):  # settings_hub.py answers NOT_SAVED
    change(params, "OniqLightNotice", True)
  assert not params.get_bool("OniqLightNotice")
  assert not list(Path(params.get_param_path()).parent.glob(".tmp_value_*"))
  params.put_bool("OniqLightNotice", True, block=True)  # the lock is free again
