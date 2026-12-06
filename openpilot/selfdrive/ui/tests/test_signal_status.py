"""Exercise both real HUD entry points and the C4 lamp without a display server."""
import ast
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).parents[1]


@pytest.fixture
def display(monkeypatch):
  rl = Mock()
  rl.Color.side_effect = lambda *values: tuple(values)
  rl.Vector2.side_effect = lambda x, y: NS(x=x, y=y)
  rl.Rectangle.side_effect = lambda x, y, width, height: NS(x=x, y=y, width=width, height=height)
  monkeypatch.setitem(sys.modules, 'pyray', rl)
  spec = importlib.util.spec_from_file_location('openpilot.selfdrive.ui.signal_status', ROOT/'signal_status.py')
  module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
  monkeypatch.setitem(sys.modules, spec.name, module)

  class SM(dict):
    valid = {'longitudinalPlan': True}
    alive = {'longitudinalPlan': True}

  sm = SM(longitudinalPlan=NS(signalDetectionSuspended=True, trafficState=1))
  module.signal_display_status = Mock(return_value=(0, False, False))
  module.display_requested = lambda: True
  return module, rl, NS(sm=sm)


def methods(path, names, namespace):
  tree = ast.parse(path.read_text(encoding='utf8'))
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
             and any(isinstance(m, ast.FunctionDef) and m.name in names for m in n.body))
  nodes = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in names]
  exec(compile(ast.Module(nodes, type_ignores=[]), str(path), 'exec'), namespace)
  return namespace


def test_pause_is_gray_with_two_bars_and_requires_live_plan(display):
  module, rl, ui = display
  assert module.signal_detection_paused(ui.sm)
  module.draw_signal_pause(100, 200, 24)
  assert rl.draw_circle.call_args.args[-1] == (75, 80, 85, 245)
  assert rl.draw_line_ex.call_count == 2
  ui.sm.alive = {'longitudinalPlan': False}
  assert not module.signal_detection_paused(ui.sm)


def test_c3_pause_replaces_red_and_green_icons(display):
  _, rl, ui = display
  ns = methods(ROOT/'onroad/hud_renderer.py', {'_draw_carrot_traffic_light'}, dict(ui_state=ui))
  renderer = NS(_get_traffic_state=Mock(), _get_traffic_state_carrot=Mock(), _draw_texture_rect=Mock())
  ns['_draw_carrot_traffic_light'](renderer, 100, 200)
  assert rl.draw_circle.call_args.args[:3] == (100, 470, 32)
  renderer._get_traffic_state.assert_not_called()
  renderer._draw_texture_rect.assert_not_called()


def test_c4_navigation_countdown_is_suppressed_during_pause(display):
  _, _, ui = display
  ns = methods(ROOT/'mici/onroad/hud_renderer.py', {'_get_traffic_light_info'}, {"ui_state": ui})
  assert ns['_get_traffic_light_info'](NS()) is None


@pytest.mark.parametrize('mode,traffic,color,paused,capable,active,expected', [
  (0, 1, 2, True, True, True, 'off'),
  (2, 0, 0, False, False, False, 'idle'),
  (2, 0, 1, False, False, False, 'red'),
  (2, 0, 2, False, False, False, 'green'),
  (2, 0, 3, False, False, False, 'mixed'),
  (2, 2, 0, False, False, False, 'green'),
  (2, 1, 0, False, True, True, 'stop'),
  (2, 1, 0, False, False, True, 'stop_uncontrolled'),
  (2, 1, 0, False, True, False, 'stop_uncontrolled'),
  (2, 0, 2, True, False, False, 'paused'),
])
def test_c4_recognition_status(display, mode, traffic, color, paused, capable, active, expected):
  module, _, ui = display
  ui.sm.update(longitudinalPlan=NS(trafficState=traffic, signalObservationColor=color, signalDetectionSuspended=paused),
               carControl=NS(longActive=active))
  ui.sm.valid = ui.sm.alive = {"longitudinalPlan": True, "carControl": True}
  ui.sm.recv_frame = {"longitudinalPlan": 10, "carControl": 10}
  assert module.traffic_light_status(ui.sm, mode, capable, 10) == expected


