#!/usr/bin/env python3
"""Render comma four (mici) screens in English and Korean at 536x240 and report every string drawn.

  python -m openpilot.oniq.ko.render_check <screen> --out result.json [--png DIR]
  python -m openpilot.oniq.ko.render_check <action> --out result.json

Run it in a fresh process (tests/test_ko_render.py does): on a PC, stock's GuiApplication opens and closes a probe window
at import to pick a scale, and on macOS creating the real window after that crashes about one run in three. SCALE=1
skips the probe, and is also the device's own pixel size.

Per language it builds the real stock screen after switching the catalog (tr() runs at construction), then renders
each card on its own at the card's real size, plus every card of the long-press description dialog a card opens.
It writes one JSON object to --out: {language: [{"key", "card": name, "rect": [x, y, w, h], "drawn": [...],
"images": [[x, y, w, h], ...]}]}. Each drawn string carries its measured box, whether it was drawn inside a scissor (a
scrolling label) and the characters the font it was drawn with has no glyph for; images are the boxes of the textures
(icons) the card drew.
"""
import argparse
import atexit
import importlib
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

_prefix = None
if __name__ == "__main__":
  # Only in the diagnostic's own process: a test importing SCREENS keeps its environment.
  os.environ["SCALE"] = "1"
  os.environ["OFFSCREEN"] = "1"
  # Throwaway params and sockets, set before the first openpilot import (multilang opens Params at import). The screens
  # then read no DongleId, HardwareSerial or GithubUsername of this machine, and Firehose's worker, which calls the API
  # only for a registered DongleId, stays offline.
  from openpilot.common.prefix import OpenpilotPrefix
  _prefix = OpenpilotPrefix()
  _prefix.__enter__()
  atexit.register(_prefix.__exit__, None, None, None)

import raylib_nb as rl

from openpilot.system.ui.lib.multilang import tr

WIDTH, HEIGHT = 536, 240
LANGUAGES = ("en", "ko")


def use_language(code: str) -> None:
  """Switch the catalog without persisting it (multilang.change_language writes the LanguageSetting param)."""
  from openpilot.system.ui.lib.multilang import multilang
  multilang._language = code
  multilang.setup()


def font_coverage() -> dict[int, set[str]]:
  """texture id -> characters the loaded atlas really has: in the atlas charset and in the font file."""
  from fontTools.ttLib import TTFont
  from openpilot.system.ui.lib.application import EXTRA_FONT_CHARS, FONT_DIR, NOTO_FONTS, FontWeight, gui_app
  from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR

  def cmap(name: str) -> set[int]:
    return set(TTFont(str(FONT_DIR.joinpath(name)), fontNumber=0).getBestCmap())

  out = {}
  for weight, font in gui_app._fonts.items():
    if weight != FontWeight.UNIFONT:
      have = cmap(weight.value)
      out[font.texture.id] = {c for c in gui_app.font_chars if ord(c) in have}
  for language, font in gui_app._fallback_fonts.items():
    chars = set(map(chr, range(32, 127))) | set(EXTRA_FONT_CHARS)
    chars.update(TRANSLATIONS_DIR.joinpath(f"app_{language}.po").read_text(encoding="utf-8"))
    have = cmap(NOTO_FONTS[language])
    out[font.texture.id] = {c for c in chars if ord(c) in have}
  return out


