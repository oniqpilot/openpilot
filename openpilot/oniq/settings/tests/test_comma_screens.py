"""The registry says what the comma's own screens say: every toggle is in it, with the screen's text and rules, and a change
from the phone shows on a page that is open."""
import ast
import itertools
import time
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import owner
from openpilot.oniq.settings import store
from openpilot.oniq.settings.parked import ParkedParam
from openpilot.oniq.settings.registry import BY_KEY, DRIVING, EXPERIMENTAL, FLAGS, ON_COMMA
from openpilot.oniq.settings.tests.test_store import another, car_params
from openpilot.oniq.update.tests.fakes import FakeSM

UI_DIRS = ("openpilot/selfdrive/ui/mici/layouts/settings", "openpilot/oniq/update/ui")
# What the settings pages write that is not a setting for the phone: secrets, one-time actions, requests to other processes.
NOT_FOR_THE_PHONE = {
  "GithubUsername", "GithubSshKeys",
  "CalibrationParams", "LiveTorqueParameters", "LiveParameters", "LiveParametersV2", "LiveDelay", "OnroadCycleRequested",
  "DoReboot", "DoShutdown", "DoUninstall",
  "OniqUpdateRequest", "UpdaterTargetBranch", "IsDriverViewEnabled", "DisableDriverCameraIR",
}


@pytest.fixture(scope="module")
def ui():
  with pytest.MonkeyPatch.context() as patch, OpenpilotPrefix():
    patch.setenv("OFFSCREEN", "1")
    import raylib_nb as rl
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    from openpilot.selfdrive.ui.ui_state import UIState, ui_state
    from openpilot.system.ui.lib.application import gui_app
    params = Params()
    patch.setattr(ui_state, "params", params)
    patch.setattr(ui_state.prime_state, "is_full_prime", lambda: params.get("PrimeType") == 1)
    state = {"engaged": False}
    patch.setattr(UIState, "engaged", property(lambda self: state["engaged"]))
    gui_app.init_window("settings registry tests", fps=60)
    try:
      yield ui_state, state
    finally:
      del gui_app._nav_stack[:]
      gui_app.close()


def messages(ui_state, started, engaged, gear="park", **state):
  """What the car says now, for the comma screen and, through the manager, for the phone."""
  sm = FakeSM(started=started, ignition=started, gear=gear, **state)
  sm["selfdriveState"].enabled = engaged
  for part in ("data", "logMonoTime", "valid", "seen"):
    getattr(ui_state.sm, part).update(getattr(sm, part))
  ParkedParam().tick(sm, ui_state.params)


def pages():
  from openpilot.oniq.update.ui.screen import OniqUpdateLayout
  from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.experimental import ExperimentalLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import HioniqLayoutMici
  from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
  return [cls() for cls in (DrivingLayoutMici, NetworkLayoutMici, HioniqLayoutMici, DeviceLayoutMici, OniqUpdateLayout, ExperimentalLayoutMici,
                               DeveloperLayoutMici)]


def setting_widgets(shown) -> dict:
  """Every widget on the pages that keeps a param, by its key."""
  from openpilot.selfdrive.ui.mici.widgets.button import BigCircleParamControl, BigMultiParamToggle, BigParamControl
  driving, network, _, device, _, _, developer = shown
  found = {"SpeedLimitOffsetKph": driving._road_offset, "GsmApn": network._apn_btn,
           "IsMetric": device._metric_toggle, "JoystickDebugMode": developer._joystick_toggle, "LongitudinalManeuverMode": developer._long_maneuver_toggle,
           "LateralManeuverMode": developer._lat_maneuver_toggle, "AlphaLongitudinalEnabled": developer._alpha_long_toggle}
  for page in shown:
    for widget in page._scroller._items:
      if isinstance(widget, BigParamControl):
        found[widget.param] = widget
      elif isinstance(widget, (BigCircleParamControl, BigMultiParamToggle)):
        found[widget._param] = widget
  return found


