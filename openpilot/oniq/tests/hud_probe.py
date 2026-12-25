"""Drives the real comma four screens with the driving-screen extras, in a fresh process (see oniq/ko/render_check.py for why).

  python -m openpilot.oniq.tests.hud_probe <scenario> --out result.json

Scenarios: toggle (the settings entry), road (AugmentedRoadView with the extras on and off), navi (OniqNaviHud). Each reports
what was drawn (texts, blind-spot gradient bars) so tests/test_oniq_hud_render.py can assert on it.
"""
import argparse
import atexit
import json
import os
import sys
from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest import mock

_prefix = None
if __name__ == "__main__":
  os.environ["SCALE"] = "1"
  os.environ["OFFSCREEN"] = "1"
  from openpilot.common.prefix import OpenpilotPrefix
  _prefix = OpenpilotPrefix()
  _prefix.__enter__()
  atexit.register(_prefix.__exit__, None, None, None)

import raylib_nb as rl

from openpilot.common.params import Params

WIDTH, HEIGHT = 536, 240


def spot(valid=False, distance=0.0, kph=0, onPath=True):
  return NS(valid=valid, distance=distance, kph=kph, kind=0, onPath=onPath)


def navi_message(**over):
  base = {
    "enabled": True, "error": "",
    "hda": NS(valid=False, limitKph=0, linkClass=0, frwInfo=0, mapSource=0, tunnel=False),
    "guidance": NS(valid=False, state=0, pathIndex=0),
    "nextTurn": NS(valid=False, direction=0, distance=0.0),
    "clusterSign": NS(valid=False, kph=0), "statusSign": NS(valid=False, kph=0),
    "camera": spot(), "bump": spot(), "schoolZone": spot(),
    "curve": NS(valid=False, distance=0.0, curvature=0.0, refKph=0.0, roadAllowed=False),
  }
  base.update(over)
  return NS(**base)


class Drawn:
  """What the draw calls of one frame put on screen: texts and blind-spot gradient bars."""
  def __init__(self):
    self.texts: list[str] = []
    self.bars: list[tuple[int, int]] = []  # (x, alpha at its strong end)
    self.line_xs: list[float] = []  # x of both ends of every line (the turn arrow)

  def __enter__(self):
    inner_text, inner_bar, inner_line = rl.draw_text_ex, rl.draw_rectangle_gradient_h, rl.draw_line_ex

    def line(start, end, thick, tint):
      self.line_xs += [start.x, end.x]
      return inner_line(start, end, thick, tint)

    def text(font, value, position, size, spacing, tint):
      self.texts.append(value)
      return inner_text(font, value, position, size, spacing, tint)

    def bar(x, y, w, h, left, right):
      self.bars.append((x, max(left.a, right.a)))
      return inner_bar(x, y, w, h, left, right)

    self._saved = (inner_text, inner_bar, inner_line)
    vars(rl).update(draw_text_ex=text, draw_rectangle_gradient_h=bar, draw_line_ex=line)
    return self

  def __exit__(self, *exc):
    vars(rl).update(draw_text_ex=self._saved[0], draw_rectangle_gradient_h=self._saved[1], draw_line_ex=self._saved[2])

  def report(self) -> dict:
    return {"texts": self.texts, "bars": self.bars, "line_xs": self.line_xs}


def frame(draw) -> dict:
  with Drawn() as drawn:
    rl.begin_drawing()
    rl.clear_background(rl.BLACK)
    draw()
    rl.end_drawing()
  return drawn.report()


def _toggle() -> dict:
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
  from openpilot.system.ui.lib.application import MousePos

  layout = DrivingLayoutMici()
  controls = [c for c in layout._scroller.items if isinstance(c, BigParamControl) and c.param == "OniqHudExtras"]
  out = {"in_scroller": len(controls), "refreshed": any(param == "OniqHudExtras" for param, _ in layout._refresh_toggles)}
  if controls:
    params = Params()
    out["before"] = params.get_bool("OniqHudExtras")
    controls[0]._handle_mouse_release(MousePos(0, 0))
    out["after_tap"] = params.get_bool("OniqHudExtras")
    controls[0]._handle_mouse_release(MousePos(0, 0))
    out["after_second_tap"] = params.get_bool("OniqHudExtras")
  return out