class Recorder:
  """Wraps the patched draw_text_ex (it applies the font fallback and FONT_SCALE) and the scissor calls."""

  def __init__(self):
    self.drawn: list[dict] = []
    self.images: list[list[float]] = []  # the box of every texture drawn (icons), to see text drawn over one
    self._scissor = 0

  def __enter__(self):
    from openpilot.system.ui.lib.application import FONT_SCALE, font_fallback
    coverage = font_coverage()
    inner_draw, inner_begin, inner_end = rl.draw_text_ex, rl.begin_scissor_mode, rl.end_scissor_mode
    inner_texture = rl.draw_texture_ex

    def draw(font, text, position, font_size, spacing, tint):
      used = font_fallback(font)
      size = rl.measure_text_ex(used, text, font_size * FONT_SCALE, spacing)  # noqa: TID251
      if used.texture.id not in coverage:  # the Korean fallback atlas loads at its first draw
        coverage.update(font_coverage())
      have = coverage.get(used.texture.id)
      if have is None:  # a font this check does not know: report it rather than pass it unchecked
        missing = f"<unknown font texture {used.texture.id}>"
      else:
        missing = "".join(sorted({ch for ch in text if not ch.isspace() and ch not in have}))
      self.drawn.append({"text": text, "box": [position.x, position.y, size.x, size.y], "missing": missing,
                         "scissored": self._scissor > 0})
      return inner_draw(font, text, position, font_size, spacing, tint)

    def begin(*args):
      self._scissor += 1
      return inner_begin(*args)

    def end():
      self._scissor = max(0, self._scissor - 1)
      return inner_end()

    def texture(texture, position, rotation, scale, tint):
      self.images.append([position.x, position.y, texture.width * scale, texture.height * scale])
      return inner_texture(texture, position, rotation, scale, tint)

    self._saved = {"draw_text_ex": inner_draw, "begin_scissor_mode": inner_begin, "end_scissor_mode": inner_end,
                   "draw_texture_ex": inner_texture}
    vars(rl).update(draw_text_ex=draw, begin_scissor_mode=begin, end_scissor_mode=end, draw_texture_ex=texture)
    return self

  def __exit__(self, *exc):
    vars(rl).update(self._saved)


def render(widget, rect: rl.Rectangle, png: Path | None, frames: int = 3) -> tuple[list[dict], list[list[float]]]:
  with Recorder() as rec:
    for _ in range(frames):
      rec.drawn.clear()
      rec.images.clear()
      rl.begin_drawing()
      rl.clear_background(rl.BLACK)
      widget.render(rect)
      rl.end_drawing()
  if png is not None:
    from PIL import Image
    Image.fromarray(rl.cpu.screen()[::-1, :, :3]).save(png)
  return rec.drawn, rec.images


def card_rect(widget) -> rl.Rectangle:
  w, h = widget.rect.width or WIDTH, widget.rect.height or HEIGHT
  return rl.Rectangle((WIDTH - w) / 2, (HEIGHT - h) / 2, w, h)


def description_dialog(widget):
  """The dialog a long press opens, if the card has a description."""
  from openpilot.selfdrive.ui.mici.widgets.dialog import SettingDescriptionDialog
  from openpilot.system.ui.lib.application import gui_app
  callback = getattr(widget, "_long_press_callback", None)
  if callback is None or getattr(callback, "__self__", None) is widget:  # trigger_shake: no description
    return None
  pushed: list = []
  original = gui_app.push_widget
  gui_app.push_widget = pushed.append
  try:
    callback()
  finally:
    gui_app.push_widget = original
  return pushed[0] if pushed and isinstance(pushed[0], SettingDescriptionDialog) else None


def scroller_cards(layout) -> list:
  return list(layout._scroller.items)


def expand(cards: list) -> list[tuple[str, object]]:
  """(key, card) for the cards and every card of their description dialogs. The key names the top-level card, so the
  two languages can be matched even when a translated description splits into a different number of cards."""
  out = []
  for i, card in enumerate(cards):
    out.append((f"{i}", card))
    dialog = description_dialog(card)
    if dialog is not None:
      out.extend((f"{i}/description", c) for c in scroller_cards(dialog))
    slider = confirm_slider(card)
    if slider is not None:
      out.append((f"{i}/confirm", slider))
  return out


def confirm_slider(widget):
  """The slide-to-confirm a round confirm button opens (its title shows only there). The button's click only pushes the
  dialog; the action runs on the slide, which never happens here."""
  from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationCircleButton, BigConfirmationDialog
  from openpilot.system.ui.lib.application import gui_app
  if not isinstance(widget, BigConfirmationCircleButton):
    return None
  pushed: list = []
  original = gui_app.push_widget
  gui_app.push_widget = pushed.append
  try:
    widget._click_callback()
  finally:
    gui_app.push_widget = original
  return pushed[0]._slider if pushed and isinstance(pushed[0], BigConfirmationDialog) else None


def _layout(module: str, cls: str) -> Callable[[], list]:
  def build():
    return scroller_cards(getattr(importlib.import_module(module), cls)())
  return build


