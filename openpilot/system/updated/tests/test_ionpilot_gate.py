"""updated's loop with the ionpilot gate and the request handshake: main() with git, the overlay and signals faked.

The pick and the requests are real params (the per-test prefix): the slot UpdaterTargetBranch, the adopted
IonpilotTargetBranch, IonpilotCheckedPick, IonpilotUpdateRequest and IonpilotUpdaterPass. A signal is the stock
handler's effect: user_request set and the event set.
"""
import subprocess
import threading
import time

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.hioniq.update_policy import adopt_target
from openpilot.system.updated import updated
from openpilot.system.updated.updated import UserRequest

LTS, BETA = "ionpilot", "ionpilot-beta"


class _Stop(Exception):
  pass


class FakeUpdater:
  """Updater with git faked: the pick is adopted and resolved from the real params, like the real one."""

  def __init__(self):
    self.params = Params()
    self.checks = 0
    self.fetches = 0
    self.missing: set[str] = set()   # branches the remote lacks
    self.during_check = lambda: None
    self.during_init = lambda: None
    self.after_begin = lambda: None  # right after begin_pass froze the pick
    self.pass_adopted = None
    self.target_branch = LTS
    self.passes: list[dict] = []     # per finished pass: pick, fetched
    self.published: list[tuple[bool, int]] = []
    self.device_map = {}
    self.download_needed = True  # the remote commit is neither installed nor staged

  def resolve_now(self) -> str:
    adopted = self.params.get("IonpilotTargetBranch") or LTS
    return self.device_map.get(adopted, adopted)

  def begin_pass(self) -> str:
    adopt_target(self.params)
    self.pass_adopted = self.params.get("IonpilotTargetBranch")
    self.target_branch = self.resolve_now()
    self.after_begin()
    return self.target_branch

  @property
  def target_on_remote(self) -> bool:
    return self.target_branch not in self.missing

  def set_params(self, *args):
    pass

  def publish_pass(self, checked: bool, done: int):
    self.published.append((checked, done))
    self.params.put("IonpilotUpdaterPass", {"done": done, "pick": self.target_branch, "ok": checked, "remote": None})

  def check_for_update(self):
    self.checks += 1
    self.passes.append({"pick": self.target_branch, "fetched": False})
    self.during_check()

  def fetch_update(self):
    self.fetches += 1
    self.auto_flag_at_fetch = self.params.get_bool("IonpilotAutoFetch")
    if getattr(self, "fail_fetch", False):
      raise subprocess.CalledProcessError(1, ["git", "fetch"], "offline")
    self.passes[-1]["fetched"] = True
    self.taken_at_fetch = self.params.get("IonpilotUpdateTaken")

  @property
  def fetched_in(self) -> list[int]:
    return [i + 1 for i, p in enumerate(self.passes) if p["fetched"]]


def run_main(monkeypatch, tmp_path, fake: FakeUpdater | None = None, passes: int = 1, request: int = UserRequest.NONE,
             during_sleep=lambda n, wait: None, checks: int | None = None, vehicle_ok=lambda: True) -> FakeUpdater:
  """main() until `passes` real passes have finished (the first loop only waits for the clock, as stock)."""
  fake = fake or FakeUpdater()

  class FakeWait:
    def __init__(self):
      self.ready_event = threading.Event()
      self.user_request = request
      self.sleeps = 0
      self.wakes: list[bool | None] = []
      self.waits: list[float] = []
      fake.wait = self

    def sleep(self, t, wake=None):
      self.sleeps += 1
      self.waits.append(t)
      during_sleep(self.sleeps, self)
      self.wakes.append(wake() if wake is not None else None)
      if self.sleeps == passes + 1:
        raise _Stop

  def init_overlay():
    fake.during_init()

  monkeypatch.setattr(updated, "LOCK_FILE", str(tmp_path / "lock"))
  monkeypatch.setattr(updated, "init_overlay", init_overlay)
  monkeypatch.setattr(updated, "set_consistent_flag", lambda consistent: None)
  monkeypatch.setattr(updated, "system_time_valid", lambda: True)
  monkeypatch.setattr(updated, "Updater", lambda: fake)
  monkeypatch.setattr(updated, "WaitTimeHelper", FakeWait)
  monkeypatch.setattr(updated, "auto_fetch_block", lambda: None if vehicle_ok() else "car is not parked")
  with pytest.raises(_Stop):
    updated.main()
  assert fake.checks == (passes if checks is None else checks)
  return fake


