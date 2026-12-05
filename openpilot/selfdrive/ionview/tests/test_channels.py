import pytest

from openpilot.selfdrive.ionview.channels import channel_name, version_line
from openpilot.selfdrive.ionview.update_policy import CHANNEL_BRANCHES


@pytest.mark.parametrize("branch,name", [
  ("release", "Release"),
  ("ionpilot", "Release"),
  ("ionpilot-beta", "Beta"),
  ("ionpilot-staging", "Test"),
  ("feature/ionpilot-onboarding", "feature/ionpilot-onboarding"),  # developer builds show the branch as is
  ("", ""),
  (None, ""),
])
def test_channel_name(branch, name):
  assert channel_name(branch) == name


@pytest.mark.parametrize("branch,version,line", [
  ("release", "2026.12.1", "Release v2026.12.1"),
  ("ionpilot", "1.4.5", "Release v1.4.5"),
  ("ionpilot-beta", "1.4.5", "Beta v1.4.5"),
  ("ionpilot-staging", "1.4.5", "Test v1.4.5"),
  ("ionpilot", "v1.4.5", "Release v1.4.5"),  # never "vv"
  ("local/dev", "0.11.1", "local/dev v0.11.1"),
  ("ionpilot", "", "Release"),
  ("", "1.4.5", "v1.4.5"),
])
def test_version_line(branch, version, line):
  assert version_line(branch, version) == line


def test_every_selectable_channel_has_a_name():
  assert all(channel_name(branch) != branch for branch in CHANNEL_BRANCHES)