def test_the_settings_pages_write_no_param_the_registry_does_not_know():
  """Toggles are found by test_every_toggle_is_registered_with_its_text; this catches a setting written by hand."""
  written = {}
  for folder in UI_DIRS:
    for path in (Path(BASEDIR) / folder).rglob("*.py"):
      if "tests" in path.parts:
        continue
      for node in ast.walk(ast.parse(path.read_text())):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("put", "put_bool", "remove") and node.args
            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
          written[node.args[0].value] = path.name
  assert len(written) > 10
  unknown = {key: name for key, name in written.items() if key not in BY_KEY and key not in NOT_FOR_THE_PHONE}
  assert unknown == {}, "a new setting needs an entry in oniq/settings/registry.py (or a reason in NOT_FOR_THE_PHONE)"


def test_every_toggle_is_registered_with_its_text(ui, monkeypatch):
  from openpilot.selfdrive.ui.mici.widgets import button, dialog
  asked = {}
  monkeypatch.setattr(dialog, "SettingDescriptionDialog", lambda title, description, icon: asked.update(title=title, description=description))
  monkeypatch.setattr(button.gui_app, "push_widget", lambda widget: None)
  found = setting_widgets(pages())
  assert set(found) == set(BY_KEY)
  for key, widget in found.items():
    setting = BY_KEY[key]
    asked.clear()
    if widget._long_press_callback is not None:
      widget._long_press_callback()
    assert asked.get("description", "") == setting.description, key
    assert asked.get("title", getattr(widget, "text", setting.title)) == setting.title, key


def test_the_driving_and_experimental_pages_hold_their_section_in_the_order_of_the_table(ui):
  shown = pages()
  for page, section in ((shown[0], DRIVING), (shown[5], EXPERIMENTAL)):
    keys = {id(widget): key for key, widget in setting_widgets(shown).items()}
    assert [keys[id(w)] for w in page._scroller._items if id(w) in keys] == [s.key for s in BY_KEY.values() if s.section == section]


@pytest.mark.parametrize("key,other", [("OniqGarageSpeed", "OniqAlleySpeed"), ("OniqSteadyHand", "OniqSteerSmooth")])
def test_a_tap_on_a_merged_switch_sets_both(ui, key, other):
  from openpilot.system.ui.lib.application import MousePos
  ui_state, _ = ui
  params = ui_state.params
  params.put("CarParamsPersistent", car_params(), block=True)
  params.put_bool(key, False, block=True)
  params.put_bool(other, True, block=True)  # as an older version may have left it
  toggle = setting_widgets(pages())[key]
  assert toggle._checked
  for value in (False, True):
    toggle._handle_mouse_release(MousePos(0, 0))
    assert toggle._checked is value and params.get(key) is value and params.get(other) is value


DRIVES = ((False, False, "park"), (True, False, "drive"), (True, False, "park"), (True, False, "unknown"), (True, True, "drive"))  # started, engaged, gear
COMMA_ONLY = {"HioniqFrame": ON_COMMA}  # a phone may only look at it
CARS = {
  "none": None,
  "ioniq9": {},
  "ioniq9 stock long": {"openpilotLongitudinalControl": False, "pcmCruise": True},
  "alpha": {"openpilotLongitudinalControl": False, "alphaLongitudinalAvailable": True},
  "other": {"carFingerprint": "HYUNDAI_KONA", "pcmCruise": True},
}