SETTINGS = "openpilot.selfdrive.ui.mici.layouts.settings"
def _network_states() -> list:
  """The Wi-Fi and eSIM cards in each state they can show, built from the real stock widgets over fake managers."""
  from types import SimpleNamespace as NS
  from openpilot.common.esim.base import Profile
  from openpilot.selfdrive.ui.mici.layouts.settings.network import EsimNetworkButton, WifiNetworkButton
  from openpilot.selfdrive.ui.mici.layouts.settings.network.esim_ui import EsimProfileButton, InstallingProfileDialog
  from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import ScanningButton, WifiButton
  from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.system.ui.lib.wifi_manager import ConnectStatus, Network, SecurityType, WifiState

  class Installing(InstallingProfileDialog):
    """The whole dialog: its own render writes "please wait" and the moving dots. Shown just now each frame, so both
    languages draw it with the same dots (none), not with as many as the time between them happens to give."""
    def __init__(self):
      super().__init__()
      self.set_rect(rl.Rectangle(0, 0, WIDTH, HEIGHT))

    def _render(self, rect):
      self._show_time = rl.get_time()
      super()._render(rect)

  cards: list = []
  ssid = "home"
  for change in ("forgetting", "connecting", "connecting tethering", "connected", "connected tethering", "missing",
                 "unsupported", "wrong password", "saved"):
    tethering = change.endswith("tethering")
    network = Network(ssid=ssid, strength=80, is_tethering=tethering,
                      security_type=SecurityType.UNSUPPORTED if change == "unsupported" else SecurityType.WPA2)
    manager = NS(connecting_to_ssid=ssid if change.startswith("connecting") else None,
                 connected_ssid=ssid if change.startswith("connected") else None,
                 is_connection_saved=lambda _: True, forget_connection=lambda _: None)
    button = WifiButton(network, manager)
    if change == "forgetting":
      button._forget_network()
    elif change == "missing":
      button.set_network_missing(True)
    elif change == "wrong password":
      button.set_wrong_password()
    cards.append(button)
  cards.append(ScanningButton())

  for status, tethering, ip in ((ConnectStatus.CONNECTING, True, None), (ConnectStatus.CONNECTING, False, None),
                                (ConnectStatus.CONNECTED, False, None), (ConnectStatus.DISCONNECTED, False, None)):
    manager = NS(wifi_state=WifiState(ssid=None, status=status), networks=[], ipv4_address=ip,
                 is_tethering_active=lambda tethering=tethering: tethering)
    cards.append(WifiNetworkButton(manager))

  for euicc, iccid, active in ((False, "", None), (False, "8901260000001234", None), (True, "", None)):
    cards.append(EsimNetworkButton(NS(is_euicc=euicc, modem_state={"iccid": iccid}, active_profile=active)))
  cellular = NS(busy=False)
  for enabled in (True, False):
    cards.append(EsimProfileButton(Profile(iccid="8901260000001234", nickname="travel", enabled=enabled, provider="x"),
                                   cellular, lambda: True))
  cards.append(Installing())

  icon = gui_app.texture("icons_mici/settings/network/new/trash.png", 54, 64)
  cards += [BigConfirmationDialog(title, icon, lambda: None, red=True)._slider for title in (tr("slide to forget"), tr("slide to delete"))]
  return cards


def _confirmations() -> list:
  """The device screen's slide-to-confirm sliders and the dialog shown instead while engaged."""
  from openpilot.selfdrive.ui.mici.layouts.settings.device import device_layout
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.selfdrive.ui.ui_state import ui_state

  icon = gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70)
  cards: list = []
  original_push, original_engaged = gui_app.push_widget, type(ui_state).engaged
  gui_app.push_widget = cards.append
  try:
    for engaged in (False, True):
      type(ui_state).engaged = property(lambda _self, engaged=engaged: engaged)
      for action in (tr("reboot"), tr("power off"), tr("reset")):
        device_layout._engaged_confirmation_click(lambda: None, action, icon, red=True)
  finally:
    gui_app.push_widget = original_push
    type(ui_state).engaged = original_engaged
  return [getattr(dialog, "_slider", None) or dialog._card for dialog in cards]


def _prime_management() -> list:
  """The prime screen a paired account opens, for an account that can claim the trial, one that cannot, and a prime
  subscriber (each shows different cards)."""
  from openpilot.selfdrive.ui.mici.layouts.settings.device.prime import PrimeManagementScroller
  from openpilot.selfdrive.ui.ui_state import ui_state

  state = ui_state.prime_state
  cards: list = []
  original = state.can_claim_prime_trial, state.is_prime
  try:
    for trial, prime in ((True, False), (False, False), (False, True)):
      state.can_claim_prime_trial = lambda trial=trial: trial
      state.is_prime = lambda prime=prime: prime
      cards += scroller_cards(PrimeManagementScroller())
  finally:
    state.can_claim_prime_trial, state.is_prime = original
  return cards


