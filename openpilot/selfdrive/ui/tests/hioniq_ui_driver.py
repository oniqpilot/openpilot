"""Drives the real hioniq widgets in a hidden window and prints what happened as one JSON line.

Run by test_hioniq_ui_flows.py in its own process (a raylib window is per process), with that test's OPENPILOT_PREFIX:
  python hioniq_ui_driver.py <scenario>
"""
import json
import os
import sys
import time

import pyray as rl

os.environ.setdefault("SCALE", "1")

from openpilot.common.params import Params

TOKEN = "Qm3x-T9pL_aZ2kVw"


def main(scenario: str) -> dict:
  params = Params()
  params.put("LanguageSetting", os.environ.get("IONPILOT_UI_LANGUAGE", "main_ko"))
  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
  from openpilot.system.ui.lib.application import MousePos, gui_app
  if scenario == "update_settings_note_displacement":
    # Keep the device width for elision and make the third note fully visible.
    gui_app._height = gui_app._scaled_height = 260
  gui_app.init_window("hioniq ui driver")
  frames = gui_app.render()

  def run(seconds: float = 0.0, count: int = 3) -> None:
    end = time.monotonic() + seconds
    for _ in range(count):
      next(frames)
    while time.monotonic() < end:
      next(frames)

  def top() -> str:
    return type(gui_app._nav_stack[-1]).__name__

  tap = MousePos(0, 0)
  out: dict = {}

  if scenario == "big_toggles":
    from openpilot.selfdrive.hioniq_setup.setupd import may_run
    from openpilot.selfdrive.ui.layouts.settings.developer import DeveloperLayout

    params.put_bool("HioniqBridgeEnabled", False)
    params.put_bool("HioniqSetupOpen", True)
    dev = DeveloperLayout()
    gui_app.push_widget(dev)
    run()
    for name, item, key in (("bridge", dev._hioniq_toggle, "HioniqBridgeEnabled"),
                            ("terminal", dev._web_terminal_toggle, "IonpilotWebTerminalAllowed")):
      item.action_item.toggle._handle_mouse_release(tap)
      out[f"{name}_on"] = (params.get_bool(key), bool(params.get("HioniqBridgeToken")))
      if name == "bridge":
        out["settings_no_setup"] = (params.get_bool("HioniqSetupOpen"), may_run(params, running=False))
      item.action_item.toggle._handle_mouse_release(tap)
      out[f"{name}_off"] = params.get_bool(key)
    return out

  if scenario == "mici_traffic_light":
    return drive_mici_traffic_light(params)
  if scenario == "mici_clock":
    return drive_mici_clock(params)
  if scenario == "mici_parked_clock_date":
    return drive_mici_parked_clock_date(params)
  if scenario == "mici_clock_date_settings":
    return drive_mici_clock_date_settings(params)
  if scenario == "mici_home":
    return drive_home(params, run)
  if scenario == "mici_driving_labels":
    return drive_driving_labels(params, run)

  if scenario == "mici_personality_cycle":
    return drive_personality_cycle(params, run, tap)
  if scenario == "mici_metered_cycle":
    return drive_metered_cycle(run, tap)
  if scenario == "mici_reboot_dialog":
    return drive_reboot_dialog(run, tap)
  if scenario == "mici_home_address":
    return drive_home_address(run)

  if scenario == "language_picker":
    return drive_language(params, run, top)

  if scenario == "phone_setup":
    return drive_phone_setup(params, run, top)

  if scenario == "device_cards":
    return drive_device_cards(run)

  if scenario in ("update_screen", "update_entry", "update_feedback", "update_offer", "update_one_sample", "update_reopen",
                  "update_stays_open", "update_newer_offer", "update_install_when_blocked", "update_picker_after_fetch",
                  "update_picker_during_late_fetch", "update_prompt", "update_settings_visibility", "update_settings_long_version",
                  "update_settings_elided", "update_settings_note_displacement", "update_settings_changed_commit", "update_parked",
                  "update_unrecognized"):
    return drive_update(scenario, params, run, top, tap)

  from openpilot.selfdrive.ui.hioniq_pairing import connect_url

  if scenario == "mici_panel":
    from openpilot.selfdrive.hioniq_setup.setupd import pairing_open
    from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
    from openpilot.selfdrive.ui.mici.layouts.settings.toggles import TogglesLayoutMici

    dev = DeveloperLayoutMici()
    out["developer_has_pairing"] = hasattr(dev, "_hioniq_connect_btn") or hasattr(dev, "_hioniq_toggle")
    toggles = TogglesLayoutMici()
    gui_app.push_widget(toggles)
    run()
    button, bridge = toggles._scroller.items[:2]
    out["first"] = (button is toggles._hioniq_connect_btn, bridge is toggles._hioniq_toggle, button.is_visible)

    def flags():
      return (params.get_bool("HioniqBridgeEnabled"), params.get_bool("HioniqSetupOpen"), pairing_open(params))

    params.put("HioniqBridgeToken", TOKEN)
    out["before"] = flags()
    for enabled in (False, True):
      button._handle_mouse_release(tap)
      layout = gui_app.get_active_widget()
      layout._state._lookup = lambda _: "192.0.2.17"
      layout._state.refresh(rl.get_time(), force=True)
      run(0.4)
      card = layout._scroller.items[0]
      out[f"opened_{enabled}"] = (top(), *flags(), card._qr.available, card._manual.rendered_lines)
      card._manual._handle_mouse_release(tap)
      out["manual"] = (top(), gui_app.get_active_widget()._card.get_value())
      gui_app.pop_widget()
      out["after_dialog"] = flags()
      if enabled:
        # A web update immediately before the pop must be visible before another frame.
        params.put_bool("HioniqBridgeEnabled", False)
      gui_app.pop_widget()
      out[f"closed_{enabled}"] = (*flags(), bridge._checked)
      if not enabled:
        bridge._handle_mouse_release(tap)
        out["toggled_on"] = flags()
    return out

  from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import HioniqConnectLayout
  from openpilot.system.ui.widgets.nav_widget import NAV_BAR_HEIGHT, NAV_BAR_MARGIN

  params.put_bool("HioniqBridgeEnabled", True)
  params.put("HioniqBridgeToken", TOKEN)
  layout = HioniqConnectLayout()
  addr = ["10.0.0.5"]
  layout._state._lookup = lambda iface: addr[0]
  gui_app.push_widget(layout)
  run(0.3)
  card = layout._scroller.items[0]
  out["qr"] = (card._qr._data, card._qr.available)
  out["expected"] = connect_url("10.0.0.5", TOKEN)

  # Spy on the draw call the card's QR uses: what reaches the screen, not only what was allocated.
  drawn: list = []
  real_draw = rl.draw_texture_pro

  def spy_draw(texture, source, dest, origin, rotation, tint):
    drawn.append((texture.id, int(dest.width), int(dest.height), dest.y - layout.rect.y))
    return real_draw(texture, source, dest, origin, rotation, tint)
  rl.draw_texture_pro = spy_draw

  qr_size = gui_app.height - NAV_BAR_MARGIN - NAV_BAR_HEIGHT - 1

  def qr_draws() -> int:
    """QR-sized draws of the card's own texture in the next frames."""
    drawn.clear()
    run(count=3)
    texture = card._qr._texture
    return sum(1 for tid, w, h, _ in drawn if texture is not None and tid == texture.id and (w, h) == (qr_size, qr_size))
  out["qr_draws"] = qr_draws()

  if scenario == "qr_updates":
    out["qr_light_on_dark"] = card._qr._light_on_dark
    out["qr_top_edges"] = [y for tid, _, _, y in drawn if tid == card._qr._texture.id]
    out["nav_handle_bottom"] = NAV_BAR_MARGIN + layout._nav_bar.rect.height
    out["status_top"] = card._status.rect.y - layout.rect.y
    out["qr_modules_top"] = out["qr_top_edges"][-1] + qr_size * card._qr.quiet_zone_fraction
    addr[0] = "10.0.0.6"
    run(1.5)
    out["moved"] = (card._qr._data, card._qr.available)
    params.put("HioniqBridgeToken", "other-token-0001")
    run(1.5)
    out["retokened"] = (card._qr._data, card._qr.available)
    addr[0] = None
    run(1.5)
    out["no_wifi"] = (card._qr._data, card._qr.available)
    out["no_wifi_draws"] = qr_draws()
    return out

  if scenario == "bridge_off":
    params.put_bool("HioniqBridgeEnabled", False)
    run(1.5)
    out["off"] = (card._qr._data, card._qr.available, card._status.text)
    out["off_draws"] = qr_draws()
    return out

  if scenario in ("rotate_confirm", "rotate_cancel"):
    layout._new_token_btn._click_callback()
    run(0.5)
    out["dialog"] = top()
    out["token_while_open"] = params.get("HioniqBridgeToken")
    dialog = gui_app._nav_stack[-1]
    if scenario == "rotate_confirm":
      dialog._slider._confirmed_time = rl.get_time()  # the slider swiped all the way: what a completed drag sets
    else:
      dialog.dismiss()  # swiped down: the back gesture
    run(1.5)
    out["after"] = (top(), params.get("HioniqBridgeToken"), card._qr._data)
    return out

  raise SystemExit(f"unknown scenario {scenario}")


