"""Pair the Hioniq phone app with the current, opt-in LAN bridge."""
import threading
import time

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.qrcode import make_texture
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.settings.ui import changeable_in_park
from openpilot.selfdrive.hioniq import link_identity
from openpilot.selfdrive.hioniq.bridged import IFACE, PORT, iface_ipv4, usable_ipv4
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller


def pairing_code(addr: str | None, link: link_identity.Identity | None) -> str | None:
  """What the app's own scanner reads. Not a URL: a link would hand the secret to whatever app opens it."""
  if usable_ipv4(addr) is None or link is None:
    return None
  return f"HIONIQ2:{addr}:{PORT}:{link.secret}:{link.pin}"


def read_link() -> link_identity.Identity | None:
  try:
    return link_identity.load(link_identity.default_directory())
  except (OSError, link_identity.Damaged):  # the bridge makes a new one at its next check
    return None


def bridge_runs() -> bool:
  """Asks the manager: a bridge that was killed leaves its last status behind."""
  sm = ui_state.sm
  return sm.alive["managerState"] and any(p.name == "hioniq_bridged" and p.running for p in sm["managerState"].processes)


def bridge_status(status: dict, enabled: bool, running: bool) -> str:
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
  if not running:
    return tr("Starting")
  if state == "retry":
    return tr("Could not open the connection, trying again")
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
        # An encoder exception can contain the code and its secret.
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
    self._making: threading.Thread | None = None  # a new code being stored
    self._problem = ""
    self._qr = PairingQR()
    self._guide = UnifiedLabel(tr("Update the Hioniq app first, then scan this in the app under Settings, Connection."), font_size=28,
                               font_weight=FontWeight.SEMI_BOLD, text_color=rl.WHITE, alignment_vertical=TextAlignmentVertical.MIDDLE,
                               line_height=1.15)
    self._guide.set_rect(rl.Rectangle(0, 0, 250, 180))
    self._bridge = BigParamControl(tr("Hioniq bridge"), "HioniqFrame", self._bridge_changed,
                                  description=tr("Connect the Hioniq app on the same Wi-Fi network."))
    self._video = BigParamControl(tr("Road video"), "HioniqRoadVideo",
                                  description=tr("Share the full front view with a paired phone until switched off."))
    self._status = BigButton(tr("connection status"), "", scroll=True)
    self._address = BigButton(tr("address"), "", scroll=True)
    self._new_code = BigButton(tr("new QR code"), tr("disconnects every phone"))
    self._new_code.set_click_callback(self._ask_new_code)
    # The QR comes first: the home logo opens this page to pair a phone.
    self._scroller.add_widgets([self._qr, self._guide, self._bridge, self._status, self._address, self._video, self._new_code])

  def _bridge_changed(self, _enabled: bool):
    self._next_refresh = 0.0

  def _ask_new_code(self):
    gui_app.push_widget(BigConfirmationDialog(tr("slide for a\nnew QR code"), gui_app.texture("icons_mici/settings/network/new/trash.png", 54, 64),
                                              self._make_new_code, red=True))

  def _make_new_code(self):
    """For a lost or sold phone. The bridge sees the new secret at its next check and drops every phone. In a thread: the
    disk, or the bridge holding the lock, must not stop the screen."""
    if self._making is None:
      self._making = threading.Thread(target=self._store_new_code, daemon=True)
      self._making.start()

  def _store_new_code(self):
    try:
      link_identity.new_secret(link_identity.default_directory())
    except link_identity.NotSynced:
      cloudlog.error("hioniq: the new pairing secret may not survive a power cut")
      self._problem = tr("The new QR code works, but may be lost if the power is cut now. Make another one to be sure.")
    except (OSError, link_identity.Damaged):
      cloudlog.error("hioniq: no new pairing secret stored")  # no traceback: it could quote the file
      self._problem = tr("The new QR code could not be stored. Try again.")

  def _finish_new_code(self):
    if self._making is None or self._making.is_alive():
      return
    self._making = None
    self._next_refresh = 0.0
    if self._problem:
      gui_app.push_widget(BigDialog("", self._problem))
      self._problem = ""

  def _update_state(self):
    super()._update_state()
    self._finish_new_code()
    now = time.monotonic()
    if now < self._next_refresh:
      return
    self._next_refresh = now + 1.0
    enabled = self._params.get_bool("HioniqFrame")
    self._bridge.refresh()
    self._video.refresh()
    on = self._params.get_bool("HioniqRoadVideo")
    self._video.set_enabled(lambda: enabled and (on or changeable_in_park()))
    status = self._params.get("HioniqBridgeStatus") or {}
    if not isinstance(status, dict):
      status = {}
    link = read_link()
    addr = usable_ipv4(iface_ipv4(IFACE))
    running = bridge_runs()
    if running and status.get("state") in ("starting", "serving"):
      addr = usable_ipv4(status.get("addr")) or addr
    self._qr._placeholder.set_text(tr("Turn on the Hioniq bridge to show the QR code") if not enabled else
                                   tr("Connect to Wi-Fi to show the QR code") if addr is None else tr("Preparing the QR code"))
    self._qr.set_url(pairing_code(addr, link) if enabled else None)
    self._status.set_value(bridge_status(status, enabled, running))
    self._address.set_value(addr or tr("No Wi-Fi"))
    self._new_code.set_enabled(link is not None and self._making is None)

  def hide_event(self):
    self._next_refresh = 0.0
    super().hide_event()
