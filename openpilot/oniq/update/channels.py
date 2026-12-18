"""The one table of update-channel names, shown on the home screen, the version details and the channel picker.

The names are the same English words in every language (user, 2026-12-04). Any other branch (a developer build, an
installer export) is shown as is.
"""
import re

from openpilot.oniq.update.policy import CHANNEL_NAMES

CALENDAR_VERSION = re.compile(r"[0-9]{4}\.(?:[1-9]|1[0-2])\.[1-9][0-9]*")


def channel_name(branch: str | None) -> str:
  return CHANNEL_NAMES.get(branch or "", branch or "")


def version_line(branch: str | None, version: str | None) -> str:
  """Calendar releases as 'Release 2026.12.17'; other versions keep (or get) their v prefix."""
  version = version or ""
  if version and not version.startswith("v") and not CALENDAR_VERSION.fullmatch(version):
    version = f"v{version}"
  return " ".join(part for part in (channel_name(branch), version) if part)