@pytest.mark.parametrize("car", CARS)
@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("allow", ["", '["developer_items"]'])
def test_shown_and_allowed_exactly_as_on_the_screens(ui, monkeypatch, car, release, allow):
  monkeypatch.setenv(owner.ENV, allow)
  ui_state, state = ui
  params = ui_state.params
  params.put("CarParamsPersistent", car_params(**CARS[car]), block=True) if CARS[car] is not None else params.remove("CarParamsPersistent")
  params.put_bool("IsReleaseBranch", release, block=True)
  for (started, engaged, gear), locked, on, prime in itertools.product(DRIVES, (False, True), (False, True), (0, 1)):
    for key in (*FLAGS,):
      params.put_bool(key, locked, block=True)
    for key in ("FollowRoadSpeedLimit", "HioniqFrame", "HioniqRoadVideo", "AlphaLongitudinalEnabled"):
      params.put_bool(key, on, block=True)
    params.put("PrimeType", prime, block=True)
    params.put_bool("IsOffroad", not started, block=True)
    params.put_bool("IsEngaged", engaged, block=True)
    messages(ui_state, started, engaged, gear)
    reader = store.ParamsReader(params)
    reader.refresh()
    ctx = reader.ctx
    ui_state.CP, ui_state.has_longitudinal_control = None, False
    ui_state.is_release, ui_state.started, state["engaged"] = release, started, engaged
    ui_state.update_params()
    assert ctx.has_long == ui_state.has_longitudinal_control
    shown = pages()
    for page in shown:
      if hasattr(page, "_update_toggles"):
        page._update_toggles()
    shown[1]._update_state()
    shown[2]._update_state()
    messages(ui_state, started, engaged, gear)  # fresh
    for key, widget in setting_widgets(shown).items():
      setting = BY_KEY[key]
      case = (key, car, release, started, engaged, gear, locked, on, prime)
      assert setting.visible(ctx) == bool(widget.is_visible), case
      if widget.is_visible:
        reason = setting.blocked(ctx)
        assert (reason is None) == bool(widget.enabled), (case, reason)
        assert setting.phone_blocked(ctx) == COMMA_ONLY.get(key, reason), case


@pytest.mark.parametrize("car", ["ioniq9", "alpha"])
@pytest.mark.parametrize("started,engaged,gear", DRIVES)
@pytest.mark.parametrize("allow", ["", '["developer_items"]'])
def test_the_phone_can_change_exactly_what_the_screen_can(ui, monkeypatch, car, started, engaged, gear, allow):
  """The real toggle on one side, the write path of the bridge on the other, for every setting."""
  monkeypatch.setenv(owner.ENV, allow)
  ui_state, state = ui
  params = ui_state.params
  for key in FLAGS:
    params.put_bool(key, False, block=True)
  params.put("PrimeType", 0, block=True)
  params.put_bool("IsReleaseBranch", False, block=True)
  params.put("CarParamsPersistent", car_params(**CARS[car]), block=True)
  params.put_bool("IsOffroad", not started, block=True)
  params.put_bool("IsEngaged", engaged, block=True)
  ui_state.CP, ui_state.is_release, ui_state.started, state["engaged"] = None, False, started, engaged
  answers = {True: 0, False: 0}
  for key, setting in BY_KEY.items():
    for needed in ("FollowRoadSpeedLimit", "HioniqFrame", "AlphaLongitudinalEnabled"):
      params.put_bool(needed, True, block=True)
    params.put_bool("HioniqRoadVideo", False, block=True)
    shown = pages()
    for page in shown:
      if hasattr(page, "_update_toggles"):
        page._update_toggles()
    for page in shown[1:3]:
      page._update_state()
    widget = setting_widgets(shown)[key]
    messages(ui_state, started, engaged, gear)
    reader = store.ParamsReader(params)
    reader.refresh()
    value = another(setting, reader)
    params.put_bool("OnroadCycleRequested", False, block=True)
    reason = store.change(params, reader.ctx, key, value, reader.values[key])
    if key in COMMA_ONLY:
      assert reason == COMMA_ONLY[key]
      continue
    allowed = bool(widget.is_visible and widget.enabled)
    answers[allowed] += 1
    assert (reason is None) == allowed, (key, reason)
    assert store.same(store.read(params, setting), value if allowed else reader.values[key]), key
    assert params.get_bool("OnroadCycleRequested") == (allowed and setting.restart), key
  assert min(answers.values()) >= (1 if not started else 3 if gear == "park" else 7), answers


@pytest.mark.parametrize("state,allowed", [({}, True), ({"speed": 0.3}, False), ({"car_age_s": 1.0}, False), ({"car_state": False}, False),
                                           ({"car_valid": False}, False), ({"gear": "reverse"}, False), ({"gear": "unknown"}, False)])