def _onboarding() -> list:
  """Every card of the training guide pages and the terms page (the live driver-monitoring step aside)."""
  from openpilot.selfdrive.ui.mici.layouts import onboarding as ob
  pages = [ob.TrainingGuideAttentionNotice, ob.TrainingGuideEngage, ob.TrainingGuideMaxSpeed, ob.TrainingGuideLaneChange,
           ob.TrainingGuidePreDMTutorial, ob.TrainingGuideRecordFront]
  cards = [card for page in pages for card in scroller_cards(page(continue_callback=lambda: None))]
  cards += scroller_cards(ob.DMBadFaceDetected())
  return cards + scroller_cards(ob.TermsPage(lambda: None, lambda: None))


def _offroad_alerts() -> list:
  """Every alert in alerts_offroad.json as set_offroad_alert stores it, with each fixed extra and a sample of each value
  extra (one alerts screen per variant), the update-available alert as the screen builds it, the slide-to-uninstall
  slider, and the menu a notification opens (its dismiss button)."""
  from openpilot.oniq.ko.offroad_alert_texts import CHESTNUT_PCIE_EXTRAS, EXCESSIVE_ACTUATION_EXTRAS
  from openpilot.selfdrive.selfdrived.alertmanager import OFFROAD_ALERTS
  from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import AlertItem, MiciOffroadAlerts, NotificationItem
  from openpilot.system.ui.lib.application import gui_app

  # what hardwared, updated, selfdrived and chestnut/status.py put in "%1"
  extras = {"Offroad_TemperatureTooHigh": ["85.0C"], "Offroad_ConnectivityNeededPrompt": ["12 hours"],
            "Offroad_ChestnutUsbSlow": ["480 Mbps"], "Offroad_ExcessiveActuation": list(EXCESSIVE_ACTUATION_EXTRAS),
            "Offroad_ChestnutPcieUnavailable": list(CHESTNUT_PCIE_EXTRAS)}
  cards: list = []
  layout = None
  for variant in range(max(map(len, extras.values()))):
    screen = MiciOffroadAlerts()
    layout = layout or screen
    shown = {key for key in OFFROAD_ALERTS if variant < len(extras.get(key, [""]))}
    pending: dict = {alert.key: None for alert in screen.sorted_alerts}
    pending |= {key: OFFROAD_ALERTS[key] | {"extra": extras.get(key, [""])[variant]} for key in shown}
    if variant == 0:
      pending |= {"UpdateAvailable": True, "UpdaterNewDescription": "0.11.0 / release / 5500cc8 / 2026-12-16"}
    screen._refresh(pending)
    cards += [item for item in screen.alert_items if isinstance(item, AlertItem) and item.alert_data.visible]
  assert layout is not None
  pushed: list = []
  original = gui_app.push_widget
  gui_app.push_widget = pushed.append
  try:
    layout._confirm_uninstall()
    # a notification's menu, opened by tapping it: its dismiss button
    NotificationItem({"id": "x", "icon": "icons_mici/settings/device/phone.png", "image": "icons_mici/settings/device/phone.png",
                      "menu": [{"button": "dismiss"}]})._show_menu()
  finally:
    gui_app.push_widget = original
  return cards + [dialog._slider for dialog in pushed[:1]] + scroller_cards(pushed[1])