def drive_mici_traffic_light(params):
  from pathlib import Path
  from types import SimpleNamespace

  from pytest import MonkeyPatch

  from openpilot.cereal import messaging
  from openpilot.selfdrive.ui import b1_badge
  from openpilot.selfdrive.ui.mici.layouts import hioniq_connect
  from openpilot.selfdrive.ui.mici.layouts.main import MiciMainLayout
  from openpilot.selfdrive.ui.mici.onroad import confidence_ball, hud_renderer, traffic_light
  from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import AugmentedRoadView
  from openpilot.selfdrive.ui.ui_state import UIStatus, ui_state
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.system.ui.lib.multilang import tr
  from openpilot.system.ui.lib.text_draw import get_text_draw_pos

  params.put("CarSelected3", "test vehicle")
  params.put_int("TrafficLightDetectMode", 0)
  params.put_bool("HioniqBridgeEnabled", True)
  params.put("HioniqBridgeToken", TOKEN)
  ui_state.started = True
  ui_state.started_frame = ui_state.sm.frame
  ui_state.is_metric = True
  ui_state.show_date_time = 1
  ui_state.usbgpu_present = ui_state.usbgpu_active = True
  ui_state.show_model_view = 1  # camera view with the normal no-frame placeholder on Mac
  screen = MiciMainLayout()
  screen._setup = True
  screen._scroller.scroll_panel.set_offset(-2 * gui_app.width)
  normal = AugmentedRoadView()
  rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)

  car_state = messaging.new_message("carState", valid=True)
  car_state.carState.vEgo = 20
  car_state.carState.vCruiseCluster = 90
  car_state.carState.gearShifter = "drive"
  state = messaging.new_message("selfdriveState", valid=True)
  control = messaging.new_message("carControl", valid=True)
  plan = messaging.new_message("longitudinalPlan", valid=True)
  cases = [
    ("off", 0, 0, False, False, False),
    ("idle", 0, 0, False, False, False),
    ("red", 0, 1, False, False, True),
    ("retained-veto", 0, 0, False, False, False),
    ("pairing-countdown", 0, 0, False, False, False),
    ("pairing-right-arrow", 0, 0, False, False, False),
    ("green", 2, 0, False, True, True),
    ("mixed", 0, 3, False, False, False),
    ("wide-brake-hold", 0, 3, False, False, False),
    ("paused", 0, 0, True, False, False),
    ("stop", 1, 0, False, True, True),
    ("stop-uncontrolled", 1, 0, False, False, False),
    ("alert", 0, 0, False, False, False),
    ("alert-fade", 0, 0, False, False, False),
  ]
  out = {}
  folder = os.environ.get("MICI_TRAFFIC_LIGHT_SHOTS")
  gui_label = traffic_light.gui_label
  draw_rounded = rl.draw_rectangle_rounded
  draw_text = rl.draw_text_ex
  draw_circle = rl.draw_circle
  draw_confidence = confidence_ball.draw_circle_gradient
  draw_pairing_label = hioniq_connect.gui_label
  jetson_text = "Jetson 업데이트 필요 · 인터넷 연결 대기"
  panel = screen._onroad_layout
  draw_qr = panel._qr.render
  draw_styled_text = hud_renderer.draw_text_ui_style
  brake_hold_label = tr("brake hold")

  def record_label(rect, *args):
    text = gui_label(rect, *args)
    labels.append((text, rect.x, rect.y, rect.width, rect.height))
    return text

  def record_rect(rect, roundness, segments, color):
    if color.a == 150 and rect.y in (12, 36):  # right-side GPU/Jetson badge background
      badges.append((rect.x, rect.y, rect.width, rect.height))
    elif color.a == 220 and (color.r, color.g, color.b) == (10, 18, 25):
      s3_rects.append((rect.x, rect.y, rect.width, rect.height))
    elif color.a == 190 and rect.width == 84 and rect.height == 78:
      vision_cards.append((rect.x, rect.y, rect.width, rect.height))
    return draw_rounded(rect, roundness, segments, color)

  def record_text(font, text, pos, size, spacing, color):
    if text.startswith("Jetso"):
      jetson.append((text, size))
    return draw_text(font, text, pos, size, spacing, color)

  def record_circle(x, y, radius, color):
    if (color.r, color.g, color.b, color.a) == (255, 70, 70, 245):
      countdowns.append((x - radius, y - radius, 2 * radius, 2 * radius))
    return draw_circle(x, y, radius, color)

  def record_pairing(rect, text, *args, **kwargs):
    pairing.append((rect.x, rect.y, rect.width, rect.height))
    return draw_pairing_label(rect, text, *args, **kwargs)

  def record_qr(rect):
    rendered = draw_qr(rect)
    if rendered:
      qr_rects.append((rect.x, rect.y, rect.width, rect.height))
    return rendered

  def record_styled_text(text, x, y, size, color, **kwargs):
    if text in ("8", "->", brake_hold_label):
      left, top, measured = get_text_draw_pos(kwargs["font"], text, x, y, size, kwargs["align"], kwargs["y_offset"])
      outline = kwargs["border_width"]
      shadow = kwargs["shadow_offset"]
      styled_labels.append((text, left - outline, top - outline, measured.x + outline + shadow, measured.y + outline + shadow))
    return draw_styled_text(text, x, y, size, color, **kwargs)

  def record_confidence(x, y, radius, *colors):
    balls.append((x, y, radius))
    return draw_confidence(x, y, radius, *colors)

  with MonkeyPatch.context() as patch:
    patch.setattr(traffic_light, "gui_label", record_label)
    patch.setattr(hud_renderer, "draw_text_ui_style", record_styled_text)
    patch.setattr(panel._qr, "render", record_qr)
    patch.setattr(b1_badge, "status", lambda _: "ready")
    patch.setattr(b1_badge, "_next", 0)
    patch.setattr(rl, "draw_rectangle_rounded", record_rect)
    patch.setattr(rl, "draw_text_ex", record_text)
    patch.setattr(rl, "draw_circle", record_circle)
    patch.setattr(confidence_ball, "draw_circle_gradient", record_confidence)
    patch.setattr(hioniq_connect, "gui_label", record_pairing)
    countdown_lamps = {"mixed": "red", "wide-brake-hold": "red", "pairing-countdown": "red", "pairing-right-arrow": "right"}
    patch.setattr(panel, "_setup_done", lambda: name not in countdown_lamps)
    patch.setattr(panel._state, "_lookup", lambda _: "192.0.2.10")
    memory = ui_state.params_memory
    patch.setattr(ui_state, "params_memory", SimpleNamespace(
      get=lambda key, *args, **kwargs: json.dumps({"lamp": countdown_lamps[name], "remain": 8, "ts": time.monotonic()})
      if key == "TrafficLight" and name in countdown_lamps else memory.get(key, *args, **kwargs)))
    overlay = panel._driving_overlay
    alert_renderers = {"carrot": overlay._alerts, "mici": normal._alert_renderer}
    if folder:
      # Capture steady HUD states. The set-speed animation has its own flow test.
      for hud in (overlay._hud, normal._hud_renderer):
        patch.setattr(hud, "_draw_cruise_speed_animation", lambda _: None)
    for name, traffic, color, paused, capable, active in cases:
      if name == "idle":
        params.put_int("TrafficLightDetectMode", 2)
        time.sleep(0.55)  # exercise the live setting refresh in both widgets
      wide = name in ("mixed", "wide-brake-hold")
      ui_state.usbgpu_active = not wide
      ui_state.share_data = wide
      car_state.carState.brakeHoldActive = name == "wide-brake-hold"
      ui_state.jetlink_badge = (jetson_text, "loading") if wide else None
      ui_state.status = UIStatus.ENGAGED if active else UIStatus.DISENGAGED
      panel._next_setup_check = 0
      if name == "red":
        normal._confidence_ball._confidence_filter.x = 0.6
      ui_state.CP = SimpleNamespace(openpilotLongitudinalControl=capable)
      state.selfdriveState.enabled = state.selfdriveState.active = active
      state.selfdriveState.alertSize = "full" if name == "alert" else "none"
      state.selfdriveState.alertHudVisual = "steerRequired" if name == "alert" else "none"
      state.selfdriveState.alertStatus = "critical" if name == "alert" else "normal"
      state.selfdriveState.alertText1 = "즉시 운전대를 잡으세요"
      state.selfdriveState.alertText2 = "시스템이 응답하지 않습니다"
      control.carControl.longActive = active
      plan.longitudinalPlan.trafficState = traffic
      plan.longitudinalPlan.signalObservationColor = color
      plan.longitudinalPlan.signalDetectionSuspended = paused
      plan.longitudinalPlan.signalAssistAction = int(name == "retained-veto")
      out[name] = {}
      for view, target in (("carrot", screen), ("mici", normal)):
        now = time.monotonic()
        messages = (car_state, state, control, plan)
        for msg in messages:
          msg.logMonoTime = int(now * 1e9)
        ui_state.sm.update_msgs(now, [msg.as_reader() for msg in messages])
        labels, badges, jetson, countdowns, pairing, balls = [], [], [], [], [], []
        qr_rects, s3_rects, vision_cards, styled_labels = [], [], [], []
        rl.begin_drawing()
        try:
          rl.clear_background(rl.BLACK)
          target.render(rect)
          if folder:
            rl.rl_draw_render_batch_active()
            image = rl.load_image_from_screen()
            try:
              assert (image.width, image.height) == (536, 240)
              assert rl.export_image(image, str(Path(folder) / f"{view}-{name}.png"))
            finally:
              rl.unload_image(image)
        finally:
          rl.end_drawing()
        alerts = alert_renderers[view]
        alert_labels = []
        if name in ("alert", "alert-fade"):
          assert alerts._prev_alert is not None and alerts._alpha_filter.x > 0.01
          for label in (alerts._alert_text1_label, alerts._alert_text2_label):
            alert_labels.append(("".join(label.rendered_lines), label.rect.y,
                                 label.get_content_height(int(label.rect.width))))
        out[name][view] = {"labels": labels, "badges": badges, "alerts": alert_labels,
                           "jetson": jetson, "countdowns": countdowns, "pairing": pairing, "confidence": balls,
                           "qr": qr_rects, "s3": s3_rects, "vision": vision_cards, "styled_labels": styled_labels}
  normal.close()
  return out


