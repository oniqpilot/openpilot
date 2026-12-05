import time

import pytest

from openpilot.selfdrive.ui.ionpilot_update import installed_build_text


class FakeParams:
  def __init__(self, values):
    self.values = values

  def get(self, key):
    return self.values.get(key)


@pytest.fixture
def utc(monkeypatch):
  """The commit date is shown in the device's local time; pin it so the expected day holds in every TZ the suite runs in."""
  monkeypatch.setenv("TZ", "UTC")
  time.tzset()
  yield
  monkeypatch.undo()
  time.tzset()



def test_installed_build_detail_shows_release_and_exact_branch():
  params = FakeParams({"GitBranch": "release", "GitCommit": "14e868f0abc", "GitCommitDate": "'1764331200 x'"})
  assert installed_build_text(params).startswith("Release (release) | 14e868f | ")


def test_installed_build_detail_handles_missing_metadata():
  assert installed_build_text(FakeParams({})) == ""
  assert installed_build_text(FakeParams({"GitBranch": "local/dev", "GitCommit": "abc123456"})) == "local/dev | abc1234"
