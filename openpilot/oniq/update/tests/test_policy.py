import pytest

from openpilot.oniq.update import policy
from openpilot.oniq.update.channels import channel_name, version_line
from openpilot.oniq.update.policy import CHECK, FETCH, ONIQ_CHANNEL


def test_the_one_channel():
  assert ONIQ_CHANNEL == "release-1.0"  # where every release is published (tools/oniq_release/public_publish.py in the lab)
  assert policy.CHANNEL_BRANCHES == (ONIQ_CHANNEL,)


@pytest.mark.parametrize("adopted, checked_out", [
  ("release-mici", "release-mici"),  # stock's channel
  ("oniq-s-release", None),          # the name planned before 2026-12-18
  ("ionpilot", "master"),
  (None, "feature/s-integrate"),     # an installer export on a dev branch
  (None, None),                      # detached HEAD
  ("master-ci", "HEAD"),
])
def test_every_pick_resolves_to_the_channel(adopted, checked_out):
  assert policy.resolve_pick(adopted, checked_out, "mici") == ONIQ_CHANNEL
  assert policy.resolve_pick() == ONIQ_CHANNEL


@pytest.mark.parametrize("branch", ["oniq-s-release", "ionpilot", "master", "release-mici", "", None, "release2", "Release"])
def test_only_the_channel_is_fetchable(branch):
  assert not policy.fetchable(branch)
  assert policy.channel_branch(branch) is None


def test_the_channel_is_fetchable():
  assert policy.fetchable(ONIQ_CHANNEL)
  assert policy.channel_branch(ONIQ_CHANNEL) == ONIQ_CHANNEL


@pytest.mark.parametrize("raw, auto", [(True, True), (False, False), (None, False), (1, False), ("1", False), (0, False)])
def test_manual_unless_explicitly_auto(raw, auto):
  assert policy.auto_download(raw) is auto
  assert (policy.auto_fetch_skip_reason(raw, False, True) is None) is auto
  assert policy.parked_auto_fetch(raw, True) is auto


def test_metered_toggle_only_matters_in_auto_mode():
  assert policy.auto_fetch_skip_reason(True, True, True) == "connection metered"
  assert policy.auto_fetch_skip_reason(True, True, False) is None
  assert policy.auto_fetch_skip_reason(False, True, False) == "update mode is manual"
  assert not policy.parked_auto_fetch(True, False)  # with the ignition on: unmetered Wi-Fi only


def test_requests():
  assert policy.new_request({"id": 3, "kind": FETCH, "pick": ONIQ_CHANNEL, "commit": "b" * 40}, 2) == \
    {"id": 3, "kind": FETCH, "pick": ONIQ_CHANNEL, "commit": "b" * 40}
  assert policy.new_request({"id": 2, "kind": FETCH, "pick": ONIQ_CHANNEL}, 2) is None  # handled
  assert policy.new_request({"id": 3, "kind": "install", "pick": ONIQ_CHANNEL}, 0) is None
  assert policy.new_request({"id": True, "kind": CHECK, "pick": ""}, 0) is None
  assert policy.new_request("garbage", 0) is None
  assert policy.seed_done({"done": 4}, 6) == 6
  assert policy.seed_done(None, None) == 0


def test_pass_kind():
  fetch = {"id": 1, "kind": FETCH, "pick": ONIQ_CHANNEL, "commit": "b" * 40}
  assert policy.pass_kind(fetch, None, ONIQ_CHANNEL) == FETCH
  assert policy.pass_kind({**fetch, "pick": "master"}, None, ONIQ_CHANNEL) == CHECK  # an offer for another pick only checks
  assert policy.pass_kind({"id": 1, "kind": CHECK, "pick": ONIQ_CHANNEL, "commit": None}, None, ONIQ_CHANNEL) == CHECK
  assert policy.pass_kind(None, CHECK, ONIQ_CHANNEL) == CHECK
  assert policy.pass_kind(None, FETCH, ONIQ_CHANNEL) == FETCH
  assert policy.pass_kind(None, None, ONIQ_CHANNEL) is None


@pytest.mark.parametrize("branch, version, line", [
  (ONIQ_CHANNEL, "1.0.1", "Release 1.0.1"),
  (ONIQ_CHANNEL, "1.10.12", "Release 1.10.12"),
  (ONIQ_CHANNEL, "2026.12.17", "Release 2026.12.17"),  # the 12.16 line's calendar versions still read as releases
  (ONIQ_CHANNEL, "2026.1.3", "Release 2026.1.3"),
  ("feature/s-integrate", "1.0", "feature/s-integrate v1.0"),
  (ONIQ_CHANNEL, "v1.4.5", "Release v1.4.5"),
  (None, None, ""),
])
def test_version_line(branch, version, line):
  assert version_line(branch, version) == line


def test_channel_names():
  assert channel_name(ONIQ_CHANNEL) == "Release"
  assert channel_name("master") == "master"  # any other branch is not a channel
  assert channel_name(None) == ""


def test_a_download_request_names_the_commit_it_offered():
  b = "b" * 40
  assert policy.new_request({"id": 1, "kind": FETCH, "pick": ONIQ_CHANNEL, "commit": b}, 0)["commit"] == b
  # no commit, or not a full one: not a download (the user never saw what it would fetch); a check instead
  for commit in (None, "", "b" * 7, "B" * 40, 5):
    request = policy.new_request({"id": 1, "kind": FETCH, "pick": ONIQ_CHANNEL, "commit": commit}, 0)
    assert policy.pass_kind(request, None, ONIQ_CHANNEL) == CHECK