def drive_mici_clock(params):
  from pathlib import Path
  from types import SimpleNamespace

  from pytest import MonkeyPatch

  from openpilot.cereal import messaging
  from openpilot.selfdrive.ui import b1_badge
  from openpilot.selfdrive.ui.mici.layouts import flip_clock
  from openpilot.selfdrive.ui.mici.layouts.flip_clock import LOWER, SEPARATOR, SHOW_DATE, SHOW_SECONDS, UPPER
  from openpilot.selfdrive.ui.mici.layouts.main import MiciMainLayout
  from openpilot.selfdrive.ui.mici.layouts.settings.toggles import TogglesLayoutMici
  from openpilot.selfdrive.ui.mici.onroad import hud_renderer
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import MousePos, gui_app
  from openpilot.system.ui.lib.text_measure import measure_text_cached

  params.put("CarSelected3", "test vehicle")
  params.put_bool(SHOW_SECONDS, False)
  ui_state.started = True
  ui_state.started_frame = ui_state.sm.frame
  ui_state.is_metric = True
  ui_state.lat_active = True
  screen = MiciMainLayout()
  panel = screen._onroad_layout
  screen._setup = True
  screen._scroller.scroll_panel.set_offset(-2 * gui_app.width)
  ui_state.usbgpu_present = ui_state.usbgpu_active = True

  car_state = messaging.new_message("carState", valid=True)
  car_state.carState.vEgo = 20
  car_state.carState.vCruiseCluster = 90
  car_state.carState.gearShifter = "drive"
  driver = messaging.new_message("driverStateV2", valid=True)
  dm = messaging.new_message("driverMonitoringState", valid=True)
  dm.driverMonitoringState.activePolicy = "vision"
  dm.driverMonitoringState.visionPolicyState.faceDetected = True
  driver.driverStateV2.leftDriverData.faceOrientation = [0.0, 0.0, 0.0]
  driver.driverStateV2.leftDriverData.faceOrientationStd = [0.1, 0.1, 0.1]
  driver.driverStateV2.leftDriverData.leftEyeProb = 1.0
  driver.driverStateV2.leftDriverData.rightEyeProb = 1.0
  state = messaging.new_message("selfdriveState", valid=True)
  state.selfdriveState.enabled = True
  state.selfdriveState.active = True

  plan = messaging.new_message("longitudinalPlan", valid=True)

  def feed():
    now = time.monotonic()
    driver.driverStateV2.frameId += 1
    for msg in (car_state, driver, dm, state, plan):
      msg.logMonoTime = int(now * 1e9)
    ui_state.sm.update_msgs(now, [msg.as_reader() for msg in (car_state, driver, dm, state, plan)])

  rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)
  folder = os.environ.get("MICI_CLOCK_SHOTS")

  def draw(name=None, *, target=screen):
    feed()
    rl.begin_drawing()
    rl.clear_background(rl.BLACK)
    target.render(rect)
    if folder and name:
      rl.rl_draw_render_batch_active()
      image = rl.load_image_from_screen()
      try:
        assert (image.width, image.height) == (536, 240)
        assert rl.export_image(image, str(Path(folder) / (name + ".png")))
      finally:
        rl.unload_image(image)
    rl.end_drawing()

  overlay = panel._driving_overlay
  labels = overlay._alerts._alert_text1_label
  draws = []
  text = []
  speed_draws = []
  badges = {}
  qr_rects = []
  s3_rects = []
  wheel_tints = []
  extra_textures = []
  alert_text = []
  date_draws = []
  card_tops = []
  card_bottoms = []

  with MonkeyPatch.context() as patch:
    patch.setattr(b1_badge, "status", lambda now: "ready")

    def observe(obj, name, record):
      original = getattr(obj, name)

      def render(*args, **kwargs):
        record(args, kwargs)
        return original(*args, **kwargs)

      patch.setattr(obj, name, render)

    def record_text(args, _):
      label = args[1]
      text.append(label)
      font, _, position, size, spacing, color = args
      if color == SEPARATOR:
        measured = measure_text_cached(font, label, size, spacing)
        date_draws.append((label, position.x, position.y, measured.x, measured.y, size))
      if label == "eGPU" or label.startswith("S3"):
        badges[label] = (args[2].x, args[2].y, args[3])

    observe(rl, "draw_text_ex", record_text)
    observe(hud_renderer, "draw_text_ui_style", lambda args, kw: speed_draws.append((*args[:4], kw["align"])))
    def record_texture(args, _):
      texture, _, destination, _, _, color = args
      if texture.id == overlay._hud._txt_wheel.id:
        wheel_tints.append(color)
      if panel._qr.available and texture.id == panel._qr._texture.id:
        qr_rects.append((destination.x, destination.y, destination.width, destination.height))

    def record_rounded(args, _):
      color = args[3]
      if (color.r, color.g, color.b, color.a) == (10, 18, 25, 220):
        box = args[0]
        s3_rects.append((box.x, box.y, box.width, box.height))

    observe(rl, "draw_texture_pro", record_texture)
    observe(rl, "draw_rectangle_rounded", record_rounded)
    observe(rl, "draw_texture_ex", lambda args, _: extra_textures.append(args[0].id))
    def record_card(args, _):
      box, color = args
      if color == UPPER:
        draws.append("clock")
        card_tops.append(box.y)
      elif color == LOWER:
        card_bottoms.append(box.y + box.height)

    observe(rl, "draw_rectangle_rec", record_card)

    def record_alert(_, __):
      draws.append("alert")
      alert_text.append(labels.text)

    observe(overlay._hud, "render", lambda *_: draws.append("hud"))
    observe(labels, "render", record_alert)
    draw("onroad-cruise-badges")
    first_animation = [item[1:4] for item in speed_draws if item[0] == "90" and item[-1] == "center"]
    params.put_bool(SHOW_SECONDS, True)
    car_state.carState.vCruiseCluster = 92
    speed_draws.clear()
    draw("onroad-cruise-seconds")
    seconds_animation = [item[1:4] for item in speed_draws if item[0] == "92" and item[-1] == "center"]

    time.sleep(0.55)  # Sample a new frame after the transient animation has expired.
    speed_draws.clear()
    draw("onroad-hud")
    steady_speed_text = [item[0] for item in speed_draws if item[-1] == "left_top"]
    steady_animation = [item[0] for item in speed_draws if item[-1] == "center" and item[0] == "92"]
    dm_labels = [label for label in text if label.startswith("DM ")]
    clock_on_driving_hud = "clock" in draws or bool(date_draws)
    with MonkeyPatch.context() as clock_capture:
      wall = int(time.mktime((2026, 12, 6, 15, 4, 0, 0, 0, -1)))
      clock_capture.setattr(flip_clock, "time", SimpleNamespace(time=lambda: wall, localtime=time.localtime, strftime=time.strftime))
      params.put_bool(SHOW_SECONDS, False)
      params.put_bool(SHOW_DATE, False)
      car_state.carState.vCruiseCluster = 41
      plan.longitudinalPlan.cruiseTarget = 43
      speed_draws.clear()
      draws.clear()
      draw(os.environ.get("MICI_CLOCK_OVERLAP_SHOT"))
      eco_hud = [item[0] for item in speed_draws]
      clock_on_eco_hud = "clock" in draws
      plan.longitudinalPlan.cruiseTarget = 0
      params.remove(SHOW_DATE)

    date_layouts = []
    with MonkeyPatch.context() as date_capture:
      date_capture.setattr(ui_state, "started", False)
      parked = screen._connect_layout
      wall = [0]
      date_capture.setattr(flip_clock, "time", SimpleNamespace(time=lambda: wall[0], localtime=time.localtime, strftime=time.strftime))
      date_state = "default" if params.get(SHOW_DATE) is None else "stored"
      for seconds in (False, True):
        params.put_bool(SHOW_SECONDS, seconds)
        for day in range(25, 32):
          wall[0] = int(time.mktime((2025, 12, day, 17, 23, 59, 0, 0, -1)))
          date_draws.clear()
          card_tops.clear()
          card_bottoms.clear()
          draw(f"date-on-seconds-{'on' if seconds else 'off'}" if day == 31 else None, target=parked)
          [(label, x, y, width, height, size)] = date_draws
          assert 0 <= x < x + width <= rect.width
          assert 0 <= y < y + height < min(card_tops)
          assert max(card_bottoms) <= rect.height
          assert size >= 18
          date_layouts.append(label)

      params.put_bool(SHOW_DATE, False)
      for seconds in (False, True):
        params.put_bool(SHOW_SECONDS, seconds)
        date_draws.clear()
        draw(f"date-off-seconds-{'on' if seconds else 'off'}", target=parked)
        assert not date_draws
      params.remove(SHOW_DATE)
      wall[0] = 0
      date_draws.clear()
      draw(target=parked)
      assert not date_draws

    params.put_bool("HioniqBridgeEnabled", True)
    params.put("HioniqBridgeToken", TOKEN)
    with MonkeyPatch.context() as qr_capture:
      qr_capture.setattr(panel, "_setup_done", lambda: False)
      qr_capture.setattr(panel._state, "_lookup", lambda _: "192.0.2.10")
      panel._next_setup_check = 0
      qr_rects.clear()
      s3_rects.clear()
      draw("onroad-qr-badges")
      centered_qr, = qr_rects
      centered_badge, = s3_rects

      qr_rects.clear()
      s3_rects.clear()
      screen._scroller.scroll_panel.set_offset(-2 * gui_app.width + 120)
      draw()
      dragged_qr, = qr_rects
      dragged_badges = s3_rects.copy()

    screen._scroller.scroll_panel.set_offset(-2 * gui_app.width)
    panel.set_position(rect.x, rect.y)
    panel._next_setup_check = 0
    state.selfdriveState.alertText1 = "Pay Attention"
    state.selfdriveState.alertText2 = "Driver Distracted"
    state.selfdriveState.alertType = "driverDistracted2/permanent"
    state.selfdriveState.alertSize = "mid"
    state.selfdriveState.alertStatus = "userPrompt"
    state.selfdriveState.alertHudVisual = "steerRequired"
    wheel_tints.clear()
    extra_textures.clear()
    text.clear()
    card_tops.clear()
    card_bottoms.clear()
    date_draws.clear()
    for _ in range(12 if folder else 1):
      draws.clear()
      draw()
    if folder:
      draws.clear()
      draw("onroad-steer-required")
    wheel = any(tint.r > tint.g for tint in wheel_tints)
    exclamation = overlay._hud._txt_exclamation_point.id in extra_textures
    safety_text = alert_text[-1] if alert_text else ""
    assert panel._configured
    alert_over_hud = "hud" in draws and draws[-1] == "alert"
    clock_on_alert = bool(card_tops or card_bottoms)
    date_on_alert = bool(date_draws)
    dm_during_alert = any(label.startswith("DM ") for label in text)

  params.put_bool(SHOW_SECONDS, False)
  toggles = TogglesLayoutMici()
  toggle = next(item for item in toggles._scroller.items if getattr(item, "param", None) == SHOW_SECONDS)
  rl.begin_drawing()
  toggles.render(rect)
  rl.end_drawing()
  hit = toggle._hit_rect
  assert hit.width > 0 and hit.height > 0
  tap = MousePos(hit.x + hit.width / 2, hit.y + hit.height / 2)
  toggle._handle_mouse_release(tap)
  after_tap = Params().get_bool(SHOW_SECONDS)
  toggle._handle_mouse_release(tap)
  date_toggle = toggles._scroller.items[toggles._scroller.items.index(toggle) + 1]
  assert date_toggle.param == SHOW_DATE and date_toggle._checked
  date_hit = date_toggle._hit_rect
  assert date_hit.width > 0 and date_hit.height > 0
  date_tap = MousePos(date_hit.x + date_hit.width / 2, date_hit.y + date_hit.height / 2)
  date_toggle._handle_mouse_release(date_tap)
  assert Params().get(SHOW_DATE) is False
  date_toggle._handle_mouse_release(date_tap)
  assert Params().get(SHOW_DATE) is True
  return {"dm_labels": dm_labels, "steady_speed_text": steady_speed_text, "steady_animation": steady_animation,
          "first_animation": first_animation, "seconds_animation": seconds_animation, "badges": badges,
          "centered_qr": centered_qr, "centered_badge": centered_badge,
          "dragged_qr": dragged_qr, "dragged_badges": dragged_badges,
          "wheel": wheel, "exclamation": exclamation,
          "safety_text": safety_text, "alert_over_hud": alert_over_hud, "dm_during_alert": dm_during_alert,
          "clock_on_alert": clock_on_alert, "date_on_alert": date_on_alert,
          "toggle_on": after_tap, "toggle_off": not Params().get_bool(SHOW_SECONDS),
          "date_layouts": date_layouts, "date_state": date_state,
          "eco_hud": eco_hud, "clock_on_eco_hud": clock_on_eco_hud, "clock_on_driving_hud": clock_on_driving_hud}


def drive_mici_parked_clock_date(params):
  from types import SimpleNamespace

  from pytest import MonkeyPatch

  from openpilot.selfdrive.ui.mici.layouts import flip_clock
  from openpilot.selfdrive.ui.mici.layouts.main import MiciMainLayout
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import gui_app

  ui_state.started = False
  params.put("CarSelected3", "test vehicle")
  params.put_bool(flip_clock.SHOW_DATE, True)
  panel = MiciMainLayout()._connect_layout
  wall = int(time.mktime((2026, 12, 6, 17, 23, 0, 0, 0, -1)))
  rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)
  dates = []

  def draw():
    dates.clear()
    rl.begin_drawing()
    try:
      panel.render(rect)
    finally:
      rl.end_drawing()
    assert panel._clock.digits == "1723"
    return dates.copy()

  with MonkeyPatch.context() as patch:
    patch.setattr(flip_clock, "time", SimpleNamespace(time=lambda: wall, localtime=time.localtime, strftime=time.strftime))
    patch.setattr(flip_clock, "gui_label", lambda _, label, *args, **kwargs: dates.append(label))
    enabled = draw()
    Params().put_bool(flip_clock.SHOW_DATE, False)
    disabled = draw()

  return {"enabled": enabled, "disabled": disabled}


def drive_mici_clock_date_settings(params):
  from openpilot.selfdrive.ui.mici.layouts.flip_clock import SHOW_DATE
  from openpilot.selfdrive.ui.mici.layouts.settings.toggles import TogglesLayoutMici
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.system.ui.widgets.label import UnifiedLabel

  params.put_bool(SHOW_DATE, True)
  gui_app.push_widget(UnifiedLabel(""))
  toggles = TogglesLayoutMici()
  gui_app.push_widget(toggles)

  date_toggle = next(item for item in toggles._scroller.items if getattr(item, "param", None) == SHOW_DATE)
  before = date_toggle._checked
  Params().put_bool(SHOW_DATE, False)
  gui_app.pop_widget()
  gui_app.push_widget(toggles)
  return {"before": before, "after": date_toggle._checked}


