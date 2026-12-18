"""The one table of update-channel names, shown on the home screen, the version details and the channel picker.

The names are the same English words in every language (user, 2026-12-04). Any other branch (a developer build, an
installer export) is shown as is.
"""
from openpilot.oniq.update.policy import CHANNEL_NAMES
from openpilot.oniq.update.versions import is_release_version


def channel_name(branch: str | None) -> str:
  return CHANNEL_NAMES.get(branch or "", branch or "")


def version_line(branch: str | None, version: str | None) -> str:
  """Releases as 'Release 1.0.1' (and the 12.16 line's 'Release 2026.12.4'); other versions keep (or get) a v prefix."""
  version = version or ""
  if version and not version.startswith("v") and not is_release_version(version):
    version = f"v{version}"
  return " ".join(part for part in (channel_name(branch), version) if part)
