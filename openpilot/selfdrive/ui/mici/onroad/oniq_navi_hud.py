"""oniq: stock-navi items on the driving screen (speed-limit sign, next turn, camera / bump / school zone, curve).

Reads the oniqNavi message (OniqNavi in cereal/custom.capnp, published by oniq/navi/navid when OniqNavi=1) and draws only
parts whose own `valid` flag is true: an absent part is not a zero. Display only. `navi_view` takes any object with the
OniqNavi field names, so it is tested on plain namespaces. Carrot did this from its own navi message (hud_renderer
`_draw_set_speed` speed-limit sign and turn box); here the source is the factory navi.
"""
from dataclasses import dataclass
from itertools import pairwise

import raylib_nb as rl
from openpilot.oniq.navi.bump_display import BY_CAMERA, BumpDisplay, navi_bump
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached

TURN_SHOW_M = 1000.0
TURN_PAST_M = 10.0  # the navigation counts to the near side of the junction, the car turns a little later
SPOT_SHOW_M = 1000.0
CURVE_SHOW_M = 500.0

SPOT_CAMERA, SPOT_SCHOOL = "speed_camera", "school"
RED = rl.Color(230, 20, 30, 255)
AMBER = rl.Color(255, 160, 0, 255)
WHITE = rl.Color(255, 255, 255, 240)


@dataclass(frozen=True)
class NaviView:
  limit_kph: int | None = None
  turn: tuple[str, float] | None = None       # ("left" | "right", metres)
  spot: tuple[str, float, int] | None = None  # (SPOT_*, metres, kph, 0 for none)
  curve: tuple[float, int] | None = None      # (metres, reference kph)
  bump: BumpDisplay | None = None


def _limit(navi) -> int | None:
  """Cluster then status. HDA can describe a warning ahead, not the posted sign."""
  for sign in (navi.clusterSign, navi.statusSign):
    if sign.valid and 0 < sign.kph < 127:
      return int(sign.kph)
  return None


def _direction(direction) -> str:
  """"left" or "right". A capnp Direction enum is not an int or a str, but compares equal to its ordinal and its name; plain test objects use the ordinal."""
  return "left" if direction in (0, "left") else "right"


def _turn(navi) -> tuple[str, float] | None:
  turn = navi.nextTurn
  if not (navi.guidance.valid and turn.valid and 0.0 <= turn.distance <= TURN_SHOW_M):
    return None
  return (_direction(turn.direction), float(turn.distance))


def preview_turn(navi) -> tuple[str, float] | None:
  """The next turn for the setting OniqNextTurn: from 30 degrees up, distance corrected (oniq/navi/turn_preview.py)."""
  if navi is None or not navi.enabled or navi.error:
    return None
  turn = navi.turnPreview
  if not (turn.valid and -TURN_PAST_M <= turn.distance <= TURN_SHOW_M):
    return None
  return (_direction(turn.direction), max(float(turn.distance), 0.0))


def _spot(navi) -> tuple[str, float, int] | None:
  """The nearest camera or school zone that is still ahead (and on the guided path when guidance is on)."""
  found = []
  for kind, spot, limit in ((SPOT_CAMERA, navi.camera, SPOT_SHOW_M), (SPOT_SCHOOL, navi.schoolZone, SPOT_SHOW_M)):
    if not spot.valid or not 0.0 <= spot.distance <= limit:
      continue
    if navi.guidance.valid and navi.guidance.state == 1 and not spot.onPath:
      continue
    found.append((float(spot.distance), kind, int(spot.kph)))
  if not found:
    return None
  distance, kind, kph = min(found)
  return kind, distance, kph


def _curve(navi) -> tuple[float, int] | None:
  curve = navi.curve
  if curve.valid and curve.roadAllowed and 0.0 <= curve.distance <= CURVE_SHOW_M and curve.refKph > 0:
    return float(curve.distance), int(curve.refKph)
  return None


def navi_view(navi) -> NaviView:
  if navi is None or not navi.enabled or navi.error:
    return NaviView()
  return NaviView(_limit(navi), _turn(navi), _spot(navi), _curve(navi), navi_bump(navi))


def distance_text(metres: float) -> str:
  if metres >= 1000:
    return f"{metres / 1000:.1f}{tr('km')}"
  return f"{round(metres / 10) * 10 if metres >= 100 else round(metres)}{tr('m')}"