@contextmanager
def onroad(car_state=None, radar_state=None):
  """ui_state as if the car were started and sent these messages; restored afterwards."""
  from openpilot.cereal import messaging
  from openpilot.selfdrive.ui.ui_state import ui_state
  sm = ui_state.sm
  saved_flags = ui_state.started, ui_state._started_frame
  saved = {s: (sm.data[s], sm.recv_frame[s]) for s in ("carState", "radarState")}
  ui_state.started, ui_state._started_frame = True, 0
  try:
    for service, fill in (("carState", car_state), ("radarState", radar_state)):
      msg = messaging.new_message(service)
      if fill is not None:
        fill(getattr(msg, service))
      sm.data[service], sm.recv_frame[service] = getattr(msg, service), 1
    yield ui_state
  finally:
    ui_state.started, ui_state._started_frame = saved_flags
    for service, (data, recv) in saved.items():
      sm.data[service], sm.recv_frame[service] = data, recv


def _road_frame(view, navi) -> dict:
  with mock.patch.object(view, "_switch_stream_if_needed"), mock.patch.object(view, "_update_calibration"), \
       mock.patch.object(view._oniq_hud, "_navi", return_value=navi), \
       mock.patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.CameraView._render"), \
       mock.patch.object(view._model_renderer, "render"), mock.patch.object(view._hud_renderer, "render"):
    view.set_rect(rl.Rectangle(0, 0, WIDTH, HEIGHT))
    view._oniq_hud._enabled_until = 0.0  # re-read the param now
    return frame(lambda: view._render(view.rect))


def _road() -> dict:
  from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import AugmentedRoadView
  params = Params()
  params.put_bool("OniqNavi", True, block=True)
  navi = navi_message(clusterSign=NS(valid=True, kph=60), camera=spot(True, 300.0, 80),
                      curve=NS(valid=True, distance=200.0, curvature=0.01, refKph=75.0, roadAllowed=True))

  def bsd(car):
    car.leftBlindspot = True

  def lead(radar):
    radar.leadOne.present, radar.leadOne.dRel, radar.leadOne.vRel = True, 30.0, float("-inf")

  out = {}
  view = AugmentedRoadView()
  with onroad(car_state=bsd, radar_state=lead) as ui, mock.patch.object(ui, "is_metric", True):
    for name, value in (("off", False), ("on", True)):
      params.put_bool("OniqHudExtras", value, block=True)
      out[name] = _road_frame(view, navi)


    def finite_lead(radar):
      radar.leadOne.present, radar.leadOne.dRel, radar.leadOne.vRel = True, 30.0, -5.0

  with onroad(car_state=bsd, radar_state=finite_lead) as ui, mock.patch.object(ui, "is_metric", False):
    out["finite_lead"] = _road_frame(view, navi)
  return out


def _navi() -> dict:
  from openpilot.selfdrive.ui.mici.onroad.oniq_navi_hud import OniqNaviHud, navi_view
  hud = OniqNaviHud()
  rect = rl.Rectangle(0, 0, WIDTH - 100, HEIGHT)
  curve = NS(valid=True, distance=200.0, curvature=0.01, refKph=75.0, roadAllowed=True)
  guided = NS(valid=True, state=1, pathIndex=0)
  cases = {
    "curve": navi_message(curve=curve),
    "spot_over_curve": navi_message(curve=curve, camera=spot(True, 300.0, 80)),
    "turn": navi_message(nextTurn=NS(valid=True, direction=1, distance=230.0), guidance=guided),
    "limit": navi_message(clusterSign=NS(valid=True, kph=60)),
    "nothing": navi_message(),
  }
  return {name: frame(lambda n=navi: hud.render(rect, navi_view(n))) for name, navi in cases.items()}


