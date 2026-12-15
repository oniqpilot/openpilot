import time

from openpilot.cereal import log
import pyray as rl
from collections.abc import Callable
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.layouts import HBoxLayout
from openpilot.system.ui.widgets.icon_widget import IconWidget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.ionpilot_lang import brand_name
from openpilot.system.ui.lib.multilang import multilang, tr
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.hioniq.channels import INSTALLED_CHANNEL_NAMES, version_line
from openpilot.selfdrive.hioniq.release_info import local_release
from openpilot.selfdrive.ui.ionpilot_update import BADGE_LABELS, BADGE_READY

HEAD_BUTTON_FONT_SIZE = 40
HOME_PADDING = 8
TITLE_TOP = 14
TITLE_FONT_SIZE = 55
SYMBOL_CANVAS = 170  # 1.25x the old 136 canvas so the larger mark stays sharp
SYMBOL_WIDTH = 120
SYMBOL_HEIGHT = 82
SYMBOL_SOURCE = (25, 44, SYMBOL_WIDTH, SYMBOL_HEIGHT)  # cropped rect of the SYMBOL_CANVAS texture, 1:1 with the drawn size
SYMBOL_OPACITY = 0.35
SYMBOL_MARGIN_RIGHT = 10
SYMBOL_MARGIN_BOTTOM = 8
SYMBOL_TEXT_GAP = 12  # text that shares the logo's rows stops this far before it
FOOTER_HEIGHT = 48
STATUS_SPACING = 18

NetworkType = log.DeviceState.NetworkType

NETWORK_TYPES = {
  NetworkType.none: "Offline",
  NetworkType.wifi: "WiFi",
  NetworkType.cell2G: "2G",
  NetworkType.cell3G: "3G",
  NetworkType.cell4G: "LTE",
  NetworkType.cell5G: "5G",
  NetworkType.ethernet: "Ethernet",
}


class NetworkIcon(Widget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 54, 44))  # max size of all icons
    self._net_type = NetworkType.none
    self._net_strength = 0

    self._wifi_slash_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_slash.png", 50, 44)
    self._wifi_none_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_none.png", 50, 37)
    self._wifi_low_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_low.png", 50, 37)
    self._wifi_medium_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_medium.png", 50, 37)
    self._wifi_full_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 50, 37)

    self._cell_none_txt = gui_app.texture("icons_mici/settings/network/cell_strength_none.png", 54, 36)
    self._cell_low_txt = gui_app.texture("icons_mici/settings/network/cell_strength_low.png", 54, 36)
    self._cell_medium_txt = gui_app.texture("icons_mici/settings/network/cell_strength_medium.png", 54, 36)
    self._cell_high_txt = gui_app.texture("icons_mici/settings/network/cell_strength_high.png", 54, 36)
    self._cell_full_txt = gui_app.texture("icons_mici/settings/network/cell_strength_full.png", 54, 36)

  def _update_state(self):
    device_state = ui_state.sm['deviceState']
    self._net_type = device_state.networkType
    strength = device_state.networkStrength
    self._net_strength = max(0, min(5, strength.raw + 1)) if strength.raw > 0 else 0

  def _render(self, _):
    if self._net_type == NetworkType.wifi:
      # There is no 1
      draw_net_txt = {0: self._wifi_none_txt,
                      2: self._wifi_low_txt,
                      3: self._wifi_medium_txt,
                      4: self._wifi_full_txt,
                      5: self._wifi_full_txt}.get(self._net_strength, self._wifi_low_txt)
    elif self._net_type in (NetworkType.cell2G, NetworkType.cell3G, NetworkType.cell4G, NetworkType.cell5G):
      draw_net_txt = {0: self._cell_none_txt,
                      2: self._cell_low_txt,
                      3: self._cell_medium_txt,
                      4: self._cell_high_txt,
                      5: self._cell_full_txt}.get(self._net_strength, self._cell_none_txt)
    else:
      draw_net_txt = self._wifi_slash_txt

    draw_x = self._rect.x + (self._rect.width - draw_net_txt.width) / 2
    draw_y = self._rect.y + (self._rect.height - draw_net_txt.height) / 2

    if draw_net_txt == self._wifi_slash_txt:
      # Offset by difference in height between slashless and slash icons to make center align match
      draw_y -= (self._wifi_slash_txt.height - self._wifi_none_txt.height) / 2

    rl.draw_texture_ex(draw_net_txt, rl.Vector2(draw_x, draw_y), 0.0, 1.0, rl.Color(255, 255, 255, int(255 * 0.9)))


