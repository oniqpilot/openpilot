"""The home screen's version line: 'Release 2026.12.17' for the update channel, from the running tree's RELEASE.json.

Any other branch (a developer checkout, stock) keeps stock's version text. A failure keeps stock's text too: the home
screen never goes down for this line.
"""
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.channels import version_line
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.release_info import local_release


def is_release_channel(branch: str | None) -> bool:
  return branch == ONIQ_CHANNEL


def release_line(branch: str | None, version: str | None) -> str | None:
  """The version label's text: the channel's release line, or stock's version for any other branch."""
  if not is_release_channel(branch):
    return version
  try:
    release = local_release()
    return version_line(branch, release.version if release is not None else version)
  except Exception:
    cloudlog.exception("oniq home version line failed")
    return version