def drive_phone_setup(params, run, top) -> dict:
  from pathlib import Path
  from tempfile import TemporaryDirectory

  from pytest import MonkeyPatch

  from openpilot.selfdrive.hioniq_setup.intro import IntroRecord
  from openpilot.selfdrive.ui.ionpilot_firstrun import PhoneSetup
  from openpilot.selfdrive.ui.mici.layouts import ionpilot_firstrun as screen
  from openpilot.selfdrive.ui.mici.layouts import main as main_module
  from openpilot.selfdrive.ui.mici.layouts.settings.device import DeviceLayoutMici
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import MouseEvent, MousePos, gui_app

  def tap(widget):
    hit = widget._hit_rect
    assert hit.width > 0 and hit.height > 0
    pos = MousePos(hit.x + hit.width / 2, hit.y + hit.height / 2)
    now = time.monotonic()
    with gui_app._mouse._lock:
      gui_app._mouse._events.extend((
        MouseEvent(pos, 0, True, False, True, now),
        MouseEvent(pos, 0, False, True, False, now + 0.001),
      ))
    run(count=1)

  def shot(name):
    if folder := os.environ.get("IONPILOT_FIRSTRUN_SHOTS"):
      rl.rl_draw_render_batch_active()
      image = rl.load_image_from_screen()
      try:
        assert rl.export_image(image, str(Path(folder) / f"{name}.png"))
      finally:
        rl.unload_image(image)

  with TemporaryDirectory() as folder, MonkeyPatch.context() as patch:
    record = IntroRecord(str(Path(folder) / "intro.json"))
    params.put("CarSelected3", "MOCK")
    params.put("HioniqBridgeToken", TOKEN)  # synthetic pairing token, including in captures
    params.remove("HasAcceptedTerms")
    params.remove("CompletedTrainingVersion")
    ip = [None]
    setup = PhoneSetup(params, record.done, lookup=lambda _: ip[0])
    patch.setattr(screen, "phone_setup", lambda: setup)
    patch.setattr(main_module, "IntroRecord", lambda: record)

    home = main_module.MiciMainLayout()
    run(0.5)
    out = {"before_training": top(), "strip_setup_before": home._connect_layout._setup_done()}
    home._onboarding_window._on_terms_accepted()
    run(0.5)
    out["during_training"] = top()
    home._onboarding_window._on_completed_training()
    run(1.5)
    guide = gui_app.get_active_widget()
    assert isinstance(guide, screen.PhoneSetupGuide), f"first-run guide missing after onboarding: {top()}"
    out.update(offered=top(), before_tap=(setup.active(), params.get_bool("HioniqBridgeEnabled")),
               title=guide._title.text, action=guide._open_button._label._text)
    shot("phone-setup")
    tap(guide._close_button)
    run(1.0)
    out["not_now"] = (top(), params.get_bool("HioniqSetupOpen"), params.get_bool("HioniqBridgeEnabled"))

    settings = DeviceLayoutMici()
    gui_app.push_widget(settings)
    run(0.5)
    entry = next(item for item in settings._scroller.items if isinstance(item, screen.PhoneSetupButton))
    settings._scroller.scroll_to(entry.rect.x - 20)
    run(0.5)
    tap(entry)
    run(0.6)
    out["opened_from_settings"] = top()
    guide = gui_app.get_active_widget()
    tap(guide._open_button)
    run(0.5)
    window_path = Path(params.get_param_path("HioniqSetupOpen"))
    window = window_path.stat().st_ino
    out["waiting_for_wifi"] = not guide._qr.available and setup.active()
    ip[0] = "192.168.1.7"
    run(1.2)
    out["qr"] = (guide._qr.available, guide._qr._data, guide._title.text)
    out["qr_light_on_dark"] = guide._qr._light_on_dark
    out["window_unchanged_after_render"] = window_path.stat().st_ino == window
    qr_render = guide._qr.render

    def rect_values(rect):
      return (rect.x, rect.y, rect.width, rect.height)

    def capture_qr_rect(rect):
      out["qr_rect"] = rect_values(rect)
      return qr_render(rect)

    with MonkeyPatch.context() as capture:
      capture.setattr(guide._qr, "render", capture_qr_rect)
      run(count=1)
    out["qr_title_rect"] = rect_values(guide._title.rect)
    out["qr_close_rect"] = rect_values(guide._close_button.rect)
    out["qr_viewport"] = (gui_app.width, gui_app.height)
    out["qr_hint_lines"] = guide._copy.rendered_lines
    out["qr_hint"] = guide._copy.text
    shot("phone-setup-qr")

    record.mark()
    out["strip_setup_after"] = home._connect_layout._setup_done()
    params.put_bool("HioniqSetupOpen", False)
    run(1.5)
    out["closed"] = top()
    out["completed_hidden"] = not entry.is_visible
    Path(record.path).unlink()
    run(0.75)
    out["reset_visible"] = entry.is_visible
    out["language_still_available"] = any(type(item).__name__ == "IonpilotLanguageBigButton" and item.is_visible
                                           for item in settings._scroller.items)

    settings._scroller.scroll_to(entry.rect.x - 20)
    run(0.5)
    tap(entry)
    run(0.6)
    guide = gui_app.get_active_widget()
    tap(guide._open_button)
    run(0.5)
    assert guide._qr.available and setup.active()
    standstill_handoff = os.environ.get("IONPILOT_FIRSTRUN_ONROAD") == "standstill"
    clock_scrolls = []
    scroll_to = home._scroll_to

    def observe_scroll(layout):
      if layout is home._onroad_layout:
        clock_scrolls.append(top())
      scroll_to(layout)

    patch.setattr(home, "_scroll_to", observe_scroll)
    if standstill_handoff:
      ui_state.started = True
      home._prev_standstill = True
      assert not ui_state.sm["carState"].standstill
    else:
      assert not ui_state.started
    params.put_bool("IsOnroad", True)
    run(count=1)
    out["onroad_first_frame"] = (top(), guide._qr.available, gui_app.widget_in_stack(guide))
    out["clock_scrolls"] = clock_scrolls
    out["ui_started"] = ui_state.started
    return out


def drive_language(params, run, top) -> dict:
  """The device panel's 언어 entry: the picker, what a tap writes, and that onroad it does nothing."""
  from openpilot.selfdrive.ui.mici.layouts.settings import ionpilot_language as screen
  from openpilot.selfdrive.ui.mici.layouts.settings.device import DeviceLayoutMici
  from openpilot.system.ui.lib.application import gui_app
  out: dict = {}
  panel = DeviceLayoutMici()
  gui_app.push_widget(panel)
  run(0.3)
  items = panel._scroller.items
  entry = next(w for w in items if isinstance(w, screen.IonpilotLanguageBigButton))
  names = [type(w).__name__ for w in items]
  out["order"] = [n for n in names if n in ("IonpilotUpdateBigButton", "SoftwareInfoLayoutMici", "IonpilotLanguageBigButton")]
  out["entry"] = (entry.text, entry.value)
  entry._click_callback()
  run(0.5)
  out["opened"] = top()
  picker = gui_app._nav_stack[-1]
  out["choices"] = [(b.text, b.value) for b in picker._buttons.values()]

  real_offroad = screen.offroad
  screen.offroad = lambda: False  # driving
  picker._pick("main_en")
  out["onroad"] = (params.get("LanguageSetting"), gui_app._window_close_requested, top())
  screen.offroad = real_offroad

  picker._buttons["main_ko"]._click_callback()  # the language already shown: stored, no restart
  out["same"] = (params.get("LanguageSetting"), gui_app._window_close_requested, top())
  entry._click_callback()
  run(0.3)
  gui_app._nav_stack[-1]._buttons["main_en"]._click_callback()
  out["english"] = (params.get("LanguageSetting"), gui_app._window_close_requested, top())
  return out