def _navi_live() -> dict:
  """The extras' own oniqNavi subscription (OniqHudExtras._navi) on real oniqNavi messages, drawn by the real renderer."""
  import time
  from openpilot.cereal import messaging
  from openpilot.selfdrive.ui.mici.onroad.oniq_hud import OniqHudExtras
  from openpilot.selfdrive.ui.mici.onroad.oniq_navi_hud import OniqNaviHud, navi_view

  def sign(navi):
    navi.clusterSign.valid, navi.clusterSign.kph = True, 70

  def turn(direction):
    def fill(navi):
      navi.guidance.valid, navi.guidance.state = True, 1
      navi.nextTurn.valid, navi.nextTurn.direction, navi.nextTurn.distance = True, direction, 230.0
    return fill

  def spot(name, distance, kph=0):
    def fill(navi):
      s = getattr(navi, name)
      s.valid, s.distance, s.kph, s.onPath = True, distance, kph, True
    return fill

  def curve(navi):
    navi.curve.valid, navi.curve.roadAllowed, navi.curve.distance, navi.curve.refKph = True, True, 200.0, 75.0

  cases = {"sign": sign, "turn_left": turn("left"), "turn_right": turn("right"), "camera": spot("camera", 300.0, 80),
           "bump": spot("bump", 120.0), "school": spot("schoolZone", 250.0, 30), "curve": curve}
  extras = OniqHudExtras()
  hud = OniqNaviHud()
  rect = rl.Rectangle(0, 0, WIDTH - 100, HEIGHT)
  out: dict = {"before_publish": extras._navi() is None}
  pm = messaging.PubMaster(["oniqNavi"])
  for name, fill in cases.items():
    result = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and result is None:
      msg = messaging.new_message("oniqNavi", valid=True)
      msg.oniqNavi.enabled = True
      fill(msg.oniqNavi)
      pm.send("oniqNavi", msg)
      time.sleep(0.05)
      navi = extras._navi()
      if navi is not None and navi.enabled and navi_view(navi) != navi_view(None):
        result = frame(lambda n=navi: hud.render(rect, navi_view(n)))
    out[name] = result
  out["limit_kph"] = 70 if out["sign"] and "70" in out["sign"]["texts"] else None
  return out


def _model_stop_toggle() -> dict:
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import MousePos

  key = "SmoothModelStop"
  Params().put_bool(key, True, block=True)

  def control(panel):
    item, = [c for c in panel._scroller.items if isinstance(c, BigParamControl) and c.param == key]
    return item

  layout = DrivingLayoutMici()
  toggle = control(layout)
  ui_state.has_longitudinal_control = False
  out = {"stock_visible": toggle.is_visible}
  ui_state.has_longitudinal_control = True
  out["long_visible"] = toggle.is_visible
  out["initial"] = toggle._checked
  toggle._handle_mouse_release(MousePos(0, 0))
  out["after_tap"] = Params().get_bool(key)
  reopened = control(DrivingLayoutMici())
  out["reopened"] = reopened._checked
  reopened._handle_mouse_release(MousePos(0, 0))
  out["after_second_tap"] = Params().get_bool(key)
  layout._update_toggles()
  out["refreshed"] = toggle._checked
  return out