class UpdateBadge(Widget):
  """Beside the network icon: a newer build to download, the download in progress, or a build ready to install. The same
  facts as the update card (ionpilot_update.home_badge); polled, since the staged check can run git."""
  POLL_S = 2.0
  FONT_SIZE = 22  # MICI_KOREAN_MIN_SIZE
  PAD_X = 10
  DOT_R = 5
  DOT_GAP = 8
  HEIGHT = 36
  COLORS = {"available": rl.Color(83, 190, 255, 255), "downloading": rl.Color(83, 190, 255, 255),
            BADGE_READY: rl.Color(46, 204, 113, 255)}

  def __init__(self, read_badge: Callable[[], str | None] | None = None):
    super().__init__()
    self._read_badge = read_badge
    self._badge: str | None = None
    self._text = ""
    self._text_width = 0.0
    self._show_text = True
    self._next_poll = 0.0
    self.set_enabled(False)  # taps fall through to the home screen (settings)
    self.set_visible(False)

  @property
  def badge(self) -> str | None:
    return self._badge

  def poll(self, now: float) -> None:
    """Called by the home screen every frame, also while hidden (a hidden child is not updated by its layout)."""
    if now < self._next_poll:
      return
    self._next_poll = now + self.POLL_S
    if self._read_badge is None:
      from openpilot.selfdrive.ui.mici.layouts.settings.ionpilot_update import current_badge
      self._read_badge = current_badge
    try:
      badge = self._read_badge()
    except Exception:
      badge = None  # never take the home screen down for a status mark
    self.set_badge(badge)

  def set_badge(self, badge: str | None) -> None:
    self._badge = badge if badge in BADGE_LABELS else None
    self.set_visible(self._badge is not None)
    if self._badge is None:
      return
    self._text = tr(BADGE_LABELS[self._badge])
    self._text_width = measure_text_cached(self._font(), self._text, self.FONT_SIZE).x
    self.fit(float("inf"))

  def fit(self, room: float) -> None:
    """The label when the footer has room for it, else the dot alone (experimental and microphone icons shown too)."""
    full = 2 * self.PAD_X + 2 * self.DOT_R + self.DOT_GAP + self._text_width
    self._show_text = full <= room
    width = full if self._show_text else 2 * self.PAD_X + 2 * self.DOT_R
    self.set_rect(rl.Rectangle(self._rect.x, self._rect.y, width, self.HEIGHT))

  def _font(self) -> rl.Font:
    return gui_app.font(FontWeight.SEMI_BOLD if self._text.isascii() else FontWeight.DISPLAY)

  def _render(self, rect: rl.Rectangle):
    if self._badge is None:
      return
    color = self.COLORS[self._badge]
    rl.draw_rectangle_rounded(rect, 1.0, 12, rl.Color(color.r, color.g, color.b, 46))
    cx = rect.x + self.PAD_X + self.DOT_R
    cy = rect.y + rect.height / 2
    rl.draw_circle(int(cx), int(cy), self.DOT_R, color)
    if not self._show_text:
      return
    font = self._font()
    size = measure_text_cached(font, self._text, self.FONT_SIZE)
    rl.draw_text_ex(font, self._text, rl.Vector2(cx + self.DOT_R + self.DOT_GAP, cy - size.y / 2), self.FONT_SIZE, 0,
                    rl.Color(255, 255, 255, int(255 * 0.9)))


