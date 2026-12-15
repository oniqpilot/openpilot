"""When updated may download on its own (plan C4), which branches the channel setting may write, the one resolver and
what a pass does with the user's request."""
import inspect

import pytest

from openpilot.selfdrive.hioniq.update_policy import (AUTO, CHANNEL_BRANCHES, MANUAL, auto_fetch_skip_reason, channel_branch,
                                                       new_request, parked_auto_fetch, pass_kind, resolve_pick, seed_done)

# (mode, metered, no_auto_on_metered) -> fetches by itself. Every row of plan C4, both toggle states each.
C4 = [
  # A on regular Wi-Fi: stock auto fetch, the toggle does not matter
  ((AUTO, False, True), True),
  ((AUTO, False, False), True),
  # A on a metered network with the toggle ON: behaves like B
  ((AUTO, True, True), False),
  # A on a metered network with the toggle OFF: stock auto fetch, even on mobile data
  ((AUTO, True, False), True),
  # B on any network: check and notify only
  ((MANUAL, False, True), False),
  ((MANUAL, False, False), False),
  ((MANUAL, True, True), False),
  ((MANUAL, True, False), False),
]


@pytest.mark.parametrize("args,fetches", C4)
def test_c4_table(args, fetches):
  assert (auto_fetch_skip_reason(*args) is None) is fetches


def test_the_reason_names_the_rule_for_the_log():
  assert "manual" in auto_fetch_skip_reason(MANUAL, False, True)
  assert "metered" in auto_fetch_skip_reason(AUTO, True, True)


@pytest.mark.parametrize("mode,unmetered,runs", [
  (AUTO, True, True),
  (None, True, True),     # unset: the default (auto)
  (AUTO, False, False),   # cellular or a metered hotspot: not in Park with the ignition on, whatever the toggle says
  (MANUAL, True, False),  # manual: only the update screen runs updated then
  (MANUAL, False, False),
])
def test_parked_auto_fetch(mode, unmetered, runs):
  assert parked_auto_fetch(mode, unmetered) is runs


@pytest.mark.parametrize("raw", [None, 0, 2, -1, 7, "manual", "1", 1.5])
def test_anything_but_1_is_auto(raw):
  """carrot web writes whatever /api/param_set gets; only 1 means manual, the rest is the default."""
  assert auto_fetch_skip_reason(raw, False, True) is None


def test_the_mode_values_match_the_catalog():
  assert (AUTO, MANUAL) == (0, 1)


# Only published update channels are selectable.
def test_release_is_the_only_selectable_channel():
  assert CHANNEL_BRANCHES == ("release",)


def test_release_maps_to_its_remote_branch():
  assert channel_branch("release") == "release"


@pytest.mark.parametrize("choice", [None, "", "ionpilot", "ionpilot-beta", "ionpilot-staging", "carrot-wip", "master", "release3", " ionpilot",
                                    "ionpilot ", "IONPILOT", "ionpilot-beta\n", "origin/ionpilot", "ionpilot;reboot", 1])
def test_anything_else_is_rejected(choice):
  assert channel_branch(choice) is None


# --- the one resolver (replan after gate r3): the adopted pick, else the checked-out branch


@pytest.mark.parametrize("adopted,checked_out,pick", [
  ("ionpilot-beta", "ionpilot", "release"),
  ("master", "ionpilot", "master"),                 # any branch the stock selector or carrot web chose
  (None, "ionpilot-staging", "release"),   # never picked: the checked-out branch (a fresh install)
  ("", "ionpilot-staging", "release"),
  (None, "HEAD", None),                             # detached and never picked: nothing names a branch
  (None, None, None),
])
def test_resolver_adopted_else_checked_out(adopted, checked_out, pick):
  assert resolve_pick(adopted, checked_out) == pick


@pytest.mark.parametrize("adopted,checked_out,device,pick", [
  (None, "release3", "tizi", "release-tizi"),
  ("release3", "ionpilot", "tizi", "release-tizi"),
  ("release3", "ionpilot", "mici", "release3"),
  ("ionpilot", "release3", "tizi", "release"),
])
def test_resolver_maps_release3_on_tizi(adopted, checked_out, device, pick):
  assert resolve_pick(adopted, checked_out, device) == pick


def test_resolver_has_no_channel_tier():
  """Two arguments and the device: no second writer ranked above the adopted pick (gate r3 finding 4)."""
  assert list(inspect.signature(resolve_pick).parameters) == ["adopted", "checked_out", "device_type"]


# --- the handshake: what one pass does, from durable state only


R = {"id": 3, "kind": "check", "pick": "ionpilot"}
F = {"id": 3, "kind": "fetch", "pick": "ionpilot"}


@pytest.mark.parametrize("request_,stock,adopted,checked,kind", [
  (None, None, None, None, None),                   # no adopted pick: stock behaviour, a scheduled pass
  (None, None, "ionpilot", "ionpilot", None),       # the pick was checked before: a scheduled pass
  (None, None, "ionpilot", None, "check"),          # adopted, never checked: check first
  (None, None, "ionpilot", "ionpilot-beta", "check"),
  (R, None, "ionpilot", "ionpilot", "check"),
  (F, None, "ionpilot", "ionpilot", "fetch"),
  (F, None, "ionpilot", None, "fetch"),             # the user saw this pick's offer and asked for it
  ({**F, "pick": "ionpilot-beta"}, None, "ionpilot", "ionpilot", "check"),  # a fetch for a pick that is no longer the pick
  (None, "check", "ionpilot", "ionpilot", "check"),  # stock SIGUSR1
  (None, "fetch", "ionpilot", None, "fetch"),        # stock SIGHUP: an explicit download
  (R, "fetch", "ionpilot", "ionpilot", "fetch"),
])
def test_pass_kind(request_, stock, adopted, checked, kind):
  assert pass_kind(request_, stock, "ionpilot", adopted, checked) == kind


@pytest.mark.parametrize("raw,last_done,taken", [
  (None, 0, None),
  ({"id": 1, "kind": "check", "pick": "ionpilot"}, 0, {"id": 1, "kind": "check", "pick": "ionpilot"}),
  ({"id": 1, "kind": "check", "pick": "ionpilot"}, 1, None),   # already done
  ({"id": 2, "kind": "fetch", "pick": "ionpilot"}, 1, {"id": 2, "kind": "fetch", "pick": "ionpilot"}),
  ({"id": 2, "kind": "reboot", "pick": "ionpilot"}, 1, None),
  ({"id": "2", "kind": "check", "pick": "ionpilot"}, 1, None),
  ({"id": True, "kind": "check", "pick": "ionpilot"}, 0, None),
  ({"id": 2, "kind": "check"}, 1, None),
  (["check"], 0, None),
])
def test_new_request(raw, last_done, taken):
  assert new_request(raw, last_done) == taken


@pytest.mark.parametrize("last_pass,taken,done", [
  (None, None, 0),
  ({"done": 4, "pick": "ionpilot", "ok": True, "remote": None}, None, 4),
  ({"done": 4, "pick": "ionpilot", "ok": True, "remote": None}, 6, 6),  # taken by a pass that never published
  (None, 2, 2),
  ({"done": 4}, 3, 4),
  ({"done": "x"}, "y", 0),
  ({"done": True}, True, 0),
])
def test_seed_done_is_the_last_request_a_pass_took(last_pass, taken, done):
  """Gate r5: a request is consumed when a pass takes it (IonpilotUpdateTaken), not when the pass ends. A tap not yet
  taken is served after a restart (r4); one taken and interrupted is not replayed (r5): the card offers 받기 again."""
  assert seed_done(last_pass, taken) == done