def drive_update(scenario: str, params, run, top, tap) -> dict:
  """The 「이온파일럿 업데이트」 screen: card states, the buttons' requests, the three settings.

  The params and the staged record are written the way system/updated writes them: one pass record per finished pass
  (IonpilotUpdaterPass, done = the request it took), one release record (IonpilotNewRelease), the staged record after
  finalize. The manager's adoption (adopt_target) runs where the manager loop would.
  """
  import tempfile
  from pathlib import Path
  staging = Path(tempfile.mkdtemp())  # updated's staging root, read when updated is first imported
  os.environ["UPDATER_STAGING_ROOT"] = str(staging)
  finalized = staging / "finalized"
  finalized.mkdir()
  marker = finalized / ".overlay_consistent"
  os.sync = lambda: None  # set_consistent_flag syncs the whole disk, which can take minutes on a dev machine
  from openpilot.cereal import messaging
  from openpilot.selfdrive.hioniq import parked_update, release_info, staged_record
  from openpilot.selfdrive.hioniq.update_policy import adopt_target, resolve_pick
  from openpilot.selfdrive.ui import ionpilot_update as upd
  from openpilot.selfdrive.ui.mici.layouts.settings import ionpilot_update as screen
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import MouseEvent, MousePos, gui_app
  screen.local_release = lambda: release_info.Release("0.0.0-dev", "dev", "0.11.1", ())
  installed, remote_c, remote_d = "a" * 40, "c" * 40, "d" * 40
  staged = {"commit": remote_c}
  installed_tree = staging / "installed"
  (installed_tree / ".git").mkdir(parents=True)
  git_ref = installed_tree / ".git" / "HEAD"
  git_ref.touch()
  overlay_init = installed_tree / ".overlay_init"
  overlay_init.touch()
  screen.staged_check = upd.StagedCheck(str(finalized), head=lambda: staged["commit"], install_dir=str(installed_tree))
  signals: list[str] = []

  def wake():  # the real one runs pkill against system.updated.updated; record which request it woke updated for
    request = params.get("IonpilotUpdateRequest")
    signals.append(request["kind"] if request else "none")
  screen.signal_updater = wake
  out: dict = {}
  params.put("GitBranch", "release")
  params.put("GitCommit", installed)

  def publish(pick, ok=True, remote=remote_c):
    request = params.get("IonpilotUpdateRequest")
    params.put("IonpilotUpdaterPass", {"done": request["id"] if request else 0, "pick": pick, "ok": ok,
                                       "remote": remote if ok else None})

  def release(branch, version, notes, commit=remote_c):
    params.put("IonpilotNewRelease", {"branch": branch, "commit": commit, "version": version, "notes": notes})

  def stage(branch, commit, version="2026.12.1", notes=("준비된 빌드의 변경 사항",)):
    staged["commit"] = commit
    marker.touch()
    staged_record.write_record(str(finalized), branch, commit, version, notes)

  vehicle = {"gear": "park", "speed": 0.0, "age_ns": 1_000_000_000}

  def publish_car_state():
    sample = messaging.new_message("carState", valid=True)
    sample.logMonoTime -= vehicle["age_ns"]
    sample.carState.gearShifter = vehicle["gear"]
    sample.carState.vEgo = vehicle["speed"]
    device = messaging.new_message("deviceState", valid=True)
    device.deviceState.started = ui_state.started
    panda = messaging.new_message("pandaStates", 1, valid=True)
    panda.logMonoTime = time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
    panda.pandaStates[0].pandaType = "cuatro"
    panda.pandaStates[0].ignitionCan = vehicle.get("ignition_on", device.deviceState.started)
    ui_state.sm.update_msgs(time.monotonic(), [sample, device, panda])

  gui_app.add_nav_stack_tick(publish_car_state)
  publish_car_state()

  def set_vehicle(gear="park", speed=0.0, age_ns=0):
    vehicle.update(gear=gear, speed=speed, age_ns=age_ns)
    publish_car_state()

  def take_apply():
    return parked_update.accept_apply(params, screen.update_allowed, str(finalized),
                                      lambda: screen.staged_check.fresh(screen.pick_now()))

  def tap_update(button):
    button._handle_mouse_press(tap)
    button._handle_mouse_release(tap)
    take_apply()

  def scroll_to_update_button(layout, button):
    layout._scroller.scroll_to(button.rect.x)
    run(0.4)

  def queue_update_tap(button, *, repeat=False, scroll=False):
    from pytest import MonkeyPatch

    if scroll:
      scroll_to_update_button(layout, button)
    hit = button._hit_rect
    assert hit.width > 0 and hit.height > 0
    pos = MousePos(hit.x + hit.width / 2, hit.y + hit.height / 2)
    now = time.monotonic()
    events = (MouseEvent(pos, 0, True, False, True, now),
              MouseEvent(pos, 0, False, True, False, now + 0.001))
    releases = 0
    handle_release = button._handle_mouse_release

    def count_release(pos):
      nonlocal releases
      releases += 1
      handle_release(pos)

    with MonkeyPatch.context() as patch:
      patch.setattr(button, "_handle_mouse_release", count_release)
      with gui_app._mouse._lock:
        gui_app._mouse._events.extend(events * (2 if repeat else 1))
      run(count=1)
    assert releases == (2 if repeat else 1), f"unexpected touch count for {button.text}: {hit}"
    take_apply()

  if scenario == "update_unrecognized":
    from pytest import MonkeyPatch

    from openpilot.cereal import car
    from openpilot.system.ui.widgets import Widget

    ui_state.started = True
    params.put("CarParams", car.CarParams.new_message(brand="mock").to_bytes())
    set_vehicle("unknown", 0.5)
    stage("release", remote_c)
    publish("release", remote=remote_c)
    params.put("UpdaterState", "idle")
    class Parent(Widget):
      def _render(self, rect):
        pass

    gui_app.push_widget(Parent())
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    shown_labels = set()
    draw_label = screen.gui_label

    def record_label(*args, **kwargs):
      displayed = draw_label(*args, **kwargs)
      shown_labels.add(displayed)
      return displayed

    with MonkeyPatch.context() as patch:
      patch.setattr(screen, "gui_label", record_label)
      run(0.5)
    out["selection_hint"] = screen.tr("No vehicle selected. Select your vehicle in the Hioniq app.") in shown_labels
    buttons = (layout._primary_btn, layout._mode_toggle, layout._channel_btn)
    lease = parked_update.screen_params()

    def state():
      return [button.enabled for button in buttons], lease.get(parked_update.SCREEN_KEY) is not None

    out["stationary"] = state()
    if capture := os.getenv("UNRECOGNIZED_CAPTURE"):
      rl.rl_draw_render_batch_active()
      image = rl.load_image_from_screen()
      try:
        assert rl.export_image(image, f"{capture}/update-unrecognized.png")
      finally:
        rl.unload_image(image)

    assert screen.apply_controller.confirm(("release", remote_c))
    set_vehicle("unknown", 0.51)
    out["moving_apply"] = take_apply()
    run()
    out["moving"] = state()
    set_vehicle("unknown", 1., age_ns=300_000_000)
    run()
    out["no_current_speed"] = state()
    ui_state.started = False
    vehicle["ignition_on"] = True
    publish_car_state()
    run()
    out["thermal_stop"] = state()
    vehicle["ignition_on"] = False
    publish_car_state()
    run()
    out["ignition_off"] = state()
    out["no_current_speed_apply"] = screen.apply_controller.confirm(("release", remote_c)) and take_apply()
    return out

  if scenario == "update_parked":
    from pytest import MonkeyPatch
    from openpilot.system.ui.widgets import Widget

    branch = "release"
    ui_state.started = True
    set_vehicle()
    stage(branch, remote_c)
    publish(branch, remote=remote_c)
    params.put("UpdaterState", "idle")
    class Parent(Widget):
      def _render(self, rect):
        pass

    gui_app.push_widget(Parent())
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    buttons = (layout._primary_btn, layout._mode_toggle, layout._channel_btn)
    lease = parked_update.screen_params()

    def status():
      return [button.enabled for button in buttons], lease.get(parked_update.SCREEN_KEY) is not None

    run(0.5)
    out["parked"] = status()
    if capture := os.getenv("PARKED_UPDATE_CAPTURE"):
      for name, button in zip(("apply", "settings", "channel"), buttons, strict=True):
        scroll_to_update_button(layout, button)
        rl.rl_draw_render_batch_active()
        img = rl.load_image_from_screen()
        try:
          assert rl.export_image(img, f"{capture}/parked-{name}.png")
        finally:
          rl.unload_image(img)

    layout._request("check")
    out["check"] = params.get("IonpilotUpdateRequest")
    layout._open_channels()
    picker = gui_app.get_active_widget()
    set_vehicle("drive")
    # Check settings callbacks immediately after shifting out of Park.
    picker._pick("release")
    adopt_target(params)
    publish(branch, remote=remote_c)
    layout._follow_pending()
    layout._show(screen.current_view(layout._pending))
    layout._request("fetch")
    publish(branch, remote=remote_c)
    layout._follow_pending()
    layout._show(screen.current_view(layout._pending))
    tap_update(layout._mode_toggle)
    out["driving_inputs"] = params.get("UpdaterTargetBranch"), params.get("IonpilotUpdateMode"), signals.copy()
    if gui_app.get_active_widget() is picker:
      gui_app.pop_widget()
    run()
    out["drive"] = status()

    set_vehicle(speed=0.2)
    run()
    out["moving"] = status()
    set_vehicle(age_ns=1_000_000_000)
    run()
    out["stale"] = status()
    set_vehicle()
    run()
    out["back_in_park"] = status()

    # Losing Park between confirmation and the manager decision must not leave approval.
    out["apply_queued"] = screen.apply_controller.confirm((branch, remote_c))
    set_vehicle("drive", 0.2)
    out["reboot_after_shift"] = take_apply(), params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists()
    set_vehicle()
    run()
    real_fresh = screen.staged_check.fresh

    def check_with_queued_sample(gear):
      def slow_check(pick):
        time.sleep(0.30)
        assert not screen.update_allowed(), "the cached sample expired while the UI was blocked"
        vehicle.update(gear=gear)
        return real_fresh(pick)
      return slow_check

    for result, gear in (("apply_after_slow_check_in_drive", "drive"), ("apply_after_slow_check_in_park", "park")):
      set_vehicle()
      with MonkeyPatch.context() as patch:
        patch.setattr(screen.staged_check, "fresh", check_with_queued_sample(gear))
        patch.setattr(ui_state.sm, "update", lambda _: publish_car_state())
        out[result] = screen.apply_controller.confirm((branch, remote_c))
    out["apply_in_park"] = take_apply()

    ui_state.started = False
    set_vehicle("drive", age_ns=1_000_000_000)
    params.remove("DoReboot")
    screen.apply_controller = screen.ApplyController()
    run()
    out["offroad"] = status()
    with MonkeyPatch.context() as patch:
      def publish_started_only(_timeout):
        # Keep the stale carState and ignition-off Panda message from the last offroad frame.
        device = messaging.new_message("deviceState", valid=True)
        device.deviceState.started = True
        ui_state.sm.update_msgs(time.monotonic(), [device])

      patch.setattr(ui_state.sm, "update", publish_started_only)
      out["apply_during_start_transition"] = screen.apply_controller.confirm((branch, remote_c))
    assert ui_state.is_offroad(), "the UI's derived state has not caught up to deviceState"

    layout.dismiss()
    run(0.6)
    out["closed"] = lease.get(parked_update.SCREEN_KEY) is None
    return out

  if scenario in ("update_settings_elided", "update_settings_note_displacement", "update_settings_changed_commit"):
    from pytest import MonkeyPatch

    branch = "release"
    prefix = "W" * 39
    params.put("UpdaterState", "idle")
    displace_note = scenario == "update_settings_note_displacement"
    changed_commit = scenario == "update_settings_changed_commit"
    if not changed_commit:
      # The full commit changes, but the exported seven-character identity stays the same.
      remote_d = remote_c[:7] + remote_d[7:]
    notes = ("첫 번째 변경 사항", "두 번째 변경 사항", "세 번째 변경 사항") if displace_note else ("준비된 빌드의 변경 사항",)
    stage(branch, remote_c, prefix + "A", notes=notes)
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    card, button = layout._card, layout._primary_btn
    original_draw = rl.draw_text_ex

    def draw_card_version():
      visible_versions, commits = [], []

      def capture(font, text, pos, size, spacing, color):
        if text.startswith("0.0.0-dev") and "WWW" in text:
          visible_versions.append(text)
        if text.startswith("커밋 "):
          commits.append(text)
        original_draw(font, text, pos, size, spacing, color)

      with MonkeyPatch.context() as patch:
        patch.setattr(rl, "draw_text_ex", capture)
        run(0.5)
      assert visible_versions
      return visible_versions[-1], commits[-1] if commits else ""

    out["card_text_a"], out["card_commit_a"] = draw_card_version()
    if displace_note:
      out["initial_rendered_notes"] = card._rendered_notes
      out["all_initial_notes_visible"] = card._rendered_notes_complete
    scroll_to_update_button(layout, button)
    out["button_text_a"] = button._sub_label.rendered_lines

    stage(branch, remote_d, prefix + ("A" if changed_commit else "B"), notes=notes)
    if displace_note:
      params.put("UpdateFailedCount", 1)
    layout._scroller.scroll_panel.set_offset(0)
    layout._poll._next = 0
    out["card_text_b"], out["card_commit_b"] = draw_card_version()
    out["card_after_replacement"] = card.rendered_build
    if displace_note:
      out["replacement_card_notes"] = card._view.notes
    scroll_to_update_button(layout, button)
    out["button_text_b"] = button._sub_label.rendered_lines
    queue_update_tap(button)
    if changed_commit:
      out["visible_commit_approved"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, remote_d))
      return out
    out["indistinguishable_rejected"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists())
    if displace_note:
      return out

    params.put("UpdateFailedCount", 1)
    layout._scroller.scroll_panel.set_offset(0)
    layout._poll._next = 0
    run(0.5)
    out["warning_notes"] = layout._card._view.notes
    out["card_after_warning"] = card.rendered_build
    scroll_to_update_button(layout, button)
    queue_update_tap(button)
    out["indistinguishable_with_warning_rejected"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists())

    stage(branch, remote_d, prefix + "B", notes=("이제 화면에 보이는 다른 변경 사항",))
    layout._scroller.scroll_panel.set_offset(0)
    layout._poll._next = 0
    run(0.5)
    out["card_after_note_change"] = card.rendered_build
    scroll_to_update_button(layout, button)
    queue_update_tap(button)
    out["visible_note_approved"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, remote_d))
    return out

  if scenario == "update_settings_long_version":
    from openpilot.system.ui.lib.application import FontWeight
    from openpilot.system.ui.lib.text_measure import measure_text_cached

    branch = "release"
    version = "2026.12.4-rc.1234"
    params.put("UpdaterState", "idle")
    stage(branch, remote_d, version)
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    run(0.5)
    card = layout._card
    card_width = card.rect.width - 16
    text_width = measure_text_cached(gui_app.font(FontWeight.SEMI_BOLD), card._view.versions, card._version_font_size(card_width)).x
    out["card_widths"] = (text_width, card_width)
    out["rendered_card"] = card.rendered_build

    button = layout._primary_btn
    scroll_to_update_button(layout, button)
    label = button._sub_label
    out["button_widths"] = (measure_text_cached(label._font, button.value, label.font_size, label._spacing_pixels).x, label.rect.width)
    out["card_offscreen"] = not rl.check_collision_recs(card.rect, layout._scroller.rect)
    queue_update_tap(button)
    out["approved"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, remote_d))
    return out

  if scenario == "update_settings_visibility":
    branch = "release"
    params.put("UpdaterState", "idle")
    stage(branch, remote_c)
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    run(0.5)
    button = layout._primary_btn

    def show_clipped_button():
      layout._scroller.scroll_to(button.rect.x - (gui_app.width - 245))
      run(0.5)

    show_clipped_button()
    label = button._sub_label.rect
    visible = rl.get_collision_rec(label, button._hit_rect)
    out["trailing_space_clipped"] = 0 < visible.width < label.width and visible.x == label.x
    out["card_clipped"] = rl.get_collision_rec(layout._card.rect, layout._scroller.rect).width < layout._card.rect.width
    queue_update_tap(button)
    out["clipped_label_approved"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, remote_c))

    params.put_bool("DoReboot", False)
    screen.apply_controller = screen.ApplyController()
    replacement = "f" * 40
    layout._scroller.scroll_to(button.rect.x - (gui_app.width - button.LABEL_HORIZONTAL_PADDING - 4))
    stage(branch, replacement, "2026.12.2")
    layout._poll._next = 0
    run(0.5)
    label = button._sub_label.rect
    out["version_sliver_width"] = rl.get_collision_rec(label, button._hit_rect).width
    queue_update_tap(button)
    out["version_sliver_rejected"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(), button._rendered_key)
    show_clipped_button()
    queue_update_tap(button)
    out["full_version_approved"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, replacement))
    params.put_bool("DoReboot", False)
    screen.apply_controller = screen.ApplyController()

    stage(branch, remote_c)
    layout._poll._next = 0
    run()
    stage(branch, remote_d, notes=("같은 버전의 다른 빌드",))
    layout._poll._next = 0
    run()
    queue_update_tap(button)
    out["same_version_rejected"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(),
                                     button._rendered_key, button.value)

    release(branch, "2026.12.3", ["받는 중인 빌드의 변경 사항"], commit="e" * 40)
    params.put("UpdaterState", "downloading...")
    layout._scroller.scroll_panel.set_offset(0)
    layout._poll._next = 0
    run(0.5)
    out["downloading_card"] = (layout._card._view.versions, list(layout._card._view.notes), layout._card.rendered_build)
    params.put("UpdaterState", "idle")
    layout._poll._next = 0
    layout._scroller.scroll_panel.set_offset(0)
    run(0.5)
    out["card_after_return"] = layout._card.rendered_build
    show_clipped_button()
    queue_update_tap(button)
    out["after_card_approved"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, remote_d))
    return out

  if scenario == "update_entry":
    from pytest import MonkeyPatch
    from openpilot.selfdrive.ui.mici.layouts.settings.device import DeviceLayoutMici

    screen.local_release = lambda: None
    params.put("Version", "2026.12.1")
    device_panel = DeviceLayoutMici()
    gui_app.push_widget(device_panel)
    run(0.3)
    items = device_panel._scroller.items
    out["items"] = [type(w).__name__ for w in items]
    entry = next(w for w in items if isinstance(w, screen.IonpilotUpdateBigButton))
    device_panel._scroller.scroll_to(entry.rect.x - 20)
    run(0.4)
    circles = []
    original_circle, original_text = rl.draw_circle, rl.draw_text_ex
    details = []

    def capture_circle(x, y, radius, color):
      if radius == 5 and (color.r, color.g, color.b) == (83, 190, 255):
        circles.append(rl.check_collision_point_rec(rl.Vector2(x, y), entry.rect))
      original_circle(x, y, radius, color)

    def capture_detail(font, text, pos, size, spacing, color):
      if text == "2026.12.1":
        details.append(text)
      original_text(font, text, pos, size, spacing, color)

    with MonkeyPatch.context() as patch:
      patch.setattr(rl, "draw_circle", capture_circle)
      run()
      out["unchecked_entry"] = (entry.text, entry._sub_label.rendered_lines, any(circles))
      circles.clear()
      publish("release")
      entry._refresh()
      run()
      out["entry"] = (entry.text, entry._sub_label.rendered_lines, any(circles))
      patch.setattr(rl, "draw_text_ex", capture_detail)
      entry._click_callback()
      run(0.5)
    out["opened"] = top()
    out["installed_detail_drawn"] = bool(details)
    return out

  if scenario == "update_offer":
    # gate r4 item 4: 받기 asks for the branch of the offer on screen, even if another pick was adopted since
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    params.put("UpdaterTargetBranch", "release")
    params.put("IonpilotTargetBranch", "release")
    publish("release")
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    run(1.0)
    out["offer"] = (layout._card._view.status.split(" · ")[0], layout._card._view.can_fetch)
    scroll_to_update_button(layout, layout._primary_btn)
    layout._poll._next = float("inf")
    params.put("UpdaterTargetBranch", "agnos-stock-test")  # the stock selector or carrot web
    adopt_target(params)  # the manager loop, before the screen's next refresh
    queue_update_tap(layout._primary_btn)
    out["request"] = params.get("IonpilotUpdateRequest")
    out["signals"] = list(signals)
    return out

  if scenario == "update_newer_offer":
    branch = "release"
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    ui_state.started = True
    set_vehicle()
    stage(branch, remote_c)
    publish(branch)
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    run(0.5)
    button = layout._primary_btn
    scroll_to_update_button(layout, button)
    out["initial"] = (button.text, button.enabled)
    button._handle_mouse_press(tap)

    publish(branch, remote=remote_d)
    release(branch, "2026.12.2", [], commit=remote_d)
    layout._poll._next = 0
    run()
    out["changed_during_press"] = (button.text, button.value, button._input_action)
    button._handle_mouse_release(tap)
    out["released"] = (params.get("IonpilotUpdateRequest"), signals.copy())

    set_vehicle("drive", speed=1)
    run()
    out["driving"] = (button.text, button.enabled)
    queue_update_tap(button)
    out["downloaded_request"] = (params.get("IonpilotUpdateRequest"), signals.copy())
    stage(branch, remote_d, "2026.12.2")
    publish(branch, remote=remote_d)
    layout._poll._next = 0
    run()
    out["staged_in_drive"] = (button.text, button.value, button.enabled)
    set_vehicle()
    run()
    out["staged_in_park"] = (button.text, button.enabled)
    return out

  if scenario == "update_install_when_blocked":
    branch = "release"
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    ui_state.started = True
    set_vehicle()
    stage(branch, remote_c)
    publish(branch, remote=remote_d)
    release(branch, "2026.12.2", [], commit=remote_d)
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    button = layout._primary_btn
    run(0.5)
    scroll_to_update_button(layout, button)
    out["before"] = (button.text, button.value)

    if os.environ["DOWNLOAD_BLOCKER"] == "disabled":
      params.put_bool("DisableUpdates", True)
    else:
      screen.system_time_valid = lambda: False
    layout._poll._next = 0
    run()
    out["blocked"] = (button.text, button.value, button.enabled)
    queue_update_tap(button)
    out["applied"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), branch, remote_c), signals.copy())
    return out

  if scenario in ("update_picker_after_fetch", "update_picker_during_late_fetch"):
    branch = "feature/staging"
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    params.put("UpdaterTargetBranch", branch)
    adopt_target(params)
    publish(branch)
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    run(0.5)
    queue_update_tap(layout._primary_btn, scroll=True)
    late_fetch = scenario == "update_picker_during_late_fetch"
    if late_fetch:
      upd.UPDATER_TIMEOUT = 0.0
      layout._poll._next = 0
      run()
    else:
      params.put("UpdaterState", "downloading...")
      params.put("IonpilotUpdateTaken", 1)
    layout._open_channels()
    run(0.5)
    picker = gui_app.get_active_widget()
    layout._poll._next = float("inf")
    out["before"] = (layout._card._view.status, params.get("UpdaterTargetBranch"))
    if late_fetch:
      params.put("UpdaterState", "downloading...")
      params.put("IonpilotUpdateTaken", 1)
    else:
      stage(branch, remote_c)
      publish(branch)
      params.put("UpdaterState", "idle")

    picker._buttons["release"]._click_callback()
    run(0.8)
    out["after"] = (top(), params.get("UpdaterTargetBranch"), params.get("IonpilotUpdateRequest"), signals.copy())
    if top() == "BigDialog":
      out["message"] = gui_app.get_active_widget()._card.value
    return out

  if scenario == "update_reopen":
    # gate r6/r7: 받기 (request 2) is taken, updated is killed mid-download and restarted while the screen is closed;
    # only request 1 was ever published. The screen really leaves and re-enters the stack (show_event), and the card is
    # read right after the reopen, before any frame.
    from openpilot.system.ui.widgets import Widget

    class Parent(Widget):  # the device panel the update screen opens from
      def _render(self, rect):
        pass
    upd.UPDATER_TIMEOUT = 1.0
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    params.put("IonpilotUpdateRequest", {"id": 1, "kind": "check", "pick": "release"})
    publish("release")  # done 1
    gui_app.push_widget(Parent())
    layout = screen.IonpilotUpdateLayout()
    shows = []
    real_show = layout.show_event

    def counted_show():
      shows.append(1)
      real_show()
    layout.show_event = counted_show
    gui_app.push_widget(layout)
    run(0.3)
    queue_update_tap(layout._primary_btn, scroll=True)  # request 2
    out["tapped"] = (params.get("IonpilotUpdateRequest")["id"], layout._card._view.status, len(shows))
    gui_app.pop_widget()  # away while updated takes it, downloads, is killed and restarts
    out["closed"] = [type(w).__name__ for w in gui_app._nav_stack]
    params.put("IonpilotUpdateTaken", 2)
    params.put("UpdaterState", "idle")
    gui_app.push_widget(layout)
    v = layout._card._view  # no frame yet: only the reopen ran
    out["reopened"] = (top(), len(shows), v.status.split(" · ")[0], v.can_fetch, layout._pending is None)
    return out

  if scenario == "update_stays_open":
    # gate r8: the same interrupted download, but the screen stays open the whole time: only its periodic poll can
    # end the tap (no show_event runs)
    from openpilot.system.ui.widgets import Widget

    class Parent(Widget):  # the device panel the update screen opens from
      def _render(self, rect):
        pass
    upd.UPDATER_TIMEOUT = 1.0
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    params.put("IonpilotUpdateRequest", {"id": 1, "kind": "check", "pick": "release"})
    publish("release")  # done 1
    gui_app.push_widget(Parent())
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    shows = []
    real_show = layout.show_event
    layout.show_event = lambda: (shows.append(1), real_show())
    run(0.3)
    queue_update_tap(layout._primary_btn, scroll=True)  # request 2
    out["tapped"] = (params.get("IonpilotUpdateRequest")["id"], layout._card._view.status)
    params.put("IonpilotUpdateTaken", 2)  # taken, killed, restarted: idle, only request 1 published
    params.put("UpdaterState", "idle")
    run(1.5)  # past the timeout, on screen all along
    v = layout._card._view
    out["polled"] = (top(), len(shows), v.status.split(" · ")[0], layout._card._view.can_fetch, layout._pending is None)
    return out

  if scenario == "update_prompt":
    # Item 7: the main layout (home and alerts pages) is on top, offroad; updated stages builds as it does
    from openpilot.system.ui.widgets import Widget
    from openpilot.selfdrive.ui.mici.layouts import offroad_alerts, update_prompt
    offroad_alerts.local_release = screen.local_release
    from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import MiciOffroadAlerts

    class Main(Widget):  # MiciMainLayout: the prompt waits until nothing else is open on top of it
      def _render(self, rect):
        pass

    class Settings(Widget):
      def _render(self, rect):
        pass
    main = Main()
    gui_app.push_widget(main)
    gui_app.add_nav_stack_tick(update_prompt.PromptTick(main))
    alerts = MiciOffroadAlerts()
    params.put("UpdaterState", "idle")
    params.put_bool("UpdateAvailable", False)  # stock's flag is not what the notice follows

    def notice() -> tuple:
      alerts.refresh()
      item = alerts.alert_items[0]  # the top slot, stock's UpdateAvailable alert
      return (item.alert_data.key, item.alert_data.visible, item._title_text, item._body_text)

    def prompt():
      widget = gui_app._nav_stack[-1]
      return widget if isinstance(widget, update_prompt.UpdatePrompt) else None

    def tap_prompt(button: str) -> None:  # a missing prompt shows up in the asserted screens, not as a crash here
      if prompt() is not None:
        tap_update(getattr(prompt(), button))

    run(1.5)
    out["before"] = (top(), notice())
    stage("release", remote_c)
    run(1.5)
    out["notice"] = notice()
    out["prompted"] = top()
    out["question"] = prompt().question if prompt() else None
    out["buttons"] = (prompt()._now_btn.text, prompt()._later_btn.text) if prompt() else None

    ui_state.started = True  # driving off with the question open: it closes, and that is not 「나중에」
    set_vehicle("drive", 1.0)
    run(1.5)
    out["onroad"] = top()
    set_vehicle()
    run(1.5)
    out["powered_park_prompt"] = top()
    ui_state.started = False
    set_vehicle("drive", age_ns=1_000_000_000)
    run(1.5)
    out["parked_again"] = top()

    tap_prompt("_later_btn")
    run(1.5)
    out["after_later"] = (top(), notice(), screen.current_view().can_reboot)
    out["later_approved"] = (finalized / staged_record.APPROVAL).exists()
    run(2.5)
    out["later_stays"] = top()

    alerts.alert_items[0]._click_callback()  # the notice opens the question again, on request
    run(1.0)
    out["notice_tap"] = top()
    tap_prompt("_later_btn")
    run(1.5)

    staged_record.clear_record(str(finalized))  # updated restarts at the next park and stages the same build again
    run(1.5)
    out["build_gone"] = (top(), notice()[1])
    stage("release", remote_c)
    run(1.5)
    out["same_build_again"] = top()

    gui_app.push_widget(Settings())  # the user is in settings when a newer build is staged
    stage("release", remote_d)
    run(1.5)
    out["in_settings"] = top()
    gui_app.pop_widget()
    run(1.5)
    out["new_build"] = top()

    staged_record.clear_record(str(finalized))  # gone between the last poll and the tap
    tap_prompt("_now_btn")
    out["stale_tap"] = params.get_bool("DoReboot")
    run(1.5)
    out["stale_closed"] = top()

    # Replace the staged build immediately before each tap, without rendering.
    stage("release", remote_d)
    run(1.5)
    stage("release", remote_c)
    tap_prompt("_now_btn")
    out["replaced_now"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists())
    stage("release", remote_d)
    tap_prompt("_later_btn")
    out["replaced_later"] = (top(), screen.apply_controller.state.later)

    now_btn = prompt()._now_btn
    now_btn._handle_mouse_press(tap)
    stage("release", remote_c)
    run(1.5)
    refreshed_now = prompt()._rendered_key
    now_btn._handle_mouse_release(tap)
    out["replaced_during_now_press"] = (refreshed_now, params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists())

    later_btn = prompt()._later_btn
    later_btn._handle_mouse_press(tap)
    stage("release", remote_d)
    run(1.5)
    refreshed_later = prompt()._rendered_key
    later_btn._handle_mouse_release(tap)
    out["replaced_during_later_press"] = (refreshed_later, top(), screen.apply_controller.state.later)

    # Queue both events for the same frame that polls the replacement.
    stage("release", remote_c)
    prompt()._next_poll = 0
    queue_update_tap(prompt()._now_btn)
    out["now_before_draw"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(),
                              prompt()._rendered_key)

    scroll_to_update_button(prompt(), prompt()._later_btn)
    stage("release", remote_d)
    prompt()._next_poll = 0
    queue_update_tap(prompt()._later_btn)
    out["later_before_draw"] = (top(), screen.apply_controller.state.later, prompt()._card.polled_key)
    prompt()._scroller.scroll_panel.set_offset(0)
    run(0.4)

    # Change the installed repository after the UI offered the staged build.
    newer = overlay_init.stat().st_mtime_ns + 1_000_000_000
    os.utime(git_ref, ns=(newer, newer))
    tap_prompt("_now_btn")
    out["dirty_installed_git"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(), notice()[1],
                                  screen.current_view().can_reboot)
    os.utime(overlay_init, ns=(newer, newer))
    run(1.5)
    ui_state.started = True
    set_vehicle("drive", 1.0)
    tap_prompt("_now_btn")
    out["onroad_tap"] = params.get_bool("DoReboot")
    ui_state.started = False
    set_vehicle("drive", age_ns=1_000_000_000)
    run(1.5)
    tap_prompt("_now_btn")
    out["confirmed"] = params.get_bool("DoReboot")
    out["approval_for_confirmed_build"] = staged_record.consume_approval(str(finalized), "release", remote_d)
    run(1.5)
    out["applying"] = (top(), notice()[1])
    return out

  if scenario == "update_one_sample":
    # the manager adopts beta right after the screen sampled the pick for a render: the card and 받기 stay on that sample
    params.put("IonpilotUpdateMode", 1)
    params.put("UpdaterState", "idle")
    params.put("IonpilotTargetBranch", "release")
    publish("release")
    real_pick = upd.effective_pick
    sampled: list[str] = []

    def adopt_after_the_sample(*args, **kwargs):
      pick = real_pick(*args, **kwargs)
      sampled.append(pick)
      if len(sampled) == 1:
        params.put("UpdaterTargetBranch", "agnos-stock-test")
        adopt_target(params)
      return pick
    upd.effective_pick = adopt_after_the_sample
    screen.effective_pick = adopt_after_the_sample
    view = screen.current_view()
    upd.effective_pick = screen.effective_pick = real_pick
    out["view"] = (view.status.split(" · ")[0], view.can_fetch, view.pick)
    return out

  if scenario == "update_feedback":
    upd.UPDATER_TIMEOUT = 1.0  # 10 s on the device
    params.put("UpdaterState", "idle")
    layout = screen.IonpilotUpdateLayout()
    gui_app.push_widget(layout)
    run(0.3)
    out["before_check"] = (layout._card._view.status, layout._card._view.summary)

    def dialog() -> str | None:
      if top() != "BigDialog":
        return None
      text = gui_app._nav_stack[-1]._card.value
      gui_app.pop_widget()
      return text

    def tap_check() -> tuple:
      queue_update_tap(layout._primary_btn, scroll=True)
      run(0.3)
      shown = top()
      return shown, dialog(), list(signals)

    params.put_bool("DisableUpdates", True)
    out["disabled"] = tap_check()
    params.put_bool("DisableUpdates", False)
    real_time_valid = screen.system_time_valid
    screen.system_time_valid = lambda: False
    out["no_clock"] = tap_check()
    screen.system_time_valid = real_time_valid

    out["tapped"] = tap_check()
    out["request"] = params.get("IonpilotUpdateRequest")
    out["waiting"] = (layout._card._view.status, layout._card._view.can_check)
    run(1.5)  # updated never leaves idle: invalid clock loop, crashed, not running
    out["no_answer"] = (layout._card._view.status, layout._card._view.can_check)

    signals.clear()
    queue_update_tap(layout._primary_btn, scroll=True)
    params.put("UpdaterState", "checking...")
    run(0.6)
    out["answered"] = layout._card._view.status
    params.put("UpdaterState", "idle")
    publish("release", remote=installed)
    run(0.6)
    out["checked"] = (layout._card._view.status, layout._primary_btn.text, layout._primary_btn.enabled)

    # updated takes the request and finishes the whole pass while the wake signal is still being dispatched
    def wake_and_finish_at_once():
      wake()
      publish("release", remote=installed)
    screen.signal_updater = wake_and_finish_at_once
    queue_update_tap(layout._primary_btn, scroll=True)
    run(1.5)
    out["acknowledged"] = layout._card._view.status
    screen.signal_updater = wake

    params.put("UpdateFailedCount", 1)
    params.put("LastUpdateException", "command failed: ['git', 'ls-remote', '--heads']\nfatal: unable to access")
    publish("release", ok=False)
    run(0.6)
    out["failed"] = (layout._card._view.status, list(layout._card._view.notes))
    release("release", "2026.12.2", [])  # a version found earlier; the latest check, offline, knows no remote
    run(0.6)
    out["failed_with_new"] = (layout._card._view.status, layout._card._view.can_fetch)
    params.put("UpdateFailedCount", 0)

    # a pick: the same blocker text, and the same timeout when updated never answers
    def pick(branch) -> tuple:
      signals.clear()
      layout._channel_btn._click_callback()
      run(0.5)
      gui_app._nav_stack[-1]._buttons[branch]._click_callback()
      run(0.8)  # the picker's dismiss animation, then the dialog
      return params.get("UpdaterTargetBranch"), dialog(), list(signals)
    params.put_bool("DisableUpdates", True)
    rid = params.get("IonpilotUpdateRequest")["id"]
    out["pick_blocked"] = (*pick("release"), params.get("IonpilotUpdateRequest")["id"] == rid)
    params.put_bool("DisableUpdates", False)
    params.put("IonpilotTargetBranch", "feature/staging")
    out["pick_sent"] = pick("release")
    out["pick_pending"] = (layout._card._view.status, layout._card._view.can_check)
    run(1.5)  # the manager never adopts and updated never answers
    out["pick_no_answer"] = (layout._card._view.status, layout._card._view.can_fetch, layout._card._view.can_reboot)
    return out

  params.put("UpdaterState", "idle")
  params.put("UpdaterTargetBranch", "feature/staging")  # picked in the stock selector, and adopted
  params.put("IonpilotTargetBranch", "feature/staging")
  release("feature/staging", "2026.12.1", ["후방 차량을 더 빨리 보여줘요", "핫스팟에서는 자동으로 받지 않아요"])
  layout = screen.IonpilotUpdateLayout()
  gui_app.push_widget(layout)
  run(0.3)

  def shown() -> dict:
    return {"status": layout._card._view.status, "check": layout._card._view.can_check, "fetch": layout._card._view.can_fetch,
            "reboot": layout._card._view.can_reboot}

  button = layout._primary_btn

  def primary():
    return button.text, button.enabled, button.is_visible, button._label.rendered_lines

  scroll_to_update_button(layout, button)
  out["check_button"] = primary()
  queue_update_tap(button, repeat=True)
  run()
  out["checking_button"] = primary()
  publish("feature/staging")
  run(0.6)
  out["new"] = shown()
  out["versions"] = layout._card._view.versions
  out["download_button"] = primary()
  queue_update_tap(button, repeat=True)
  run()
  out["waiting_download_button"] = primary()
  out["signals"] = list(signals)
  out["fetch_request"] = params.get("IonpilotUpdateRequest")

  params.put("UpdaterState", "downloading...")
  run(1.5)
  out["downloading"] = shown()
  out["downloading_button"] = primary()

  params.put("UpdaterState", "finalizing update...")
  run(0.6)
  out["finalizing_button"] = primary()
  stage("feature/staging", remote_c)
  publish("feature/staging")
  params.put("UpdaterState", "idle")
  run(1.5)
  out["ready"] = shown()
  out["install_button"] = primary()
  out["ready_card"] = (layout._card._view.versions, list(layout._card._view.notes), layout._primary_btn.value)

  publish("feature/staging", remote=remote_d)  # the remote moved on to D while C is staged
  release("feature/staging", "2026.12.1", ["D 의 변경 사항"], commit=remote_d)
  run(1.5)
  out["ready_and_newer"] = shown()
  out["ready_and_newer_card"] = (layout._card._view.versions, list(layout._card._view.notes), layout._primary_btn.value,
                                 layout._card._view.fetch_version)
  from pytest import MonkeyPatch
  original_draw = rl.draw_text_ex

  def capture_commit_row(font, text, pos, size, spacing, color):
    if text.startswith("커밋 "):
      out["staged_and_newer_commits"] = text
    original_draw(font, text, pos, size, spacing, color)

  layout._scroller.scroll_panel.set_offset(0)
  run(0.4)
  with MonkeyPatch.context() as patch:
    patch.setattr(rl, "draw_text_ex", capture_commit_row)
    run()
  # The staged-build tests exercise Install across replacements without a separate remote offer.
  publish("feature/staging", ok=False)
  run(1.0)
  scroll_to_update_button(layout, layout._primary_btn)
  out["settings_card_offscreen"] = not rl.check_collision_recs(layout._card.rect, layout._scroller.rect)
  stage("feature/staging", remote_d, "2026.12.2")
  tap_update(layout._primary_btn)
  out["reboot_replaced"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(),
                            layout._card._view.staged_key)

  stage("feature/staging", remote_c)
  run(1.0)
  stage("feature/staging", remote_d, "2026.12.2")
  layout._poll._next = 0
  queue_update_tap(layout._primary_btn)
  out["reboot_before_draw"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(),
                               layout._primary_btn._rendered_key, layout._primary_btn.value)
  button._handle_mouse_press(tap)
  button._handle_mouse_release(tap)
  out["installing_button"] = (button.text, button.enabled, button.is_visible)
  take_apply()
  run(0.6)
  out["restarting_button"] = primary()
  out["reboot_after_draw"] = (params.get_bool("DoReboot"), staged_record.consume_approval(str(finalized), "feature/staging", remote_d))
  params.put_bool("DoReboot", False)
  screen.apply_controller = screen.ApplyController()
  run()

  layout._primary_btn._handle_mouse_press(tap)
  stage("feature/staging", remote_c)
  run(1.5)
  refreshed = layout._card._view.staged_key
  layout._primary_btn._handle_mouse_release(tap)
  out["reboot_replaced_during_press"] = (params.get_bool("DoReboot"), (finalized / staged_record.APPROVAL).exists(), refreshed)

  tap_update(layout._primary_btn)
  out["reboot_param"] = params.get_bool("DoReboot")

  # the staged build goes (updated restarted) between the last refresh and the tap: no reboot, the card refreshes
  params.put_bool("DoReboot", False)
  screen.apply_controller = screen.ApplyController()  # as after a boot: the confirmed reboot above never happened
  run()
  staged_record.clear_record(str(finalized))
  publish("feature/staging")
  tap_update(layout._primary_btn)
  out["reboot_stale_tap"] = (params.get_bool("DoReboot"), layout._card._view.can_reboot, layout._card._view.can_fetch)

  # update method: the tap writes 1, carrot web writes 0 back while the screen is open
  out["mode_start"] = (layout._mode_toggle.value, params.get("IonpilotUpdateMode", return_default=True))
  layout._mode_toggle._handle_mouse_release(tap)
  out["mode_tapped"] = (layout._mode_toggle.value, params.get("IonpilotUpdateMode"))
  params.put("IonpilotUpdateMode", 0)
  run(1.5)
  out["mode_web"] = layout._mode_toggle.value
  params.put("IonpilotUpdateMode", 7)  # nothing the catalogue allows, but nothing crashes either
  run(1.5)
  out["mode_odd"] = layout._mode_toggle.value

  layout._metered_toggle._handle_mouse_release(tap)
  out["metered_tapped"] = params.get_bool("IonpilotNoAutoOnMetered")

  # channel: a branch outside the list is shown as is and kept until the user picks
  out["channel_start"] = layout._channel_btn.value
  stage("release", "b" * 40)  # an LTS build is staged from here on

  def launcher_installs() -> bool:
    pick = resolve_pick(params.get("IonpilotTargetBranch"), "release")
    return staged_record.installable(str(finalized), pick, head=lambda: staged["commit"])
  layout._channel_btn._click_callback()
  run(0.5)
  out["picker"] = top()
  out["picker_kept"] = (params.get("UpdaterTargetBranch"), params.get("IonpilotTargetBranch"))
  picker = gui_app._nav_stack[-1]
  signals.clear()
  out["picker_branches"] = list(picker._buttons)
  picker._buttons["release"]._click_callback()
  run(0.3)
  out["picked"] = (params.get("UpdaterTargetBranch"), list(signals), top(), layout._channel_btn.value,
                   params.get("IonpilotUpdateRequest"))
  out["picked_pending"] = (layout._card._view.status, layout._card._view.can_reboot)
  adopt_target(params)  # the manager loop
  publish("release")
  run(1.5)
  out["staged_after_pick"] = (marker.exists(), layout._card._view.can_reboot, launcher_installs())
  params.put("UpdaterTargetBranch", "feature/staging")  # the stock selector can still pick another branch
  adopt_target(params)
  run(1.5)
  out["staged_after_pick_back"] = (marker.exists(), params.get("IonpilotTargetBranch"), launcher_installs())

  ui_state.started = True  # in Drive, only the metered toggle stays enabled
  set_vehicle("drive")
  run(0.5)
  out["onroad_enabled"] = {name: getattr(layout, name).enabled for name in
                           ("_primary_btn", "_mode_toggle", "_channel_btn", "_metered_toggle")}
  return out


