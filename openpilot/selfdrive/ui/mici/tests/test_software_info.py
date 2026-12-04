import time

import pytest

from openpilot.selfdrive.ui.mici.layouts.settings.device import software_info_lines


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


def test_device_info_keeps_version_branch_commit_and_date(utc):
  params = FakeParams({"Version": "1.4.5", "GitBranch": "ionpilot", "GitCommit": "14e868f0abc",
                       "GitCommitDate": "'1764331200 2025-11-28'"})  # 2025-11-28 12:00 UTC
  assert software_info_lines(params) == ["Release v1.4.5", "ionpilot", "2025/11/28 (14e868f)"]


def test_the_commit_date_is_the_local_day(monkeypatch):
  params = FakeParams({"Version": "1.4.5", "GitBranch": "ionpilot", "GitCommit": "14e868f0abc", "GitCommitDate": "'1764331200 x'"})
  try:
    for tz, day in (("Pacific/Kiritimati", "2025/11/29"), ("Pacific/Pago_Pago", "2025/11/28")):
      monkeypatch.setenv("TZ", tz)
      time.tzset()
      assert software_info_lines(params)[2] == f"{day} (14e868f)", tz
  finally:
    monkeypatch.undo()
    time.tzset()


def test_device_info_draws_with_the_latin_atlas():
  # A device left in English draws this card with Inter, which has no "·" (only the Korean atlas does).
  params = FakeParams({"Version": "1.4.5", "GitBranch": "ionpilot", "GitCommit": "14e868f0abc", "GitCommitDate": "'1764331200 x'"})
  assert all(line.isascii() for line in software_info_lines(params))


def test_device_info_without_build_metadata():
  assert software_info_lines(FakeParams({})) == ["-", "-", "-"]


def test_a_developer_branch_is_not_repeated_on_the_version_line():
  # The branch has its own line; the version line names only known channels.
  params = FakeParams({"Version": "1.4.5", "GitBranch": "local/dev", "GitCommit": "abc1234"})
  assert software_info_lines(params) == ["v1.4.5", "local/dev", "abc1234"]