def run_one_pass(monkeypatch, tmp_path, request: int, fake: FakeUpdater | None = None) -> FakeUpdater:
  return run_main(monkeypatch, tmp_path, fake=fake, request=request)


def set_rules(mode: int, metered: bool, toggle: bool | None):
  params = Params()
  params.put("IonpilotUpdateMode", mode)
  params.put_bool("NetworkMetered", metered)
  if toggle is not None:
    params.put_bool("IonpilotNoAutoOnMetered", toggle)


def lts_checked():
  """LTS picked and checked before: automatic passes download it (auto mode, Wi-Fi)."""
  set_rules(0, False, True)
  params = Params()
  params.put("UpdaterTargetBranch", LTS)
  params.put("IonpilotTargetBranch", LTS)
  params.put("IonpilotCheckedPick", LTS)


def request(kind: str, pick: str) -> int:
  params = Params()
  last = params.get("IonpilotUpdateRequest")
  rid = (last["id"] if isinstance(last, dict) and isinstance(last.get("id"), int) else 0) + 1
  params.put("IonpilotUpdateRequest", {"id": rid, "kind": kind, "pick": pick})
  return rid


def signal(wait, kind=UserRequest.CHECK):
  wait.user_request = kind
  wait.ready_event.set()


# --- the C4 gate on a scheduled pass, and the stock signals


@pytest.mark.parametrize("mode,metered,toggle,fetches", [
  (0, False, True, 1),
  (0, True, True, 0),
  (0, True, None, 0),  # unset: the default (on) applies, before the manager has written it
  (0, True, False, 1),
  (1, False, True, 0),
  (1, False, False, 0),
  (1, True, False, 0),
])
def test_the_automatic_pass_follows_the_gate(monkeypatch, tmp_path, mode, metered, toggle, fetches):
  set_rules(mode, metered, toggle)
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.NONE).fetches == fetches


@pytest.mark.parametrize("mode,metered", [(1, False), (0, True), (1, True)])
def test_the_users_fetch_always_downloads(monkeypatch, tmp_path, mode, metered):
  set_rules(mode, metered, True)
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.FETCH).fetches == 1


@pytest.mark.parametrize("mode,metered", [(1, False), (0, True), (1, True)])
def test_the_users_fetch_request_always_downloads(monkeypatch, tmp_path, mode, metered):
  set_rules(mode, metered, True)
  fake = run_main(monkeypatch, tmp_path, during_sleep=lambda n, wait: n == 1 and request("fetch", LTS))
  assert fake.fetches == 1


def test_a_users_check_never_downloads(monkeypatch, tmp_path):
  set_rules(0, False, True)
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.CHECK).fetches == 0
  fake = run_main(monkeypatch, tmp_path, during_sleep=lambda n, wait: n == 1 and request("check", LTS))
  assert fake.fetches == 0


def test_no_forced_fetch_after_three_days_while_a_rule_applies(monkeypatch, tmp_path):
  Params().remove("UpdaterLastFetchTime")  # never fetched: stock would force a fetch on a metered network
  for mode, metered in ((1, False), (0, True)):
    set_rules(mode, metered, True)
    assert run_one_pass(monkeypatch, tmp_path, UserRequest.NONE).fetches == 0


def test_no_adopted_pick_auto_pass_fetches_as_stock(monkeypatch, tmp_path):
  """Never picked: the checked-out branch, and the first automatic pass downloads as stock did."""
  set_rules(0, False, True)
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.NONE).fetched_in == [1]


# --- gate r3 finding 2: the first pass for a new pick never downloads by itself, whatever the signal order


def _pick_beta(wait, with_request: bool = True, with_signal: bool = True):
  Params().put("UpdaterTargetBranch", BETA)
  if with_request:
    request("check", BETA)
  if with_signal:
    signal(wait)


ORDERS = ["before the clear", "between the clear and the read", "after the read", "no signal (carrot web)",
          "adopted before the first-run wait", "a fresh boot with no pass record"]