def _close_up() -> dict:
  """The note that closing up is off, on the real road view and from real oniqGapView messages."""
  import time
  from opendbc.car.structs import car
  from openpilot.cereal import messaging
  from openpilot.oniq.closeup import note
  from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import AugmentedRoadView
  params = Params()
  params.put_bool("OniqCloseUp", True, block=True)
  view = AugmentedRoadView()
  pm = messaging.PubMaster(["oniqGapView"])
  cp = car.CarParams.new_message(carFingerprint="HYUNDAI_IONIQ_9")
  manager = messaging.new_message("managerState")
  manager.managerState.processes = [{"name": "gapviewd", "running": True}]

  def draw(resting=False, running=True, kph=0.0, alert=None, wait=0.0):
    msg = messaging.new_message("oniqGapView")
    msg.oniqGapView.resting = resting
    pm.send("oniqGapView", msg)
    time.sleep(0.05)
    manager.managerState.processes[0].running = running

    def speed(car_state):
      car_state.vEgo = kph/3.6
    with onroad(car_state=speed) as ui, mock.patch.object(ui, "has_longitudinal_control", True), \
         mock.patch.object(ui, "CP", cp), \
         mock.patch.dict(ui.sm.data, managerState=manager.managerState), mock.patch.dict(ui.sm.alive, managerState=True), \
         mock.patch.object(view._alert_renderer, "will_render", return_value=(alert, False)), mock.patch.object(view._alert_renderer, "render"):
      for pause in (0.0, wait):
        time.sleep(pause)
        view._oniq_close_up._refresh_at = 0.0
        texts = _road_frame(view, None)["texts"]
    return [t for t in texts if t.startswith("closer stop")]

  out = {"warmup": draw()}  # the first message to a new subscriber may be lost
  alert = NS(alert_type="fcw/warning", status=0, visual_alert=0)
  out |= {"works": draw(), "rests": draw(resting=True), "rests_at_60": draw(resting=True, kph=60.0), "rests_under_an_alert": draw(resting=True, alert=alert),
          "works_again": draw()}
  with mock.patch.object(note, "START", 0.1):
    out["ended"] = draw(running=False, wait=0.2)
  params.put_bool("OniqCloseUp", False, block=True)
  out["setting_off"] = draw(resting=True)
  return out


def _light_notice() -> dict:
  """The light notice in the right panel for each kind of light, with a car ahead, and with the setting off."""
  from openpilot.oniq.signal6 import notice
  from openpilot.selfdrive.ui.mici.onroad.oniq_signal import OniqSignalIndicator

  def lead(radar):
    radar.leadOne.present, radar.leadOne.dRel = True, 30.0

  params = Params()
  rect = rl.Rectangle(WIDTH - 72, 0, 72, HEIGHT)
  cases = {"green": (notice.GREEN_ON, None, True), "arrow": (notice.ARROW_ON, None, True), "both": (notice.BOTH_ON, None, True),
           "green_behind_car": (notice.GREEN_ON, lead, True), "nothing": (None, None, True), "off": (notice.GREEN_ON, None, False)}
  out = {}
  for name, (kind, radar, on) in cases.items():
    params.put_bool("OniqLightNotice", on, block=True)
    circles: list[float] = []
    inner = rl.draw_circle_v
    with onroad(radar_state=radar), mock.patch.object(notice, "visible", return_value=kind), \
         mock.patch.object(rl, "draw_circle_v", lambda c, r, t, circles=circles, inner=inner: (circles.append(c.x), inner(c, r, t))[1]):
      widget = OniqSignalIndicator()
      out[name] = {**frame(lambda w=widget: w.render(rect)), "circles": circles}
  return out


SCENARIOS = {"light-notice": _light_notice, "close-up": _close_up, "model-stop": _model_stop_toggle, "toggle": _toggle,
             "road": _road, "navi": _navi, "navi-live": _navi_live}


def main(argv: list[str]) -> None:
  if _prefix is None:
    raise SystemExit("run it as its own process: python -m openpilot.oniq.tests.hud_probe")
  parser = argparse.ArgumentParser()
  parser.add_argument("scenario", choices=sorted(SCENARIOS))
  parser.add_argument("--out", required=True)
  args = parser.parse_args(argv)
  from openpilot.system.ui.lib.application import gui_app
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  gui_app.init_window("oniq hud probe")
  with open(args.out, "w", encoding="utf-8") as f:
    json.dump(SCENARIOS[args.scenario](), f, ensure_ascii=False)


if __name__ == "__main__":
  main(sys.argv[1:])
