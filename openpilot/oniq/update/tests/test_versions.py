import json
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.oniq.update.release_info import RELEASE_PATH
from openpilot.oniq.update.versions import is_older, is_release_version, same_version, version_key


def test_the_running_release_is_the_first_on_stock_1_0():
  release = json.loads(Path(BASEDIR, RELEASE_PATH).read_text(encoding="utf-8"))
  assert release["version"] == "1.0.1" and version_key(release["version"]) == (1, 1, 0, 1)


@pytest.mark.parametrize("older, newer", [
  ("1.0.1", "1.0.2"),
  ("1.0.9", "1.0.10"),      # numbers, not text
  ("1.0.99", "1.1.1"),      # rebased onto stock 1.1: PATCH starts again at 1
  ("1.9.5", "2.0.1"),
  ("2026.12.4", "1.0.1"),   # the 12.16 line's calendar versions are older than every one of ours
  ("2026.12.17", "1.0.1"),
  ("2026.9.30", "2026.12.1"),
  ("2027.1.1", "1.0.1"),
])
def test_order(older, newer):
  assert is_older(older, newer)
  assert not is_older(newer, older)


@pytest.mark.parametrize("version", ["", None, "1.0", "1.0.1.2", "v1.0.1", "0.10.1-dev", "1.0.x", " ", "１.０.１",
                                     "9" * 40, 101, ["1.0.1"], "1..1"])
def test_anything_else_has_no_order_and_never_raises(version):
  assert version_key(version) is None
  assert not is_release_version(version)
  assert not is_older(version, "1.0.1") and not is_older("1.0.1", version)


def test_same_version_is_numeric_for_releases_and_text_otherwise():
  assert same_version("1.0.1", "1.0.01")
  assert not same_version("1.0.1", "1.0.10")
  assert same_version("0.0.0-dev", "0.0.0-dev")
  assert not same_version(None, "1.0.1")
  assert same_version(None, None)