@pytest.mark.parametrize("order", ORDERS)
def test_first_auto_pass_for_a_new_pick_never_fetches(monkeypatch, tmp_path, order):
  lts_checked()
  fake = FakeUpdater()

  def during_sleep(n, wait):
    if order == "before the clear" and n == 2:  # after pass 1, before pass 2 starts
      _pick_beta(wait)
  if order == "between the clear and the read":
    fake.during_init = lambda: fake.checks == 1 and _pick_beta(fake.wait)  # pass 2 adopted LTS already
  elif order == "after the read":
    fake.during_check = lambda: fake.checks == 2 and _pick_beta(fake.wait)
  elif order == "no signal (carrot web)":
    fake.during_check = lambda: fake.checks == 2 and _pick_beta(fake.wait, with_request=False, with_signal=False)
  elif order == "adopted before the first-run wait":
    Params().put("UpdaterTargetBranch", BETA)  # carrot web while updated was stopped (onroad)
  elif order == "a fresh boot with no pass record":
    Params().put("UpdaterTargetBranch", BETA)  # the manager adopted beta last boot; no check for it finished
    Params().put("IonpilotTargetBranch", BETA)
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=5, during_sleep=during_sleep)
  picks = [p["pick"] for p in fake.passes]
  assert BETA in picks
  first_beta = picks.index(BETA)
  assert not fake.passes[first_beta]["fetched"], "the first beta pass only checks"
  assert not any(p["fetched"] for p in fake.passes[1:first_beta]), "the LTS pass the pick interrupted downloads nothing"
  assert all(p["pick"] == BETA for p in fake.passes[first_beta:])
  assert fake.passes[-1] == {"pick": BETA, "fetched": True}, "once beta is checked, automatic passes download it"


def test_pick_during_fetch_check_skips_fetch_and_next_pass_checks(monkeypatch, tmp_path):
  """Picked while the pass checks LTS: that pass downloads nothing (LTS stays staged), the next checks beta."""
  lts_checked()
  fake = FakeUpdater()
  fake.during_check = lambda: fake.checks == 1 and _pick_beta(fake.wait, with_request=False, with_signal=False)
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=2)
  assert fake.passes == [{"pick": LTS, "fetched": False}, {"pick": BETA, "fetched": False}]
  assert fake.wait.wakes[1] is True, "the sleep after pass 1 ends at once: the pick moved"


def test_request_after_read_runs_next_pass_and_is_not_lost(monkeypatch, tmp_path):
  set_rules(1, False, True)  # manual: only the user's download fetches
  fake = FakeUpdater()

  def tap():
    if fake.checks == 1:
      request("fetch", LTS)  # 받기 while pass 1 checks; its wake signal is lost
  fake.during_check = tap
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=2)
  assert fake.wait.wakes[1] is True, "the waiting request ends the sleep without any signal"
  assert fake.fetched_in == [2]
  assert fake.published == [(True, 0), (True, 1)]


def test_fetch_request_for_a_stale_pick_only_checks(monkeypatch, tmp_path):
  """받기 was shown for LTS; beta was picked before the pass ran: no download of a branch the user was not shown."""
  set_rules(1, False, True)
  Params().put("IonpilotTargetBranch", BETA)
  Params().put("IonpilotCheckedPick", BETA)
  fake = run_main(monkeypatch, tmp_path, during_sleep=lambda n, wait: n == 1 and request("fetch", LTS))
  assert fake.fetches == 0 and fake.published == [(True, 1)]


def test_wake_signal_after_read_causes_a_check_not_a_second_fetch(monkeypatch, tmp_path):
  """The UI writes the request, then SIGUSR1. A signal landing after the pass read the request brings one extra pass:
  a check, never a second download."""
  set_rules(1, False, True)
  fake = FakeUpdater()
  fake.during_check = lambda: fake.checks == 1 and signal(fake.wait)
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=2, during_sleep=lambda n, wait: n == 1 and request("fetch", LTS))
  assert fake.fetched_in == [1]


def test_sleep_slice_wakes_on_adopted_change_without_signal(monkeypatch, tmp_path):
  lts_checked()

  def carrot_web(n, wait):
    if n == 2:
      Params().put("UpdaterTargetBranch", BETA)
      adopt_target(Params())  # the manager loop
  fake = run_main(monkeypatch, tmp_path, passes=1, during_sleep=carrot_web)
  assert fake.wait.wakes == [False, True]


@pytest.mark.parametrize("adopted,device_map", [(None, {}), ("release3", {"release3": "release-tizi"})])
def test_no_adopted_pick_does_not_wake_the_sleep(monkeypatch, tmp_path, adopted, device_map):
  """No change, no wake: not when nothing was ever picked, nor when the device maps the pick (tizi, release3)."""
  set_rules(0, False, True)
  if adopted:
    Params().put("IonpilotTargetBranch", adopted)
  fake = FakeUpdater()
  fake.device_map = device_map
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=2)
  assert fake.wait.wakes == [False, False, False]