def drive_driving_labels(params, run) -> dict:
  from openpilot.selfdrive.ui.mici.layouts.settings.toggles import TogglesLayoutMici
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.system.ui.lib.multilang import multilang

  params.put("LongitudinalPersonality", 0)
  layout = TogglesLayoutMici()
  gui_app.push_widget(layout)
  run(0.6)
  personality = layout._personality_toggle
  layout._scroller.scroll_to(personality.rect.x - 20)
  run(0.6)
  title = personality._label
  value = personality._sub_label
  result = {
    "language": multilang.language,
    "personality": title.rendered_lines,
    "value": value.rendered_lines,
    "value_height": value.rect.height,
    "required_value_height": value.get_content_height(int(value.rect.width)),
  }
  experimental = layout._experimental_btn
  layout._scroller.scroll_to(experimental.rect.x - 20)
  run(0.6)
  result["experimental"] = experimental._label.rendered_lines
  return result


def drive_personality_cycle(params, run, tap) -> dict:
  from openpilot.selfdrive.ui.mici.layouts.settings.toggles import TogglesLayoutMici
  from openpilot.system.ui.lib.application import gui_app

  key = "LongitudinalPersonality"
  params.put(key, 0)
  layout = TogglesLayoutMici()
  gui_app.push_widget(layout)
  run()
  personality = layout._personality_toggle
  layout._scroller.scroll_to(personality.rect.x - 20)
  run(0.6)

  persisted_labels = []
  for index in range(4):
    params.put(key, index)
    personality._load_value()
    run()
    persisted_labels.append(personality._sub_label.rendered_lines)

  # Start at the last persisted option and test the wrap and all three forward selections.
  selections = []
  for _ in range(4):
    previous = params.get(key)
    personality._handle_mouse_release(tap)
    deadline = time.monotonic() + 1.0
    while params.get(key) == previous and time.monotonic() < deadline:
      run()
    run()
    selections.append((personality._sub_label.rendered_lines, params.get(key)))
  return {"persisted_labels": persisted_labels, "selections": selections}