def _onroad() -> list:
  """The driving view's notice beside the side panel, in each of its three states, and the navigation panel waiting
  for a route (its status lines, since no map frames come on a PC) and on a live route."""
  from openpilot.cereal import log
  from openpilot.selfdrive.ui.mici.onroad import SIDE_PANEL_WIDTH
  from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import AugmentedRoadView
  from openpilot.selfdrive.ui.mici.onroad.navigation import PANEL_WIDTH, NavigationPanel
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.widgets import Widget

  class Region(Widget):
    """A fixed-size piece of a screen, drawn by the screen's own code."""
    def __init__(self, width: float, draw: Callable):
      super().__init__()
      self._draw = draw
      self.set_rect(rl.Rectangle(0, 0, width, HEIGHT))

    def _render(self, rect):
      self._draw(rect)

  cards: list = []
  saved = ui_state.panda_type, ui_state.ignition, ui_state.started
  try:
    for panda, ignition in ((log.PandaState.PandaType.unknown, False), (log.PandaState.PandaType.tres, True),
                            (log.PandaState.PandaType.tres, False)):
      view = AugmentedRoadView()
      ui_state.panda_type, ui_state.ignition, ui_state.started = panda, ignition, False
      AugmentedRoadView._update_state(view)
      cards.append(Region(WIDTH - SIDE_PANEL_WIDTH, view._render_offroad_text))
  finally:
    ui_state.panda_type, ui_state.ignition, ui_state.started = saved
  panel = NavigationPanel()
  cards.append(Region(PANEL_WIDTH, panel._render))

  def routed(rect):
    """The same panel on a live route: the next turn's distance and the time and distance left (the ETA line)."""
    from openpilot.cereal import messaging
    msg = messaging.new_message("navInstruction")
    msg.navInstruction.maneuverDistance, msg.navInstruction.maneuverModifier = 350, "left"
    msg.navInstruction.timeRemaining, msg.navInstruction.distanceRemaining = 1260, 18400
    sm = ui_state.sm
    saved = sm.valid["navInstruction"], sm.alive["navInstruction"], sm.data["navInstruction"]
    sm.valid["navInstruction"] = sm.alive["navInstruction"] = True
    sm.data["navInstruction"] = msg.navInstruction
    try:
      routed_panel._render(rect)
    finally:
      sm.valid["navInstruction"], sm.alive["navInstruction"], sm.data["navInstruction"] = saved

  routed_panel = NavigationPanel()
  cards.append(Region(PANEL_WIDTH, routed))
  return cards


def _alerts() -> list:
  """Onroad alerts drawn by the comma four alert renderer over the whole screen: the UI's own (stock calls tr() on them
  at import, so they are built here per language), every static selfdrived alert and the runtime ones with a catalog key."""
  from openpilot.selfdrive.ui.mici.onroad.alert_renderer import AlertRenderer, IconSide
  from openpilot.selfdrive.ui.onroad import alert_renderer as stock
  from openpilot.system.ui.widgets import Widget

  class Screen(Widget):
    def __init__(self, alert, side: IconSide | None = None):
      super().__init__()
      self._renderer = AlertRenderer(alert_source=lambda: alert)
      self._renderer._last_icon_side = side  # the turn signal side a lane change keeps from the alert before it
      self.set_rect(rl.Rectangle(0, 0, WIDTH, HEIGHT))

    def _render(self, rect):
      self._renderer.render(rect)

  alerts = ((stock.ALERT_STARTUP_PENDING, "openpilot Unavailable", "Waiting to start"),
            (stock.ALERT_CRITICAL_TIMEOUT, "TAKE CONTROL IMMEDIATELY", "System Unresponsive"),
            (stock.ALERT_CRITICAL_REBOOT, "System Unresponsive", "Reboot Device"))
  cards = [Screen(stock.Alert(text1=tr(text1), text2=tr(text2), size=alert.size, status=alert.status)) for alert, text1, text2 in alerts]

  # selfdrived's alerts arrive in English with their "event/type"; the renderer translates the text as it draws, and for a
  # lane change draws a turn signal or blind spot icon beside it, which narrows the text. One card per distinct text
  # pair, and per side for the lane change events that draw an icon.
  # Both tables: the comma four's (events.py replaces some alerts there) first, then the PC's.
  from openpilot.cereal import log
  from openpilot.oniq.ko.event_texts import DEVICE_TYPES, events_on, runtime_alerts
  from openpilot.oniq.lead_depart import LEAD_DEPART_ALERT
  from openpilot.oniq.owner_alert import OWNER_LOST_ALERT
  from openpilot.oniq.steer_alert import (
    BLUE_LINE_ALERT, HOLD_LANE_ALERT, NO_LEFT_LANE_ALERT, NO_RIGHT_LANE_ALERT, START_HOLD_ALERT, START_HOLD_PEDAL_ALERT, STEER_ALERT,
  )
  sides = {"preLaneChangeLeft": (None,), "preLaneChangeRight": (None,),
           "laneChange": (IconSide.left, IconSide.right), "laneChangeBlocked": (IconSide.left, IconSide.right)}
  seen = set()
  table = []
  for device in sorted(DEVICE_TYPES, key=lambda d: d != "mici"):
    events = events_on(device)
    table += sorted((f"{events.EVENT_NAME[event]}/{kind}", alert) for event, kinds in events.EVENTS.items()
                    for kind, alert in kinds.items() if isinstance(alert, events.Alert))
  table += [(alert.alert_type, alert) for alert in (HOLD_LANE_ALERT, STEER_ALERT, BLUE_LINE_ALERT, NO_LEFT_LANE_ALERT, NO_RIGHT_LANE_ALERT, LEAD_DEPART_ALERT,
                                                    START_HOLD_ALERT, START_HOLD_PEDAL_ALERT, OWNER_LOST_ALERT)]
  for alert_type, alert in table:
    name = alert_type.split("/")[0]
    key = (alert.alert_text_1, alert.alert_text_2, name if name in sides else None)
    if key in seen or alert.alert_size == log.SelfdriveState.AlertSize.none:
      continue
    seen.add(key)
    for side in sides.get(name, (None,)):
      cards.append(Screen(stock.Alert(text1=alert.alert_text_1, text2=alert.alert_text_2, size=alert.alert_size,
                                      status=alert.alert_status, alert_type=alert_type), side))
  # the runtime texts with a catalog key (event_texts.RUNTIME_EVENT_TEXTS), built as selfdrived builds them for our car
  for alert_type, _, alert in runtime_alerts(events_on("mici")):
    cards.append(Screen(stock.Alert(text1=alert.alert_text_1, text2=alert.alert_text_2, size=alert.alert_size,
                                    status=alert.alert_status, alert_type=alert_type)))
  return cards


