"""The device-side consent and pairing data for the one-time phone setup."""
from collections.abc import Callable
from typing import Any

from openpilot.selfdrive.ionview.bridged import IFACE, ensure_token, iface_ipv4
from openpilot.selfdrive.ionview_setup.setupd import bridge_state_lock, param_revision
from openpilot.selfdrive.ui.ionview_pairing import connect_url


def is_unconfigured(params: Any) -> bool:
  """Do not interrupt devices that already have a car selected."""
  selected = (params.get("CarSelected3") or "").strip()
  return selected in ("", "-") or "mock" in selected.lower()


class PhoneSetup:
  def __init__(self, params: Any, offroad: Callable[[], bool], completed: Callable[[], bool],
               lookup: Callable[[str], str | None] = iface_ipv4):
    self._params = params
    self._offroad = offroad
    self._completed = completed
    self._lookup = lookup

  def parked(self) -> bool:
    return self._offroad() and not self._params.get_bool("IsOnroad")

  def eligible(self) -> bool:
    return self.parked() and not self._completed()

  def open(self) -> bool:
    """Only a tap opens the window. Read back writes because Params can silently fail."""
    with bridge_state_lock(self._params):
      return self._open_locked()

  def _open_locked(self) -> bool:
    if not self.eligible():
      return False
    token = ensure_token(self._params)
    if self._params.get("IonviewBridgeToken") != token:
      return False
    if not self.eligible():
      return False
    window_key, bridge_key = "IonviewSetupOpen", "IonviewBridgeEnabled"
    self._params.put_bool(window_key, True)
    window_revision = param_revision(self._params, window_key)
    if window_revision is None or not self._params.get_bool(window_key):
      return False

    opened = False
    bridge_revision = None
    wrote_bridge = False
    try:
      if not self.eligible() or param_revision(self._params, window_key) != window_revision:
        return False
      if not self._params.get_bool(bridge_key) and param_revision(self._params, window_key) == window_revision:
        self._params.put_bool(bridge_key, True)
        wrote_bridge = True
        bridge_revision = param_revision(self._params, bridge_key)
      opened = self.active() and self.eligible() and param_revision(self._params, window_key) == window_revision
      return opened
    finally:
      if not opened:
        try:
          if (wrote_bridge and self._params.get_bool(bridge_key)
              and param_revision(self._params, bridge_key) == bridge_revision):
            self._params.put_bool(bridge_key, False)
        finally:
          if param_revision(self._params, window_key) == window_revision:
            self._params.put_bool(window_key, False)

  def active(self) -> bool:
    return self._params.get_bool("IonviewBridgeEnabled") and self._params.get_bool("IonviewSetupOpen")

  def qr(self) -> str | None:
    return connect_url(self._lookup(IFACE), self._params.get("IonviewBridgeToken"))