def test_the_real_sleep_returns_when_woken_or_after_its_time(monkeypatch):
  monkeypatch.setattr(updated, "SLEEP_SLICE_S", 0.01)
  helper = updated.WaitTimeHelper()
  calls = []
  start = time.monotonic()
  helper.sleep(30, wake=lambda: calls.append(1) or len(calls) >= 3)
  assert time.monotonic() - start < 5 and len(calls) == 3
  start = time.monotonic()
  helper.sleep(0.05, wake=lambda: False)
  assert 0.04 <= time.monotonic() - start < 5
  helper.ready_event.set()
  start = time.monotonic()
  helper.sleep(30, wake=lambda: False)
  assert time.monotonic() - start < 5, "a signal still ends the sleep at once"


def test_first_run_wait_wakes_for_a_request(monkeypatch, tmp_path):
  set_rules(1, False, True)
  fake = run_main(monkeypatch, tmp_path, during_sleep=lambda n, wait: n == 1 and request("fetch", LTS))
  assert fake.wait.wakes[0] is True
  assert fake.fetched_in == [1] and fake.published == [(True, 1)]


def test_a_tap_between_updated_restart_and_its_handlers_is_served(monkeypatch, tmp_path):
  """Gate r4 item 3: updated restarted (offroad again), the screen still shows the offer, 받기 is tapped before the new
  updated installed its signal handlers. Its request is newer than the last published pass, so it is served; requests
  are cleared at every manager start, so replaying one from this session is right."""
  set_rules(1, False, True)  # manual: only the user's download fetches
  Params().put("IonpilotUpdaterPass", {"done": 1, "pick": LTS, "ok": True, "remote": None})
  request("check", LTS)  # id 1: the pass published it
  request("fetch", LTS)  # id 2: the tap, its wake lost
  fake = run_main(monkeypatch, tmp_path)
  assert fake.fetched_in == [1] and fake.published == [(True, 2)]


def test_a_taken_request_is_recorded_before_the_check_and_any_fetch(monkeypatch, tmp_path):
  set_rules(1, False, True)
  fake = FakeUpdater()
  seen = []
  fake.during_check = lambda: seen.append((Params().get("IonpilotUpdateTaken"), Params().get("UpdaterState")))
  fake = run_main(monkeypatch, tmp_path, fake=fake, during_sleep=lambda n, wait: n == 1 and request("fetch", LTS))
  assert seen == [(1, "checking...")], "taken while the pass shows it is busy, before it checks"
  assert fake.taken_at_fetch == 1


def test_the_screen_never_sees_a_taken_request_while_updated_looks_idle(monkeypatch, tmp_path):
  """The screen ends a taken tap once updated is idle: the busy state goes first, then the taken id."""
  set_rules(1, False, True)
  at_take = []

  class Spy:
    def __init__(self):
      self._params = Params()

    def __getattr__(self, name):
      return getattr(self._params, name)

    def put(self, key, value):
      if key == "IonpilotUpdateTaken":
        at_take.append(self._params.get("UpdaterState"))
      self._params.put(key, value)
  monkeypatch.setattr(updated, "Params", Spy)
  run_main(monkeypatch, tmp_path, during_sleep=lambda n, wait: n == 1 and request("check", LTS))
  assert at_take == ["checking..."]


def test_r5_a_taken_then_interrupted_download_is_not_replayed_on_a_metered_network(monkeypatch, tmp_path):
  """Gate r5: 받기 (id 2) was taken and the download started; going onroad killed updated before it published. Offroad
  again, on a phone hotspot: the restarted updated does not download by itself; the user taps 받기 again."""
  set_rules(0, True, True)  # automatic, metered, no automatic download on mobile data
  Params().put("IonpilotUpdaterPass", {"done": 1, "pick": LTS, "ok": True, "remote": None})
  request("check", LTS)
  request("fetch", LTS)
  Params().put("IonpilotUpdateTaken", 2)
  fake = run_main(monkeypatch, tmp_path)
  assert fake.fetches == 0 and fake.published == [(True, 2)]


