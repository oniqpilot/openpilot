"""OniqParked: tells the phone's settings (store.py) that the car is on, in P and still, with openpilot off.

The manager writes it, because it has every message already; one more carState reader would be one too many. It asks the
same function as the comma screen (ui.py).
"""
from typing import Any

from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.vehicle import parked_disengaged

KEY = "OniqParked"


class ParkedParam:
  def __init__(self) -> None:
    self._written: bool | None = None  # unknown: what an earlier manager left does not count

  def tick(self, sm: Any, params: Any) -> None:
    """Once per manager loop. Writes on a change only. Never raises: a setting must not stop the manager."""
    try:
      try:
        parked = parked_disengaged(sm)
      except Exception:
        cloudlog.exception("settings: cannot tell whether the car is parked")
        parked = False
      if parked is not self._written:
        self._written = None
        params.put_bool(KEY, parked, block=True)
        self._written = parked
    except Exception:
      cloudlog.exception("settings: OniqParked not written")


parked_param = ParkedParam()