def _hud() -> list:
  """The driving view's top-left box: the max speed, and the driving personality after it changes (each personality),
  drawn by the HUD's own code over the camera area as if engaged."""
  from openpilot.selfdrive.ui.mici.onroad import SIDE_PANEL_WIDTH
  from openpilot.selfdrive.ui.mici.onroad.hud_renderer import HudRenderer
  from openpilot.selfdrive.ui.ui_state import UIStatus
  from openpilot.system.ui.widgets import Widget

  class Engaged:
    def weight(self, status) -> float:
      return float(status == UIStatus.ENGAGED)

  class Hud(Widget):
    def __init__(self, personality: str | None):
      super().__init__()
      self._hud = HudRenderer()
      self._hud._status = Engaged()
      self._hud.is_cruise_set, self._hud.set_speed = True, 100.0
      self._hud._personality, self._hud._show_personality = personality or "", personality is not None
      self.set_rect(rl.Rectangle(0, 0, WIDTH - SIDE_PANEL_WIDTH, HEIGHT))

    def _render(self, rect):
      self._hud._set_speed_changed_time = rl.get_time() - 0.1
      self._hud._draw_set_speed(rect)

  return [Hud(None)] + [Hud(personality) for personality in ("aggressive", "standard", "relaxed")]


def _dialogs() -> list:
  """The alpha longitudinal warning, the alerts screen with no alerts, and the cabin camera check before a frame comes."""
  from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import MiciOffroadAlerts
  from openpilot.selfdrive.ui.mici.layouts.settings.developer import AlphaLongConfirmPage
  from openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog import BaseCabinCameraDialog
  from openpilot.system.ui.widgets import Widget

  class Whole(Widget):
    """A whole-screen widget drawn by its own code."""
    def __init__(self, draw: Callable):
      super().__init__()
      self._draw = draw
      self.set_rect(rl.Rectangle(0, 0, WIDTH, HEIGHT))

    def _render(self, rect):
      self._draw(rect)

  alerts = MiciOffroadAlerts()
  camera = BaseCabinCameraDialog()
  return [*scroller_cards(AlphaLongConfirmPage(lambda: None)), Whole(alerts._empty_label.render), Whole(camera._render)]