def test_c4_recognition_keeps_live_departure_veto_after_color_expires(display):
  module, _, ui = display
  ui.sm['longitudinalPlan'] = NS(trafficState=0, signalObservationColor=0, signalAssistAction=1, signalDetectionSuspended=False)
  ui.sm.recv_frame = {"longitudinalPlan": 10}
  assert module.traffic_light_status(ui.sm, 2, False, 10) == 'departure_veto'
  assert module.traffic_light_status(ui.sm, 2, False, 11) == 'idle'


def test_c4_recognition_ignores_stale_plan_control_and_held_color(display):
  module, _, ui = display
  ui.sm['longitudinalPlan'].signalDetectionSuspended = False
  ui.sm.valid = ui.sm.alive = {"longitudinalPlan": True, "carControl": True}
  ui.sm.recv_frame = {"longitudinalPlan": 10, "carControl": 9}
  assert module.traffic_light_status(ui.sm, 2, True, 10) == 'stop_uncontrolled'
  ui.sm.alive['longitudinalPlan'] = False
  module.signal_display_status.return_value = (2, False, True)
  assert module.traffic_light_status(ui.sm, 2, False, 10) == 'green'
  module.signal_display_status.return_value = (2, True, True)
  assert module.traffic_light_status(ui.sm, 2, False, 10) == 'idle'
  module.signal_display_status.return_value = (2, False, False)
  assert module.traffic_light_status(ui.sm, 2, False, 10) == 'idle'


@pytest.mark.parametrize('color,action,expected', [(1, 0, (255,75,75,255)), (2,0,(60,255,120,255)),
  (3,0,(255,185,40,255)), (0,1,(160,165,170,255)), (1,2,(255,75,75,255)), (2,3,(60,255,120,255))])
def test_ring_reports_evidence_dot_reports_action(display, color, action, expected):
  module, rl, ui = display
  plan = ui.sm['longitudinalPlan']
  plan.signalDetectionSuspended = False
  plan.signalObservationColor, plan.signalAssistAction = color, action
  module.signal_display_status.return_value = (color, False, True)
  assert module.draw_signal_assist(ui.sm, 100, 200, 32)
  assert rl.draw_circle_lines.call_count == 3
  assert all(c.args[-1] == expected for c in rl.draw_circle_lines.call_args_list)
  assert rl.draw_circle.call_count == (2 if action else 0)
  ui.sm.alive = {'longitudinalPlan': False}
  assert module.signal_assist_status(ui.sm) == (color,0)
  module.signal_display_status.return_value = (0, False, False)
  assert not module.draw_signal_assist(ui.sm, 100, 200, 32)


def test_usb_ring_is_visible_even_without_native_lamp(display):
  _, rl, ui = display
  ui.sm['longitudinalPlan'] = NS(signalDetectionSuspended=False, signalObservationColor=2, signalAssistAction=3)
  ns = methods(ROOT/'onroad/hud_renderer.py', {'_draw_carrot_traffic_light'}, dict(ui_state=ui))
  renderer = NS(_get_traffic_state=lambda:0, _get_traffic_state_carrot=lambda:0, _draw_texture_rect=Mock())
  ns['_draw_carrot_traffic_light'](renderer, 100, 200)
  renderer._draw_texture_rect.assert_not_called()
  assert rl.draw_circle_lines.call_count == 3 and rl.draw_circle.call_count == 2


def test_display_survives_inactive_control_and_unknown_stays_visible(display):
  module, rl, ui = display
  ui.sm['longitudinalPlan'] = NS(signalDetectionSuspended=False, signalObservationColor=0, signalAssistAction=0)
  module.signal_display_status.return_value = (2, True, True)
  assert module.signal_assist_status(ui.sm) == (2, 0)
  assert module.draw_signal_assist(ui.sm, 100, 200, 32)
  assert rl.draw_circle_lines.call_args.args[-1] == (33, 140, 66, 255)
  module.signal_display_status.return_value = (0, False, False)
  assert module.draw_signal_assist(ui.sm, 100, 200, 32)
  assert rl.draw_circle_lines.call_args.args[-1] == (160, 165, 170, 255)


def test_mode_zero_hides_auxiliary_even_with_old_packet(display):
  module, rl, ui = display
  module.display_requested = lambda: False
  module.signal_display_status.return_value = (2, False, True)
  assert not module.signal_display_visible(ui.sm)
  assert not module.draw_signal_assist(ui.sm, 100, 200, 32)
  rl.draw_circle_lines.assert_not_called()