def test_r4_a_tap_not_yet_taken_is_served_after_restart_on_a_metered_network(monkeypatch, tmp_path):
  set_rules(0, True, True)
  Params().put("IonpilotUpdaterPass", {"done": 1, "pick": LTS, "ok": True, "remote": None})
  Params().put("IonpilotUpdateTaken", 1)
  request("check", LTS)
  request("fetch", LTS)  # id 2: tapped while updated restarted, never taken
  fake = run_main(monkeypatch, tmp_path)
  assert fake.fetched_in == [1] and fake.published == [(True, 2)]


def test_a_request_already_published_is_not_replayed_after_restart(monkeypatch, tmp_path):
  """The pass that served 받기 published its id; updated restarts (onroad and back): no second download."""
  set_rules(1, False, True)
  request("fetch", LTS)
  Params().put("IonpilotUpdaterPass", {"done": 1, "pick": LTS, "ok": True, "remote": None})
  fake = run_main(monkeypatch, tmp_path)
  assert fake.fetches == 0 and fake.published == [(True, 1)]


def test_a_pick_adopted_right_after_the_pass_froze_its_own_still_wakes(monkeypatch, tmp_path):
  """Gate r4 item 2: the pass froze LTS; beta is picked and adopted by the manager before the pass reads anything
  else; the wake signal is lost. The pass downloads nothing, and the sleep after it ends at once (not 90 minutes) so the
  next pass checks beta."""
  lts_checked()
  fake = FakeUpdater()

  def pick_beta_after_freeze():
    if fake.checks == 1:  # pass 2
      Params().put("UpdaterTargetBranch", BETA)
      adopt_target(Params())  # the manager loop
  fake.after_begin = pick_beta_after_freeze
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=3)
  assert [p["pick"] for p in fake.passes] == [LTS, LTS, BETA]
  assert not fake.passes[1]["fetched"] and not fake.passes[2]["fetched"]
  assert fake.wait.wakes[2] is True, "the sleep after the LTS pass ends at once"


def test_checked_pick_survives_updated_restart(monkeypatch, tmp_path):
  lts_checked()
  first = run_main(monkeypatch, tmp_path, during_sleep=lambda n, wait: n == 1 and Params().put("UpdaterTargetBranch", BETA))
  assert first.passes == [{"pick": BETA, "fetched": False}]
  assert Params().get("IonpilotCheckedPick") == BETA
  again = run_main(monkeypatch, tmp_path)  # updated restarted (onroad and back)
  assert again.passes == [{"pick": BETA, "fetched": True}]


def test_checked_pick_not_written_on_a_failed_check(monkeypatch, tmp_path):
  lts_checked()
  Params().put("UpdaterTargetBranch", BETA)
  fake = FakeUpdater()

  def offline():
    raise subprocess.CalledProcessError(128, ["git", "ls-remote"], "fatal: unable to access")
  fake.during_check = offline
  run_main(monkeypatch, tmp_path, fake=fake)
  assert Params().get("IonpilotCheckedPick") == LTS
  assert fake.published == [(False, 0)]


@pytest.mark.parametrize("request_", [UserRequest.NONE, UserRequest.FETCH])
def test_a_channel_missing_on_the_remote_is_never_fetched(monkeypatch, tmp_path, request_):
  set_rules(0, False, True)
  fake = FakeUpdater()
  fake.missing = {LTS}
  assert run_one_pass(monkeypatch, tmp_path, request_, fake=fake).fetches == 0


def test_every_finished_pass_is_published(monkeypatch, tmp_path):
  set_rules(1, False, True)
  assert run_main(monkeypatch, tmp_path, passes=2).published == [(True, 0), (True, 0)]


def test_updater_stays_busy_until_it_publishes_the_result(monkeypatch, tmp_path):
  set_rules(1, False, True)
  fake = FakeUpdater()
  published_while = []
  publish = fake.publish_pass

  def capture_state(checked, done):
    published_while.append(fake.params.get("UpdaterState"))
    publish(checked, done)

  monkeypatch.setattr(fake, "publish_pass", capture_state)
  run_main(monkeypatch, tmp_path, fake=fake, during_sleep=lambda n, wait: n == 1 and request("check", LTS))
  assert published_while == ["checking..."]
  assert fake.params.get("IonpilotUpdaterPass")["done"] == 1
  assert fake.params.get("UpdaterState") == "idle"