class MiciHomeLayout(Widget):
  def __init__(self):
    super().__init__()
    self._on_settings_click: Callable | None = None
    self._on_carrot_web_click: Callable | None = None

    self._last_refresh = 0
    self._mouse_down_t: None | float = None
    self._did_long_press = False
    self._is_pressed_prev = False
    self._carrot_web_pressed = False

    self._version_text = None
    self._experimental_mode = False

    self._ip_address = tr("Offline")

    # Crop the transparent canvas padding so the mark fits in the title row.
    self._symbol = gui_app.texture("ionpilot/symbol.png", SYMBOL_CANVAS, SYMBOL_CANVAS)
    self._symbol_source = rl.Rectangle(*SYMBOL_SOURCE)
    self._web_entry_rect = rl.Rectangle(0, 0, 0, 0)
    self._experimental_icon = IconWidget("icons_mici/experimental_mode.png", (48, 48))
    self._mic_icon = IconWidget("icons_mici/microphone.png", (32, 46))
    self._update_badge = UpdateBadge()

    self._status_bar_layout = HBoxLayout([
      IconWidget("icons_mici/settings.png", (48, 48), opacity=0.9),
      NetworkIcon(),
      self._update_badge,
      self._experimental_icon,
      self._mic_icon,
    ], spacing=STATUS_SPACING)

    self._openpilot_label = UnifiedLabel(brand_name(multilang.language), font_size=TITLE_FONT_SIZE,
                                         font_weight=FontWeight.DISPLAY, max_width=480, wrap_text=False)
    self._version_label = UnifiedLabel("", font_size=30, font_weight=FontWeight.ROMAN, scroll=True)  # a long dev branch scrolls
    self._ip_label = UnifiedLabel("", font_size=26, text_color=rl.GRAY, font_weight=FontWeight.ROMAN, max_width=480, wrap_text=False)

  def show_event(self):
    super().show_event()
    self._version_text = self._get_version_text()
    self._update_params()

  def _update_params(self):
    self._experimental_mode = ui_state.params.get_bool("ExperimentalMode")

  @staticmethod
  def _read_network_address(params_memory) -> str:
    address = (params_memory.get("NetworkAddress") or "").strip()
    return address if address and address != "0.0.0.0" else tr("Offline")

  def _update_state(self):
    if self.is_pressed and not self._is_pressed_prev:
      self._mouse_down_t = time.monotonic()
    elif not self.is_pressed and self._is_pressed_prev:
      self._mouse_down_t = None
      self._did_long_press = False
    self._is_pressed_prev = self.is_pressed
    self._update_badge.poll(rl.get_time())

    if self._mouse_down_t is not None:
      if not self._carrot_web_pressed and time.monotonic() - self._mouse_down_t > 0.5:
        # long gating for experimental mode - only allow toggle if longitudinal control is available
        if ui_state.has_longitudinal_control:
          self._experimental_mode = not self._experimental_mode
          ui_state.params.put("ExperimentalMode", self._experimental_mode)
        self._mouse_down_t = None
        self._did_long_press = True

    if rl.get_time() - self._last_refresh > 5.0:
      # Update version text
      self._version_text = self._get_version_text()
      self._ip_address = self._read_network_address(ui_state.params_memory)
      self._last_refresh = rl.get_time()
      self._update_params()

  def set_callbacks(self, on_settings: Callable | None = None, on_carrot_web: Callable | None = None):
    self._on_settings_click = on_settings
    self._on_carrot_web_click = on_carrot_web

  def _handle_mouse_press(self, mouse_pos: MousePos):
    self._carrot_web_pressed = rl.check_collision_point_rec(mouse_pos, self._web_entry_rect)

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if self._carrot_web_pressed and rl.check_collision_point_rec(mouse_pos, self._web_entry_rect):
      if self._on_carrot_web_click:
        self._on_carrot_web_click()
    elif not self._did_long_press:
      if self._on_settings_click:
        self._on_settings_click()
    self._carrot_web_pressed = False
    self._did_long_press = False

  def _get_version_text(self) -> str:
    branch = ui_state.params.get("GitBranch")
    if branch in INSTALLED_CHANNEL_NAMES:
      release = local_release()
      if release and (version := release.version.strip()):
        return version_line(branch, version)
    return version_line(branch, ui_state.params.get("Version")) or "-"

  def _render(self, _):
    text_x = self.rect.x + HOME_PADDING
    text_width = self.rect.width - 2 * HOME_PADDING
    symbol = rl.Rectangle(self.rect.x + self.rect.width - SYMBOL_MARGIN_RIGHT - SYMBOL_WIDTH,
                          self.rect.y + self.rect.height - SYMBOL_MARGIN_BOTTOM - SYMBOL_HEIGHT,
                          SYMBOL_WIDTH, SYMBOL_HEIGHT)
    # Text on rows the logo occupies must end before it; text above it keeps the full width.
    beside_width = symbol.x - SYMBOL_TEXT_GAP - text_x
    self._web_entry_rect = symbol
    rl.draw_texture_pro(self._symbol, self._symbol_source, symbol, rl.Vector2(0, 0), 0.0,
                        rl.Color(255, 255, 255, int(255 * SYMBOL_OPACITY)))

    def width_for(top: float, height: float) -> float:
      return beside_width if top + height > symbol.y else text_width

    y = self.rect.y + TITLE_TOP
    self._openpilot_label.set_max_width(width_for(y, self._openpilot_label.font_size + 8))
    self._openpilot_label.set_position(text_x, y)
    self._openpilot_label.render()
    y += self._openpilot_label.font_size + 14

    if self._version_text:
      self._version_label.set_max_width(width_for(y, self._version_label.font_size + 8))
      self._version_label.set_text(self._version_text)
      self._version_label.set_position(text_x, y)
      self._version_label.render()
    y += self._version_label.font_size + 12

    self._ip_label.set_max_width(width_for(y, self._ip_label.font_size + 8))
    self._ip_label.set_text(self._ip_address)
    self._ip_label.set_position(text_x, y)
    self._ip_label.render()

    # ***** Bottom status icons, kept left of the logo *****
    self._experimental_icon.set_visible(self._experimental_mode)
    self._mic_icon.set_visible(ui_state.recording_audio)

    footer_rect = rl.Rectangle(self.rect.x + HOME_PADDING, self.rect.y + self.rect.height - FOOTER_HEIGHT,
                               beside_width, FOOTER_HEIGHT)
    if self._update_badge.is_visible:
      others = [w for w in self._status_bar_layout.widgets if w.is_visible and w is not self._update_badge]
      self._update_badge.fit(footer_rect.width - sum(w.rect.width for w in others) - STATUS_SPACING * len(others))
    self._status_bar_layout.render(footer_rect)
