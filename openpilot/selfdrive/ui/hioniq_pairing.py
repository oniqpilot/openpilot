"""What the 「하이오닉 연결」 screen shows: the QR payload, the address and token to type, and the bridge's status line.

No drawing here, so it is testable without a window. The hioniq app (unit 3) parses exactly the payload connect_url()
builds: hioniq://connect?u=<percent-encoded ws://<addr>:8765/>&t=<percent-encoded token>.
"""
from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from openpilot.selfdrive.hioniq.bridged import IFACE, PORT, TOKEN_BYTES, ensure_token, iface_ipv4, usable_ipv4
from openpilot.system.ui.lib.multilang import tr, tr_noop, trn

REFRESH_S = 1.0

RUNNING_STATES = ("starting", "serving", "no_wifi")  # only meaningful while the car is on
STATUS_TEXTS = {
  "off": tr_noop("Hioniq bridge is off"),
  "not_running": tr_noop("Starts when the car is on"),
  "starting": tr_noop("Starting"),
  "waiting": tr_noop("Waiting for a connection"),
  "no_wifi": tr_noop("No Wi-Fi"),
  "cpu": tr_noop("Stopped for this drive: high CPU use"),
  "error": tr_noop("Stopped after an error"),
  "limit": tr_noop("Stopped for this drive: restart limit reached"),
}


def ws_address(addr: str, port: int = PORT) -> str:
  """The address to type by hand."""
  return f"ws://{addr}:{port}"


def connect_url(addr: str | None, token: str | None, port: int = PORT) -> str | None:
  """The QR payload, or None without a specific IPv4 address or a token."""
  if usable_ipv4(addr) is None or not token:
    return None
  return f"hioniq://connect?u={quote(ws_address(addr, port) + '/', safe='')}&t={quote(token, safe='')}"


def _state(status: Any) -> str | None:
  return status.get("state") if isinstance(status, dict) else None


def pairing_address(status: Any, started: bool, lookup: Callable[[str], str | None] = iface_ipv4,
                    iface: str = IFACE) -> str | None:
  """The running bridge's own address; otherwise (offroad, or no address in the status) wlan0's IPv4 now."""
  if started and _state(status) in ("starting", "serving"):
    addr = usable_ipv4(status.get("addr"))
    if addr is not None:
      return addr
  return usable_ipv4(lookup(iface))


def _clients(status: dict) -> int:
  clients = status.get("clients")
  return clients if isinstance(clients, int) and clients > 0 else 0


def status_text(status: Any, started: bool, tr: Callable[[str], str] = tr,
                trn: Callable[[str, str, int], str] = trn, enabled: bool = True) -> str:
  """The status line for HioniqBridgeStatus. cpu, error and limit stay after the drive, so they show offroad too;
  what a running bridge says is stale once the car is off. Turned off (here or in carrot web), it says only that."""
  if not enabled:
    return tr(STATUS_TEXTS["off"])
  state = _state(status)
  if state in ("cpu", "error", "limit"):
    return tr(STATUS_TEXTS[state])
  if not started or state not in RUNNING_STATES:
    return tr(STATUS_TEXTS["starting" if started else "not_running"])
  if state == "serving":
    clients = _clients(status)
    if clients == 0:
      return tr(STATUS_TEXTS["waiting"])
    return trn("{} phone connected", "{} phones connected", clients).format(clients)
  return tr(STATUS_TEXTS[state])


def rotate_token(params: Any) -> str:
  """A new HioniqBridgeToken, never the current one. The running bridge picks it up at its next 5 s check."""
  current = params.get("HioniqBridgeToken")
  token = secrets.token_urlsafe(TOKEN_BYTES)
  while token == current:
    token = secrets.token_urlsafe(TOKEN_BYTES)
  params.put("HioniqBridgeToken", token)
  return token


@dataclass(frozen=True)
class PairingView:
  enabled: bool = True
  addr: str | None = None
  token: str = ""
  url: str | None = None
  status: str = ""

  @property
  def qr_unavailable_text(self) -> str:
    return (tr("Connect to Wi-Fi to show the QR code") if self.enabled else
            tr("Turn on the Hioniq bridge to show the QR code"))


class PairingState:
  """The screen's data, read from Params and wlan0 at most once a second."""

  def __init__(self, params: Any, started: Callable[[], bool], lookup: Callable[[str], str | None] = iface_ipv4,
               refresh_s: float = REFRESH_S, *, pairing_open: Callable[[], bool] = lambda: False) -> None:
    self._params = params
    self._started = started
    self._lookup = lookup
    self._refresh_s = refresh_s
    self._pairing_open = pairing_open
    self._next: float | None = None
    self.view = PairingView()

  def refresh(self, now: float, force: bool = False) -> bool:
    """Re-reads when due; True when the view changed."""
    if not force and self._next is not None and now < self._next:
      return False
    self._next = now + self._refresh_s
    bridge_enabled = self._params.get_bool("HioniqBridgeEnabled")
    if not (bridge_enabled or self._pairing_open()):
      # Turned off while the screen is open (carrot web): no QR to a bridge the manager will not start.
      view = PairingView(enabled=False, token=self._params.get("HioniqBridgeToken") or "",
                         status=status_text(None, False, enabled=False))
    else:
      token = ensure_token(self._params)  # the web UI can turn the bridge on without making one
      status = self._params.get("HioniqBridgeStatus")
      started = self._started()
      addr = pairing_address(status, bridge_enabled and started, self._lookup)
      view = PairingView(addr=addr, token=token, url=connect_url(addr, token),
                         status=status_text(status, started, enabled=bridge_enabled))
    changed = view != self.view
    self.view = view
    return changed

  def rotate(self, now: float) -> str:
    token = rotate_token(self._params)
    self.refresh(now, force=True)
    return token