def test_a_failed_check_is_published_as_not_checked(monkeypatch, tmp_path):
  set_rules(1, False, True)
  fake = FakeUpdater()

  def offline():
    raise subprocess.CalledProcessError(128, ["git", "ls-remote"], "fatal: unable to access")
  fake.during_check = offline
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.CHECK, fake=fake).published == [(False, 0)]


def test_a_git_failure_reading_the_pick_is_a_failed_pass_not_a_crash(monkeypatch, tmp_path):
  set_rules(1, False, True)
  fake = FakeUpdater()
  calls = []
  real_begin = fake.begin_pass

  def broken_begin():
    calls.append(1)
    if len(calls) == 2:  # the first real pass (the first iteration only waits for the clock)
      raise subprocess.CalledProcessError(128, ["git", "rev-parse"], "fatal: not a git repository")
    return real_begin()
  fake.begin_pass = broken_begin
  run_main(monkeypatch, tmp_path, fake=fake, passes=2, checks=1)
  assert [ok for ok, _ in fake.published] == [False, True]


@pytest.mark.parametrize("allowed,published", [(False, True), (True, True), (True, False)])
def test_os_flash_requires_fresh_park_admission(monkeypatch, allowed, published):
  from types import SimpleNamespace
  from openpilot.cereal import messaging
  from openpilot.system.hardware.tici import agnos

  calls = []
  params = Params()
  monkeypatch.setattr(updated.HARDWARE, "get_os_version", lambda: "old")
  monkeypatch.setattr(updated, "run", lambda *_: "new\nmanifest.json")
  monkeypatch.setattr(updated, "set_consistent_flag", lambda _: None)
  monkeypatch.setattr(updated, "set_offroad_alert", lambda key, active: params.put(key, {"text": "OS"}) if active and published else params.remove(key))
  sm = SimpleNamespace(update=lambda timeout: calls.append(("sample", timeout)))
  monkeypatch.setattr(messaging, "SubMaster", lambda services: sm)
  def admission(sample, _params):
    assert sample is sm and params.get("Offroad_NeosUpdate") is not None
    calls.append(("sample", 1000))
    return allowed
  monkeypatch.setattr(updated, "agnos_installation_allowed", admission)
  monkeypatch.setattr(agnos, "get_target_slot_number", lambda: 1)
  monkeypatch.setattr(agnos, "flash_agnos_update", lambda *_: calls.append("flash"))
  if allowed and published:
    updated.handle_agnos_update()
  else:
    with pytest.raises(RuntimeError, match="주차해야 합니다" if published else "설치 상태를 기록할 수 없습니다"):
      updated.handle_agnos_update()
  assert calls == ([("sample", 1000)] + (["flash"] if allowed else []) if published else [])
  assert params.get("Offroad_NeosUpdate") is None


# --- automatic download in the garage: nothing new is not re-downloaded, never while driving, a check is followed up


def release_checked():
  """Auto mode on Wi-Fi, the release channel picked and checked: the next automatic pass downloads."""
  set_rules(0, False, True)
  params = Params()
  for key in ("UpdaterTargetBranch", "IonpilotTargetBranch", "IonpilotCheckedPick"):
    params.put(key, "release")


def test_an_automatic_pass_downloads_when_nothing_blocks_it(monkeypatch, tmp_path):
  """The positive control for the rows below."""
  release_checked()
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.NONE).fetches == 1


def test_an_automatic_pass_with_nothing_new_does_not_redownload(monkeypatch, tmp_path):
  """The remote commit already runs or is staged: stock re-finalized it (the staged build gone meanwhile)."""
  release_checked()
  fake = FakeUpdater()
  fake.download_needed = False
  assert run_one_pass(monkeypatch, tmp_path, UserRequest.NONE, fake=fake).fetches == 0


def test_the_users_fetch_downloads_even_with_nothing_new_and_while_driving(monkeypatch, tmp_path):
  release_checked()
  fake = FakeUpdater()
  fake.download_needed = False
  fake = run_main(monkeypatch, tmp_path, fake=fake, request=UserRequest.FETCH, vehicle_ok=lambda: False)
  assert fake.fetches == 1


def test_no_automatic_download_while_the_car_is_not_parked(monkeypatch, tmp_path):
  """A live update screen keeps updated running while driving: its automatic pass downloads nothing."""
  release_checked()
  asked = []
  def vehicle_ok():
    asked.append(True)
    return False
  fake = run_main(monkeypatch, tmp_path, vehicle_ok=vehicle_ok)
  assert fake.fetches == 0 and asked == [True]
  assert fake.wait.waits[-1] == updated.AUTO_CHECK_INTERVAL_S