def turn_distance_text(metres: float) -> str:
  """In the steps of the stock navigation, 100 m and then 10 m: the place is not known better than that."""
  return distance_text(round(metres, -2) if metres >= 300 else round(metres, -1))


class OniqNaviHud:
  """Draws a NaviView over the camera: limit sign top right, turn and spot rows along the bottom."""

  def __init__(self):
    self._font = gui_app.font(FontWeight.BOLD)
    self._font_medium = gui_app.font(FontWeight.MEDIUM)

  def _text(self, font, text: str, size: int, x: float, y: float, color: rl.Color, center: bool = False) -> float:
    w = measure_text_cached(font, text, size)
    rl.draw_text_ex(font, text, rl.Vector2(x - w.x / 2 if center else x, y), size, 0, color)
    return w.x

  def render(self, rect: rl.Rectangle, view: NaviView) -> None:
    if view.limit_kph is not None:
      self._draw_limit(rect.x + rect.width - 52, rect.y + 46, view.limit_kph)
    y = rect.y + rect.height - 44
    if view.turn is not None:
      self._draw_turn(rect.x + 18, y - 28, *view.turn)  # above the steering effort bar, which grows to both sides
    if view.spot is not None:
      self._draw_spot(rect.x + rect.width - 18, y, *view.spot)
    if view.bump is not None:
      self._draw_bump(rect.x + rect.width - 18, y - 29 if view.spot is not None else y, view.bump)
    if view.curve is not None and view.spot is None and view.bump is None:
      self._draw_curve(rect.x + rect.width - 18, y, *view.curve)

  def _draw_limit(self, cx: float, cy: float, kph: int) -> None:
    c = rl.Vector2(cx, cy)
    rl.draw_circle_v(c, 30, RED)
    rl.draw_circle_v(c, 22, rl.WHITE)
    self._text(self._font, str(kph), 28 if kph < 100 else 24, cx, cy - 14, rl.BLACK, center=True)

  def _draw_turn(self, x: float, y: float, direction: str, metres: float) -> None:
    sign = -1 if direction == "left" else 1
    cx = x + (42 if direction == "left" else 18)  # the arrow takes the same width on both sides
    # an arrow bent toward the turn, drawn from lines so it needs no glyph
    rl.draw_line_ex(rl.Vector2(cx, y + 34), rl.Vector2(cx, y + 14), 6, WHITE)
    rl.draw_line_ex(rl.Vector2(cx, y + 14), rl.Vector2(cx + sign * 16, y + 14), 6, WHITE)
    tip = rl.Vector2(cx + sign * 24, y + 14)
    rl.draw_line_ex(tip, rl.Vector2(tip.x - sign * 12, y + 2), 6, WHITE)
    rl.draw_line_ex(tip, rl.Vector2(tip.x - sign * 12, y + 26), 6, WHITE)
    self._text(self._font, turn_distance_text(metres), 30, x + 52, y + 2, WHITE)

  def _draw_spot(self, right: float, y: float, kind: str, metres: float, kph: int) -> None:
    label = {SPOT_CAMERA: tr("camera"), SPOT_SCHOOL: tr("school zone")}[kind]
    text = f"{label} {kph} {distance_text(metres)}" if kph else f"{label} {distance_text(metres)}"
    w = measure_text_cached(self._font, text, 24).x
    self._text(self._font, text, 24, right - w, y + 6, AMBER)

  def _draw_bump(self, right: float, y: float, bump: BumpDisplay) -> None:
    source = tr("camera detection") if bump.source == BY_CAMERA else tr("map")
    label = f"{tr('speed bump')} ({source})"
    if bump.slowing:
      label = f"{label} - {tr('slowing down')}"
    text = f"{label} {distance_text(bump.distance)}"
    x = right - measure_text_cached(self._font, text, 24).x
    color = AMBER if bump.slowing else WHITE
    self._text(self._font, text, 24, x, y + 6, color)
    left = x - 29
    points = ((left, y + 23), (left + 5, y + 23), (left + 10, y + 16),
              (left + 16, y + 16), (left + 21, y + 23), (left + 25, y + 23))
    for start, end in pairwise(points):
      rl.draw_line_ex(rl.Vector2(*start), rl.Vector2(*end), 2.5, color)

  def _draw_curve(self, right: float, y: float, metres: float, ref_kph: int) -> None:
    text = f"{tr('curve')} {ref_kph} {distance_text(metres)}"
    w = measure_text_cached(self._font, text, 24).x
    self._text(self._font, text, 24, right - w, y + 6, AMBER)
