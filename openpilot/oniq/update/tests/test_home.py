import json
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.oniq.update import home
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.release_info import RELEASE_PATH


def test_the_channel_shows_its_release_line_from_the_running_tree():
  version = json.loads(Path(BASEDIR, RELEASE_PATH).read_text(encoding="utf-8"))["version"]
  assert home.release_line(ONIQ_CHANNEL, "1.0") == f"Release {version}"


def test_any_other_branch_keeps_stock_text():
  assert home.release_line("master", "1.0") == "1.0"
  assert home.release_line(None, "1.0") == "1.0"
  assert not home.is_release_channel("release3")


def test_no_release_file_shows_the_version_param_on_the_channel(monkeypatch):
  monkeypatch.setattr(home, "local_release", lambda: None)
  assert home.release_line(ONIQ_CHANNEL, "2026.12.17") == "Release 2026.12.17"
  assert home.release_line(ONIQ_CHANNEL, "1.0") == "Release v1.0"


def test_a_failure_keeps_stock_text(monkeypatch):
  def boom():
    raise OSError("unreadable")
  monkeypatch.setattr(home, "local_release", boom)
  assert home.release_line(ONIQ_CHANNEL, "1.0") == "1.0"