def drive_metered_cycle(run, tap) -> dict:
  from types import SimpleNamespace
  from pytest import MonkeyPatch
  from openpilot.selfdrive.ui.mici.layouts.settings.network import network_layout
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.system.ui.lib.wifi_manager import ConnectStatus, MeteredType, WifiState

  wifi = SimpleNamespace(networks=[], wifi_state=WifiState("Test Wi-Fi", ConnectStatus.CONNECTED),
                         ipv4_address="192.0.2.10", current_network_metered=MeteredType.UNKNOWN,
                         is_tethering_active=lambda: False, set_active=lambda _: None, add_callbacks=lambda **_: None,
                         set_ipv4_forward=lambda _: None, process_callbacks=lambda: None)
  writes = []

  def set_metered(value):
    writes.append(value.name)
    wifi.current_network_metered = value

  wifi.set_current_network_metered = set_metered
  with MonkeyPatch.context() as patch:
    patch.setattr(network_layout, "WifiManager", lambda: wifi)
    layout = network_layout.NetworkLayoutMici()
  gui_app.push_widget(layout)
  run()
  toggle = layout._network_metered_btn
  layout._scroller.scroll_to(toggle.rect.x - 20)
  layout._on_network_updated(wifi.networks)
  run(0.6)

  labels = [toggle._sub_label.rendered_lines]
  for _ in range(3):
    assert toggle.enabled
    toggle._handle_mouse_release(tap)
    run()
    labels.append(toggle._sub_label.rendered_lines)
    layout._on_network_updated(wifi.networks)
  return {"labels": labels, "writes": writes}


