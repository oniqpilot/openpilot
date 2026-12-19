"""Pair the Hioniq phone app with the current, opt-in LAN bridge."""
import time
from urllib.parse import quote

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.qrcode import make_texture
from openpilot.selfdrive.hioniq.bridged import IFACE, PORT, ensure_token, iface_ipv4, usable_ipv4
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller


def connect_url(addr: str | None, token: str) -> str | None:
  """Keep the 12.16 app's pairing format, including the WebSocket trailing slash."""
  if usable_ipv4(addr) is None or not token:
    return None
  return f"hioniq://connect?u={quote(f'ws://{addr}:{PORT}/', safe='')}&t={quote(token, safe='')}"


def bridge_status(status: dict, enabled: bool, started: bool) -> str:
  if not enabled:
    return tr("Hioniq bridge is off")
  state = status.get("state")
  stopped = {
    "cpu": tr("Stopped for this drive: high CPU use"),
    "error": tr("Stopped after an error"),
    "limit": tr("Stopped for this drive: restart limit reached"),
  }
  if state in stopped:
    return stopped[state]
  if not started:
    return tr("Starts when the car is on")
  if state == "no_wifi":
    return tr("No Wi-Fi")
  if state == "serving":
    clients = status.get("clients", 0)
    if isinstance(clients, int) and clients > 0:
      return f"{tr('Connected phones')}: {clients}"
    return tr("Waiting for a connection")
  return tr("Starting")


class PairingQR(Widget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 180, 180))
    self._url = None
    self._texture = None
    self._placeholder = UnifiedLabel(tr("Connect to Wi-Fi to show the QR code"), font_size=24, font_weight=FontWeight.SEMI_BOLD,
                                     text_color=rl.LIGHTGRAY, alignment=TextAlignment.CENTER,
                                     alignment_vertical=TextAlignmentVertical.MIDDLE, line_height=1.15)

  def set_url(self, url: str | None):
    if self._url == url:
      return
    self.clear()
    self._url = url
    if url:
      try:
        self._texture = make_texture(url)
      except Exception:
        # An encoder exception can contain the URL and its secret token.
        self._placeholder.set_text(tr("QR Code Error"))

  def clear(self):
    if self._texture is not None and self._texture.id:
      rl.unload_texture(self._texture)
    self._texture = None
    self._url = None

  def _render(self, rect):
    if self._texture is None:
      # The QR's place keeps its size: a grey square says why there is no code (bridge off, no Wi-Fi).
      rl.draw_rectangle_rounded(rect, 0.08, 8, rl.Color(38, 38, 38, 255))
      self._placeholder.render(rl.Rectangle(rect.x + 16, rect.y, rect.width - 32, rect.height))
      return
    rl.draw_texture_ex(self._texture, rl.Vector2(rect.x, rect.y), 0, rect.height / self._texture.height, rl.WHITE)

  def hide_event(self):
    self.clear()
    super().hide_event()


class HioniqLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._next_refresh = 0.0
    self._reveal_token = False
    self._qr = PairingQR()
    self._bridge = BigParamControl(tr("Hioniq bridge"), "HioniqFrame", self._bridge_changed,
                                  description=tr("Connect the Hioniq app on the same Wi-Fi network."))
    self._video = BigParamControl(tr("Video · unencrypted"), "HioniqRoadVideo",
                                  description=tr("Share the full front view with a paired phone for one drive. Use trusted Wi-Fi only."))
    self._status = BigButton(tr("connection status"), "", scroll=True)
    self._address = BigButton(tr("address"), "", scroll=True)
    self._token = BigButton(tr("token"), tr("tap to show"), scroll=True)
    self._token.set_click_callback(self._toggle_token)
    # The QR comes first: the home logo opens this page to pair a phone.
    self._scroller.add_widgets([self._qr, self._bridge, self._status, self._address, self._token, self._video])

  def _bridge_changed(self, enabled: bool):
    if not enabled:
      self._params.put_bool("HioniqRoadVideo", False, block=True)
    self._next_refresh = 0.0

  def _toggle_token(self):
    self._reveal_token = not self._reveal_token
    self._next_refresh = 0.0

  def _update_state(self):
    super()._update_state()
    now = time.monotonic()
    if now < self._next_refresh:
      return
    self._next_refresh = now + 1.0
    enabled = self._params.get_bool("HioniqFrame")
    self._bridge.refresh()
    self._video.refresh()
    self._video.set_enabled(enabled and (not ui_state.started or self._params.get_bool("HioniqRoadVideo")))
    status = self._params.get("HioniqBridgeStatus") or {}
    if not isinstance(status, dict):
      status = {}
    token = ensure_token(self._params) if enabled else ""
    addr = usable_ipv4(iface_ipv4(IFACE))
    if ui_state.started and status.get("state") in ("starting", "serving"):
      addr = usable_ipv4(status.get("addr")) or addr
    self._qr._placeholder.set_text(tr("Connect to Wi-Fi to show the QR code") if enabled else
                                   tr("Turn on the Hioniq bridge to show the QR code"))
    self._qr.set_url(connect_url(addr, token) if enabled else None)
    self._status.set_value(bridge_status(status, enabled, ui_state.started))
    self._address.set_value(f"ws://{addr}:{PORT}" if addr else tr("No Wi-Fi"))
    self._token.set_value(token if self._reveal_token and enabled else tr("tap to show"))
    self._token.set_enabled(enabled)

  def hide_event(self):
    self._reveal_token = False
    self._token.set_value(tr("tap to show"))
    self._next_refresh = 0.0
    super().hide_event()
