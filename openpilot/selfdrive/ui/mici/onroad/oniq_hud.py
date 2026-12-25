"""oniq: Carrot-style driving-screen extras for the comma four (mici). Display only, default off (param OniqHudExtras).

Shows what cereal already carries, in the empty right side panel and on the camera edges:
  - clock and date (Carrot hud_renderer `_draw_wheel_side_info`, show_date_time)
  - lead car distance and closing speed (radarState.leadOne)
  - blind-spot warning bars (carState.leftBlindspot / rightBlindspot, Carrot BSD display)
  - device temperature, a small debug line (Carrot show_debug_ui)
  - the next turn of the stock navigation (its own setting OniqNextTurn, also without the extras)
  - navigation, with a display-only sign reader when the optional navigation service is absent.
"""
import math
import time
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache

import capnp
import raylib_nb as rl
from openpilot.cereal import messaging
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.navi.bump_display import navi_bump
from openpilot.oniq.navi.hud_sign import HudSign, MAX_AGE_NS, report_read_failure
from openpilot.oniq.navi.turn_display import preview_turn
from openpilot.selfdrive.ui.mici.onroad.oniq_navi_hud import NaviView, OniqNaviHud, navi_view
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

PARAM = "OniqHudExtras"
PARAM_REFRESH_S = 1.0

BSD_ORANGE = (255, 115, 0)
BSD_BAR_WIDTH = 18
LEAD_WARN_COLOR = rl.Color(255, 115, 0, 255)
LEAD_NEAR_COLOR = rl.Color(255, 0, 21, 255)
TEXT = rl.Color(255, 255, 255, 235)
TEXT_DIM = rl.Color(255, 255, 255, 170)

M_TO_FT = 3.28084


@dataclass(frozen=True)
class LeadInfo:
  distance: str   # "42"
  distance_unit: str  # "m" / "ft"
  closing: str    # "-12" km/h or mph, signed, "" when steady
  level: int      # 0 normal, 1 closing, 2 closing fast and near


def clock_texts(now: datetime) -> tuple[str, str]:
  """('HH:MM', 'MM-DD(요일)'); the weekday goes through tr() so the Korean catalog supplies it and the font atlas has its glyph."""
  weekdays = (tr("Mon"), tr("Tue"), tr("Wed"), tr("Thu"), tr("Fri"), tr("Sat"), tr("Sun"))
  return now.strftime("%H:%M"), f"{now:%m-%d}({weekdays[now.weekday()]})"


def lead_info(present: bool, d_rel: float, v_rel: float, is_metric: bool, previous: LeadInfo | None = None) -> LeadInfo | None:
  """v_rel is m/s, negative while the gap closes. Closing is flagged from 1 m/s; fast and near is under 3 s to contact."""
  if not present or not math.isfinite(d_rel) or not math.isfinite(v_rel) or d_rel <= 0:
    return None
  if is_metric:
    distance, unit, speed_factor = d_rel, tr("m"), CV.MS_TO_KPH
  else:
    distance, unit, speed_factor = d_rel * M_TO_FT, tr("ft"), CV.MS_TO_MPH
  closing_speed = v_rel * speed_factor
  closing = f"{round(closing_speed):+d}" if abs(v_rel) >= 0.5 else ""
  level = 0
  if v_rel <= -1.0:
    level = 2 if d_rel / -v_rel < 3.0 else 1
  # A small deadband around each rounding boundary suppresses one-digit jitter.
  rounded = round(distance)
  if previous is not None and previous.distance_unit == unit and abs(distance - int(previous.distance)) < 0.65:
    rounded = int(previous.distance)
  return LeadInfo(str(rounded), unit, closing, level)


def blindspot_sides(left: bool, right: bool, left_blinker: bool, right_blinker: bool) -> tuple[float, float]:
  """Bar strength per side: full when the matching blinker is on (a lane change is being asked for), faint otherwise."""
  return (1.0 if left_blinker else 0.45) if left else 0.0, (1.0 if right_blinker else 0.45) if right else 0.0


@cache
def _navi_master():
  # One attempt per UI process, including when the road widget is rebuilt.
  try:
    return messaging.SubMaster(["oniqNavi"])
  except (messaging.IpcError, OSError):
    cloudlog.exception("HUD: oniqNavi setup failed, disabled until UI restart")
    return None


