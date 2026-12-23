"""The network settings card of the hotspot log upload: its switch and the mobile data used today."""
import datetime
import json
import time
from pathlib import Path

from openpilot.oniq.logsend.logsendd import FOLDER
from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
from openpilot.system.ui.lib.multilang import tr

KST = datetime.timezone(datetime.timedelta(hours=9))
REFRESH_S = 1.0
PILL_OVERLAP = 50


def usage_text(folder: Path = FOLDER, today: str | None = None) -> str:
  if not (folder / "hotspot.json").is_file():
    return tr("not set up yet")
  today = today or datetime.datetime.now(KST).strftime("%Y%m%d")
  used, cap = 0, None
  try:
    cap = json.loads((folder / "hotspot.json").read_text()).get("cap_mb", 300)
    record = json.loads((folder / "hotspot-usage.json").read_text())
    if record["day"] >= today:  # a later day than now: the clock is not set yet, the upload keeps counting there
      used = min(record["bytes"] / 1e6, cap)
  except FileNotFoundError:
    pass
  except (OSError, ValueError, KeyError, TypeError, AttributeError):
    return tr("usage unknown")
  return tr("today {} / {} MB").format(round(used), cap)


class HotspotLogsToggle(BigParamControl):
  def __init__(self, folder: Path = FOLDER):
    self._folder, self._read_at = folder, 0.0
    super().__init__(tr("send drive logs over hotspot"), "OniqHotspotLogs",
                     description=tr("Sends light drive logs home over the phone hotspot while parked or right after the car is turned off. "  # noqa: ISC002
                                    "Uses mobile data up to the daily limit. Video and audio files are only sent at home."))
    self._refresh_value()

  def _get_label_font_size(self):
    return 32

  def _title_width_hint(self) -> int:
    return super()._title_width_hint() - PILL_OVERLAP  # the value moves the title up, beside the switch

  def _refresh_value(self):
    self._read_at = time.monotonic()
    self.set_value(usage_text(self._folder))

  def _update_state(self):
    super()._update_state()
    if time.monotonic() - self._read_at >= REFRESH_S:
      self._refresh_value()