def test_the_car_is_asked_only_when_a_download_would_follow(monkeypatch, tmp_path):
  release_checked()
  set_rules(1, False, True)  # manual: the vehicle evidence (up to a second) is not waited for
  asked = []
  run_main(monkeypatch, tmp_path, vehicle_ok=lambda: asked.append(True) or True)
  assert asked == []


@pytest.mark.parametrize("mode,metered,toggle,needed,parked,follow_up", [
  (0, False, True, True, True, True),     # auto on Wi-Fi, parked: the check is followed by the download
  (0, False, True, False, True, False),   # nothing new
  (0, False, True, True, False, False),   # driving with the screen open
  (0, True, True, True, True, False),     # metered, toggle on
  (0, True, False, True, True, True),     # metered, the user turned the toggle off
  (1, False, True, True, True, False),    # manual
])
def test_a_users_check_is_followed_by_the_automatic_download(monkeypatch, tmp_path, mode, metered, toggle, needed, parked,
                                                              follow_up):
  """The check itself never downloads (test_a_users_check_never_downloads); what the automatic rules would download comes
  in the next pass, FOLLOW_UP_S later instead of AUTO_CHECK_INTERVAL_S."""
  release_checked()
  set_rules(mode, metered, toggle)
  fake = FakeUpdater()
  fake.download_needed = needed
  fake = run_main(monkeypatch, tmp_path, fake=fake, passes=2, during_sleep=lambda n, wait: n == 1 and request("check", "release"),
                  vehicle_ok=lambda: parked)
  assert fake.passes[0]["fetched"] is False
  assert fake.wait.waits[1] == (updated.FOLLOW_UP_S if follow_up else updated.AUTO_CHECK_INTERVAL_S)
  assert fake.passes[1]["fetched"] is follow_up


@pytest.mark.parametrize("installed,staged,needed", [
  (("release", "a" * 40), None, False),                       # the remote commit runs
  (("release", "b" * 40), None, True),                        # new, nothing staged
  (("release", "b" * 40), ("release", "a" * 40), False),      # new and already staged
  (("release", "b" * 40), ("release", "c" * 40), True),       # an older build is staged
  (("other", "a" * 40), None, True),                          # same commit, another branch runs
  (("release", "a" * 40), ("release", "c" * 40), True),       # the branch moved back: the staged build must not stay
])
def test_download_needed(monkeypatch, tmp_path, installed, staged, needed):
  from openpilot.selfdrive.hioniq.staged_record import MARKER, write_record
  finalized = tmp_path / "finalized"
  finalized.mkdir()
  if staged is not None:
    (finalized / MARKER).touch()
    write_record(str(finalized), staged[0], staged[1], "2026.12.13", [])
  monkeypatch.setattr(updated, "FINALIZED", str(finalized))
  updater = updated.Updater()
  updater._pass_target = "release"
  updater.branches = {"release": "a" * 40}
  heads = {updated.BASEDIR: installed, str(finalized): staged or (None, None)}
  monkeypatch.setattr(updated.Updater, "get_branch", lambda self, path: heads[path][0])
  monkeypatch.setattr(updated.Updater, "get_commit_hash", lambda self, path=updated.OVERLAY_MERGED: heads[path][1])
  assert updater.download_needed is needed
  updater.branches = {}
  assert updater.download_needed is False  # the remote lacks the pick


@pytest.mark.parametrize("request_kind,auto,fail", [
  (UserRequest.NONE, True, False),
  (UserRequest.NONE, True, True),   # cleared even when the download fails
  (UserRequest.FETCH, False, False),  # the user's tap is not marked: the update screen keeps it alive
])
def test_an_automatic_download_is_marked_while_it_runs(monkeypatch, tmp_path, request_kind, auto, fail):
  """IonpilotAutoFetch lets the manager stop an automatic download once the car leaves Park, screen open or not."""
  release_checked()
  Params().remove("IonpilotAutoFetch")
  fake = FakeUpdater()
  fake.fail_fetch = fail
  fake = run_main(monkeypatch, tmp_path, fake=fake, request=request_kind)
  assert fake.fetches == 1 and fake.auto_flag_at_fetch is auto
  assert not Params().get_bool("IonpilotAutoFetch")