class OniqHudExtras(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._enabled_until = 0.0
    self._on = False
    self._show_navi = False
    self._show_next_turn = False
    self._signal_shadow_on = False
    self._light_notice_on = False
    self._font_bold = gui_app.font(FontWeight.BOLD)
    self._font_medium = gui_app.font(FontWeight.MEDIUM)
    self._font_display = gui_app.font(FontWeight.DISPLAY)
    self._navi_hud = OniqNaviHud()
    self._sign: HudSign | None = None
    self._lead_info: LeadInfo | None = None
    self._lead_started_time = 0.0

  @property
  def on(self) -> bool:
    now = time.monotonic()
    if now >= self._enabled_until:
      self._enabled_until = now + PARAM_REFRESH_S
      self._on = self._params.get_bool(PARAM)
      self._show_navi = self._params.get_bool("OniqNavi")
      self._show_next_turn = self._params.get_bool("OniqNextTurn")
      self._signal_shadow_on = self._params.get_bool("OniqSignalShadow")
      self._light_notice_on = self._params.get_bool("OniqLightNotice")
    return self._on

  @property
  def signal_shadow_on(self) -> bool:
    _ = self.on  # Refresh the shared parameter cache independently of OniqHudExtras.
    return self._signal_shadow_on

  @property
  def light_notice_on(self) -> bool:
    _ = self.on  # as signal_shadow_on
    return self._light_notice_on

  @property
  def next_turn_on(self) -> bool:
    _ = self.on  # as signal_shadow_on
    return self._show_next_turn

  def _text_center(self, font: rl.Font, text: str, size: int, cx: float, y: float, color: rl.Color) -> None:
    w = measure_text_cached(font, text, size)
    rl.draw_text_ex(font, text, rl.Vector2(cx - w.x / 2, y), size, 0, color)

  def _render(self, rect: rl.Rectangle) -> None:
    """The right side panel: clock, date, lead car, device temperature, top to bottom."""
    if not self.on:
      self._lead_info = None
      return
    cx = rect.x + rect.width / 2
    time_text, date_text = clock_texts(datetime.now())
    self._text_center(self._font_bold, time_text, 30, cx, rect.y + 14, TEXT)
    self._text_center(self._font_medium, date_text, 17, cx, rect.y + 48, TEXT_DIM)

    if self._lead_started_time != ui_state.started_time:
      self._lead_started_time = ui_state.started_time
      self._lead_info = None
    if ui_state.started and ui_state.received_since_started('radarState'):
      lead = ui_state.sm['radarState'].leadOne
      self._lead_info = lead_info(lead.present, lead.dRel, lead.vRel, ui_state.is_metric, self._lead_info)
    else:
      self._lead_info = None
    if (info := self._lead_info) is not None:
      color = (TEXT, LEAD_WARN_COLOR, LEAD_NEAR_COLOR)[info.level]
      self._text_center(self._font_display, info.distance, 54, cx, rect.y + 84, color)
      self._text_center(self._font_medium, info.distance_unit, 20, cx, rect.y + 140, TEXT_DIM)
      if info.closing:
        self._text_center(self._font_bold, info.closing, 26, cx, rect.y + 164, color)

    temps = ui_state.sm['deviceState'].cpuTempC
    if ui_state.started and len(temps):
      self._text_center(self._font_medium, f"{round(max(temps))}°", 17, cx, rect.y + rect.height - 30, TEXT_DIM)

  def _navi(self):
    """The oniqNavi message from its own SubMaster (ui_state does not subscribe to it); None while the service is not up."""
    sm = _navi_master()
    if sm is None:
      return None
    try:
      sm.update(0)
    except (messaging.IpcError, capnp.KjException, OSError, ValueError):
      report_read_failure("oniqNavi")
      return None
    if sm.alive["oniqNavi"] and sm.valid["oniqNavi"] and 0 <= time.monotonic_ns() - sm.logMonoTime["oniqNavi"] <= MAX_AGE_NS:
      return sm["oniqNavi"]
    return None

  def render_navi(self, rect: rl.Rectangle) -> None:
    """Stock-navi items over the camera; call inside the camera scissor."""
    if not ui_state.started:
      self._sign = None
      return
    published = self._navi()
    bump = navi_bump(published)
    turn = preview_turn(published) if self.next_turn_on else None
    if not self.on:
      self._sign = None
      if bump is not None or turn is not None:
        self._navi_hud.render(rect, NaviView(bump=bump, turn=turn))
      return
    navi = published if self._show_navi else None
    view = replace(navi_view(navi), bump=bump)
    if self.next_turn_on:
      view = replace(view, turn=turn)
    sm = ui_state.sm
    if (navi is None and ui_state.is_metric and ui_state.received_since_started("carParams") and
        sm.valid["carParams"] and sm["carParams"].carFingerprint == "HYUNDAI_IONIQ_9"):
      # Keep the optional navid (and any consumers of its output) untouched.
      if self._sign is None or self._sign.started_time != ui_state.started_time:
        self._sign = HudSign(ui_state.started_time)
      view = replace(view, limit_kph=self._sign.update())
    else:
      self._sign = None
      if not ui_state.is_metric:
        view = replace(view, limit_kph=None)
    self._navi_hud.render(rect, view)

  def render_edges(self, rect: rl.Rectangle) -> None:
    """Blind-spot bars on the camera edges; call inside the camera scissor."""
    if not self.on or not ui_state.started or not ui_state.received_since_started('carState'):
      return
    car_state = ui_state.sm['carState']
    left, right = blindspot_sides(car_state.leftBlindspot, car_state.rightBlindspot, car_state.leftBlinker, car_state.rightBlinker)
    pulse = 0.75 + 0.25 * math.sin(rl.get_time() * 8.0)
    clear = rl.Color(*BSD_ORANGE, 0)
    if left:
      rl.draw_rectangle_gradient_h(int(rect.x), int(rect.y), BSD_BAR_WIDTH, int(rect.height), rl.Color(*BSD_ORANGE, int(220 * left * pulse)), clear)
    if right:
      rl.draw_rectangle_gradient_h(int(rect.x + rect.width) - BSD_BAR_WIDTH, int(rect.y), BSD_BAR_WIDTH, int(rect.height), clear,
                                   rl.Color(*BSD_ORANGE, int(220 * right * pulse)))
