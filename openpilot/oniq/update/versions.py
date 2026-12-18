"""ONIQPILOT release versions (user decision 2026-12-18): <stock MAJOR>.<stock MINOR>.<our PATCH>.

MAJOR.MINOR is the stock openpilot core the build is based on (1.0 now); PATCH counts our releases on that core and
starts again at 1 on a new core. The first release is 1.0.1. The 12.16 line's calendar versions (YEAR.MONTH.SEQ, e.g.
2026.12.4: a first field of 2026 or more) are recognised and are older than every MAJOR.MINOR.PATCH version.

Anything else (empty, "1.0", "0.10.1-dev", text) has no order: comparisons fall back to plain text equality and never
call it newer or older.
"""
import re

FIRST_CALENDAR_YEAR = 2026
THREE_NUMBERS = re.compile(r"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})")

Key = tuple[int, int, int, int]


def version_key(version: object) -> Key | None:
  """An order key: (0, year, month, seq) for a calendar version, (1, major, minor, patch) for ours, None otherwise."""
  if not isinstance(version, str):
    return None
  match = THREE_NUMBERS.fullmatch(version.strip())
  if match is None:
    return None
  a, b, c = (int(part) for part in match.groups())
  return (0, a, b, c) if a >= FIRST_CALENDAR_YEAR else (1, a, b, c)


def is_release_version(version: object) -> bool:
  """Ours or the 12.16 line's: shown as is ("Release 1.0.1"), never with a v prefix."""
  return version_key(version) is not None


def is_oniq_version(version: object) -> bool:
  """MAJOR.MINOR.PATCH, not a calendar version: the only builds the updater offers, downloads, stages or installs."""
  key = version_key(version)
  return key is not None and key[0] == 1


def same_version(a: str | None, b: str | None) -> bool:
  ka, kb = version_key(a), version_key(b)
  return ka == kb if ka is not None and kb is not None else a == b


def is_older(candidate: str | None, than: str | None) -> bool:
  """True only when both versions have an order and candidate sorts before `than`."""
  ka, kb = version_key(candidate), version_key(than)
  return ka is not None and kb is not None and ka < kb
