import json
import re
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.oniq.update.release_info import RELEASE_PATH
from openpilot.oniq.update.versions import is_older, is_release_version, same_version, version_key


def test_running_release_matches_built_core_and_positive_patch():
  release = json.loads(Path(BASEDIR, RELEASE_PATH).read_text(encoding="utf-8"))
  header = Path(BASEDIR, "openpilot/common/version.h").read_text(encoding="utf-8")
  match = re.search(r'^#define\s+COMMA_VERSION\s+"([0-9]+)\.([0-9]+)"\s*$', header, re.MULTILINE)
  assert match is not None
  major, minor = map(int, match.groups())
  key = version_key(release["version"])
  assert key is not None and key[:3] == (1, major, minor) and key[3] > 0
  assert release["version"] == f"{major}.{minor}.{key[3]}"
  assert release["base"] == f"openpilot v{major}.{minor}"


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