SCREENS: dict[str, Callable[[], list]] = {
  "settings": _layout(f"{SETTINGS}.settings", "SettingsLayout"),
  "driving": _layout(f"{SETTINGS}.driving", "DrivingLayoutMici"),
  "device": _layout(f"{SETTINGS}.device.device_layout", "DeviceLayoutMici"),
  "prime": _layout(f"{SETTINGS}.device.prime", "PrimeScroller"),
  "prime-management": _prime_management,
  "developer": _layout(f"{SETTINGS}.developer", "DeveloperLayoutMici"),
  "software": _layout(f"{SETTINGS}.software", "SoftwareLayoutMici"),
  "firehose": _layout(f"{SETTINGS}.firehose", "FirehoseLayout"),
  "network": _layout(f"{SETTINGS}.network.network_layout", "NetworkLayoutMici"),
  "network-states": _network_states,
  "confirmations": _confirmations,
  "onboarding": _onboarding,
  "offroad-alerts": _offroad_alerts,
  "onroad": _onroad,
  "alerts": _alerts,
  "hud": _hud,
  "dialogs": _dialogs,
}


def _metered_selector() -> dict:
  """The Wi-Fi network-usage selector, driven as a user does: each tap shows the next label, and the label tapped to must
  reach the Wi-Fi manager as its metering type. Then each type the manager reports must show a label that selects it."""
  from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
  from openpilot.system.ui.lib.application import MousePos
  from openpilot.system.ui.lib.wifi_manager import MeteredType

  layout = NetworkLayoutMici()
  manager, button = layout._wifi_manager, layout._network_metered_btn
  sent: list[MeteredType] = []
  manager.set_current_network_metered = sent.append
  taps = []
  for _ in button._options:
    button._handle_mouse_release(MousePos(0, 0))
    taps.append([button.value, int(sent[-1])])
  shown = []
  for metered in MeteredType:
    manager._current_network_metered = metered
    layout._on_network_updated([])
    shown.append([int(metered), button.value])
  return {"options": list(button._options), "taps": taps, "shown": shown}


def _download_button() -> dict:
  """The software screen's update button once the updater has found an update: its label, and the updater signal a tap
  sends (download, not another check)."""
  from openpilot.selfdrive.ui.mici.layouts.settings import software
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import MousePos

  ui_state.params.put_bool("UpdaterFetchAvailable", True, block=True)  # written before the button reads it
  button = software.CheckUpdateButton()
  button._update_state()
  label = button.get_value()
  signals: list[str] = []
  button._signal_updater = signals.append
  original = software.system_time_valid
  software.system_time_valid = lambda: True
  try:
    button._handle_mouse_release(MousePos(0, 0))
  finally:
    software.system_time_valid = original
  return {"label": label, "signals": signals, "download": button.DOWNLOAD_UPDATE}


# What a user's taps do on a translated screen: {language: result}.
ACTIONS: dict[str, Callable[[], dict]] = {
  "metered-selector": _metered_selector,
  "download-button": _download_button,
}


def act(action: str) -> dict:
  from openpilot.system.ui.lib.application import gui_app
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("oniq ko action check")
  out = {}
  for language in LANGUAGES:
    use_language(language)
    out[language] = ACTIONS[action]()
  return out


def run(screen: str, png_dir: Path | None) -> dict:
  from openpilot.system.ui.lib.application import gui_app
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("oniq ko render check")
  out = {}
  for language in LANGUAGES:
    use_language(language)
    cards = []
    for i, (key, card) in enumerate(expand(SCREENS[screen]())):
      if not card.is_visible:
        continue
      rect = card_rect(card)
      png = png_dir / f"{screen}-{i:02d}-{language}.png" if png_dir else None
      drawn, images = render(card, rect, png)
      cards.append({"key": key, "card": type(card).__name__, "rect": [rect.x, rect.y, rect.width, rect.height],
                    "drawn": drawn, "images": images})
    out[language] = cards
  return out


def main(argv: list[str]) -> None:
  if _prefix is None:  # imported: Params already point at this machine's store, which an action writes to
    raise SystemExit("run it as its own process: python -m openpilot.oniq.ko.render_check")
  parser = argparse.ArgumentParser()
  parser.add_argument("screen", choices=sorted(SCREENS) + sorted(ACTIONS), help="a screen to render, or an action to run")
  parser.add_argument("--out", type=Path, required=True, help="write the result here as JSON")
  parser.add_argument("--png", type=Path, help="also save each rendered card as a PNG here")
  args = parser.parse_args(argv)
  if args.png:
    args.png.mkdir(parents=True, exist_ok=True)
  result = act(args.screen) if args.screen in ACTIONS else run(args.screen, args.png)
  args.out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
  main(sys.argv[1:])
