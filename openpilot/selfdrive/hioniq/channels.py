"""The one table of update-channel names, shown on the home screen and in the update-channel picker.

The names are the same English words in every language (user, 2026-12-04). Any other branch (a developer build)
is shown as is.
"""

import re

from openpilot.selfdrive.hioniq.update_policy import CHANNEL_NAMES

INSTALLED_CHANNEL_NAMES = {**CHANNEL_NAMES, "ionpilot": "Release", "ionpilot-beta": "Beta", "ionpilot-staging": "Test"}


def channel_name(branch: str | None) -> str:
  return INSTALLED_CHANNEL_NAMES.get(branch or "", branch or "")


def version_line(branch: str | None, version: str | None) -> str:
  """Show calendar releases as 'Release 2026.12.4' and keep the prefix for other builds."""
  version = version or ""
  if version and not version.startswith("v") and not re.fullmatch(r"[0-9]{4}\.(?:[1-9]|1[0-2])\.[1-9][0-9]*", version):
    version = f"v{version}"
  return " ".join(part for part in (channel_name(branch), version) if part)
