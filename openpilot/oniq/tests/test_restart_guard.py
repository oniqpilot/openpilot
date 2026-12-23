"""No settings tap on the comma four may restart the drive while openpilot is engaged: hardwared cycles offroad without checking."""
import time

import pytest

CYCLE = "OnroadCycleRequested"


@pytest.fixture(scope="module")
def ui():
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  with pytest.MonkeyPatch.context() as patch, OpenpilotPrefix():
    patch.setenv("OFFSCREEN", "1")
    import raylib_nb as rl
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    from openpilot.selfdrive.ui.ui_state import UIState, ui_state
    from openpilot.system.ui.lib.application import gui_app
    patch.setattr(ui_state, "params", Params())
    state = {"engaged": False}
    patch.setattr(UIState, "engaged", property(lambda self: state["engaged"]))
    gui_app.init_window("restart guard tests", fps=60)
    try:
      yield ui_state, state
    finally:
      del gui_app._nav_stack[:]
      gui_app.close()


@pytest.fixture(params=["driving", "developer", "device"])
def layout(ui, request):
  ui_state, state = ui
  state["engaged"] = False
  from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  ui_state.params.remove(CYCLE)
  return {"driving": DrivingLayoutMici, "developer": DeveloperLayoutMici, "device": DeviceLayoutMici}[request.param]()


def toggles(layout):
  from openpilot.selfdrive.ui.mici.widgets.button import BigCircleToggle, BigToggle
  return [w for w in layout._scroller._items if isinstance(w, (BigToggle, BigCircleToggle))]


def cycle_requested(params) -> bool:
  time.sleep(0.1)  # the restart request is an asynchronous put
  return params.get_bool(CYCLE)


def tap(widget):
  from openpilot.system.ui.lib.application import MousePos
  if widget.enabled:
    widget._handle_mouse_release(MousePos(0, 0))


def test_no_toggle_restarts_the_drive_while_engaged(ui, layout):
  ui_state, state = ui
  state["engaged"] = True
  found = toggles(layout)
  assert found
  for widget in found:
    tap(widget)
    assert not cycle_requested(ui_state.params), getattr(widget, "param", widget)


def test_the_lamp_toggle_saves_and_never_restarts(ui):
  ui_state, state = ui
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  lamp = next(w for w in toggles(DrivingLayoutMici()) if getattr(w, "param", "") == "OniqLaneChangeLamp")
  for engaged in (False, True):
    state["engaged"] = engaged
    ui_state.params.remove(CYCLE)
    before = ui_state.params.get_bool("OniqLaneChangeLamp")
    tap(lamp)
    assert ui_state.params.get_bool("OniqLaneChangeLamp") is not before
    assert not cycle_requested(ui_state.params)


@pytest.mark.parametrize("engaged", [False, True])
def test_alpha_longitudinal_confirmed_after_engaging_changes_nothing(ui, engaged, monkeypatch):
  ui_state, state = ui
  state["engaged"] = False
  from openpilot.selfdrive.ui.mici.layouts.settings import developer
  ui_state.params.remove(CYCLE)
  ui_state.params.put_bool("AlphaLongitudinalEnabled", False, block=True)
  layout = developer.DeveloperLayoutMici()
  confirm = []
  monkeypatch.setattr(developer, "AlphaLongConfirmPage", lambda on_confirm: confirm.append(on_confirm))
  monkeypatch.setattr(developer.gui_app, "push_widget", lambda widget: None)
  layout._on_alpha_long_enabled(True)
  state["engaged"] = engaged  # while the page was open
  confirm[0]()
  assert ui_state.params.get_bool("AlphaLongitudinalEnabled") is not engaged
  assert cycle_requested(ui_state.params) is not engaged