def test_the_screen_in_park(ui, state, allowed):
  from openpilot.oniq.settings.ui import changeable_in_park
  ui_state, engaged = ui
  ui_state.started, engaged["engaged"] = True, False
  messages(ui_state, True, False, **state)
  assert changeable_in_park() is allowed
  engaged["engaged"] = True
  assert not changeable_in_park()


def test_a_change_from_elsewhere_shows_on_an_open_page_within_a_second(ui):
  ui_state, state = ui
  from openpilot.oniq.settings.ui import SettingsTick
  from openpilot.system.ui.lib.application import gui_app
  params = ui_state.params
  state["engaged"] = False
  ui_state.started = False
  params.put_bool("IsReleaseBranch", False, block=True)
  ui_state.is_release = False
  params.put("CarParamsPersistent", car_params(alphaLongitudinalAvailable=True), block=True)
  toggles = [s.key for s in BY_KEY.values() if s.kind == "bool"]
  before = {}
  for i, key in enumerate(toggles):
    before[key] = key == "HioniqFrame" or i % 2 == 0
    for stored in (key, *BY_KEY[key].also):
      params.put_bool(stored, before[key], block=True)
  params.put("LongitudinalPersonality", 1, block=True)
  shown = pages()
  driving = shown[0]
  tick = SettingsTick(params)
  stack = gui_app._nav_stack[:]
  gui_app._nav_stack[:] = shown
  try:
    for key in toggles:
      for stored in (key, *BY_KEY[key].also):
        params.put_bool(stored, not before[key], block=True)
    params.put_bool("ShowDebugInfo", True, block=True)
    params.put_bool("IsMetric", True, block=True)
    before |= {"ShowDebugInfo": False, "IsMetric": False}
    params.put("LongitudinalPersonality", 2, block=True)
    start = time.monotonic()
    found = setting_widgets(shown)
    while not (all(found[key]._checked is not before[key] for key in toggles)
               and driving._personality_toggle.value == driving._personality_toggle._options[2]
               and gui_app.show_touches):
      assert time.monotonic() - start < 1.0
      tick()
      time.sleep(0.02)
  finally:
    gui_app._nav_stack[:] = stack
    gui_app.set_show_touches(False)
    gui_app.set_show_fps(False)


def test_a_tap_on_the_driving_style_is_stored_before_a_refresh_can_read_it(ui):
  from openpilot.oniq.settings.ui import refresh
  driving = pages()[0]
  toggle = driving._personality_toggle
  before = toggle.value
  for _ in range(2):
    toggle._handle_mouse_release(None)
    refresh(driving)
  assert toggle._options.index(toggle.value) == (toggle._options.index(before) + 2) % 3


def test_a_setting_with_a_restart_is_one_the_screen_restarts_for(ui, monkeypatch):
  """The phone's change restarts for `restart`; the screens must do it for the same ones, and never while engaged."""
  ui_state, state = ui
  from openpilot.system.ui.lib.application import MousePos, gui_app
  params = ui_state.params
  params.put_bool("IsReleaseBranch", False, block=True)
  params.put("CarParamsPersistent", car_params(alphaLongitudinalAvailable=True), block=True)
  for key in ("HioniqFrame", "AlphaLongitudinalEnabled"):  # on: turning alpha longitudinal off asks nothing
    params.put_bool(key, True, block=True)
  ui_state.is_release, ui_state.started, state["engaged"] = False, False, False
  written, put_bool = [], params.put_bool
  monkeypatch.setattr(params, "put_bool", lambda key, *args, **kwargs: (written.append(key), put_bool(key, *args, **kwargs)))
  found = setting_widgets(pages())
  asked = set()
  for key, setting in BY_KEY.items():
    if setting.kind != "bool":
      continue
    written.clear()
    found[key]._handle_mouse_release(MousePos(0, 0))
    if "OnroadCycleRequested" in written:
      asked.add(key)
  gui_app.set_show_touches(False)
  gui_app.set_show_fps(False)
  assert asked == {s.key for s in BY_KEY.values() if s.restart}
  for key in asked:
    assert BY_KEY[key].blocked(store.ParamsContext(offroad=False, engaged=True)), key