def drive_reboot_dialog(run, tap) -> dict:
  from pytest import MonkeyPatch
  from openpilot.selfdrive.ui.mici.layouts.settings.device import DeviceLayoutMici, EngagedConfirmationCircleButton
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import gui_app

  layout = DeviceLayoutMici()
  gui_app.push_widget(layout)
  run()
  reboot, _power_off = [item for item in layout._scroller.items if isinstance(item, EngagedConfirmationCircleButton)]
  with MonkeyPatch.context() as patch:
    patch.setattr(type(ui_state), "engaged", property(lambda _: False))
    reboot._handle_mouse_release(tap)
    dialog = gui_app._nav_stack[-1]
    run()
    disengaged_text = dialog._slider._label.text
    gui_app.pop_widget()

    patch.setattr(type(ui_state), "engaged", property(lambda _: True))
    reboot._handle_mouse_release(tap)
    dialog = gui_app._nav_stack[-1]
    run()
    engaged_text = dialog._card.get_value()
  return {"disengaged": disengaged_text, "engaged": engaged_text}


def drive_home_address(run) -> dict:
  from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import gui_app

  home = MiciHomeLayout()
  gui_app.push_widget(home)
  labels = []
  for address in (None, "0.0.0.0", "192.0.2.10"):
    if address is None:
      ui_state.params_memory.remove("NetworkAddress")
    else:
      ui_state.params_memory.put("NetworkAddress", address)
    home._last_refresh = rl.get_time() - 6.0
    run()
    labels.append(home._ip_label.rendered_lines)
  return {"labels": labels}


def drive_home(params, run) -> dict:
  from openpilot.selfdrive.hioniq.release_info import Release
  from openpilot.system.ui.lib.application import MousePos, gui_app
  from openpilot.system.ui.widgets.label import UnifiedLabel
  for key, value in (("Version", "1.4.5"), ("GitBranch", "release"), ("GitCommit", "14e868f0"),
                     ("GitCommitDate", "'1764331200 2025-11-28'")):
    params.put(key, value)
  textures: list[str] = []
  brand_ids: set[int] = set()
  real_texture = gui_app.texture

  def spy_texture(asset_path, *args, **kwargs):
    textures.append(asset_path)
    texture = real_texture(asset_path, *args, **kwargs)
    if asset_path.startswith("ionpilot/"):
      brand_ids.add(texture.id)
    return texture
  gui_app.texture = spy_texture

  brand_draws: list[tuple[float, float, float, float]] = []
  real_ex, real_pro, real_v = rl.draw_texture_ex, rl.draw_texture_pro, rl.draw_texture_v

  def spy_ex(texture, position, rotation, scale, tint):
    if texture.id in brand_ids:
      brand_draws.append((position.x, position.y, texture.width * scale, texture.height * scale))
    return real_ex(texture, position, rotation, scale, tint)

  def spy_pro(texture, source, dest, origin, rotation, tint):
    if texture.id in brand_ids:
      brand_draws.append((dest.x - origin.x, dest.y - origin.y, dest.width, dest.height))
    return real_pro(texture, source, dest, origin, rotation, tint)

  def spy_v(texture, position, tint):
    if texture.id in brand_ids:
      brand_draws.append((position.x, position.y, texture.width, texture.height))
    return real_v(texture, position, tint)
  rl.draw_texture_ex, rl.draw_texture_pro, rl.draw_texture_v = spy_ex, spy_pro, spy_v

  from openpilot.selfdrive.ui.mici.layouts import home as home_screen
  home_screen.local_release = lambda: Release("2026.12.4", "release", "0.11.1", ())
  home = home_screen.MiciHomeLayout()
  calls: list[str] = []
  home.set_callbacks(on_settings=lambda: calls.append("settings"), on_carrot_web=lambda: calls.append("web"))
  gui_app.push_widget(home)
  home.show_event()
  run()
  brand_draws.clear()
  run(count=1)
  labels = [v for v in vars(home).values() if isinstance(v, UnifiedLabel)]
  texts = [label._text for label in labels if isinstance(label._text, str) and label._text]

  def tap(x, y):
    home._handle_mouse_press(MousePos(x, y))
    home._handle_mouse_release(MousePos(x, y))
    return calls.pop() if calls else None
  web = home._web_entry_rect
  symbol = brand_draws[0] if brand_draws else None
  title = home._openpilot_label
  version = home._version_label
  ip = home._ip_label
  return {"texts": texts, "title": title._text, "version": home._version_label._text, "ip_font": home._ip_label.font_size,
          "version_font": home._version_label.font_size, "textures": textures, "brand_draws": brand_draws,
          "title_rect": (title.rect.x, title.rect.y, title.rect.width, title.rect.height),
          "version_rect": (version.rect.x, version.rect.y, version.rect.width, version.rect.height),
          "ip_rect": (ip.rect.x, ip.rect.y, ip.rect.width, ip.rect.height),
          "web_rect": (web.x, web.y, web.width, web.height), "symbol": symbol,
          "symbol_source": (home._symbol_source.x, home._symbol_source.y, home._symbol_source.width, home._symbol_source.height),
          "symbol_canvas": (home._symbol.width, home._symbol.height),
          "tap_right_in": tap(web.x + web.width - 1, web.y + web.height / 2),
          "tap_right_out": tap(web.x + web.width + 1, web.y + web.height / 2),
          "tap_bottom_in": tap(web.x + web.width / 2, web.y + web.height - 1),
          "tap_bottom_out": tap(web.x + web.width / 2, web.y + web.height + 1),
          "tap_symbol": tap(web.x + web.width / 2, web.y + web.height / 2),
          "tap_symbol_edge": tap(web.x + 2, web.y + web.height - 2),
          "tap_title": tap(title.rect.x + 20, title.rect.y + 20),
          "tap_version": tap(version.rect.x + 2, version.rect.y + 2),
          "tap_ip": tap(ip.rect.x + 2, ip.rect.y + 2),
          "tap_above_symbol": tap(web.x + web.width / 2, web.y - 6)}


def drive_device_cards(run) -> dict:
  from openpilot.selfdrive.ui.mici.layouts.settings.device import DeviceLayoutMici
  from openpilot.system.ui.lib.application import gui_app

  layout = DeviceLayoutMici()
  gui_app.push_widget(layout)
  run()
  return {"cards": [type(item).__name__ for item in layout._scroller.items]}

if __name__ == "__main__":
  result = main(sys.argv[1])
  print("RESULT " + json.dumps(result))
