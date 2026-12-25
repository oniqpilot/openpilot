"""Shows a setting changed elsewhere (the phone) on the comma screen that is already open, and applies what the UI itself uses.

A thread watches the settings files and re-reads the UI's own state (ui_state has such a thread too); the UI thread only
looks at a flag. After a change, and only then, the open pages read their own values again, as they do when shown. A page
learns of the change from the tick, which runs under every page:
  - a page with _update_toggles() (driving, device, developer) reloads all of itself, as it does when shown;
  - any settings toggle on a page reloads its own value;
  - a dialog that needs more has settings_changed().
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from openpilot.common.realtime import drop_realtime
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.settings.registry import in_park
from openpilot.oniq.settings.store import KEYS, ParamsContext, Watch
from openpilot.oniq.update.vehicle import parked_disengaged
from openpilot.selfdrive.ui.mici.widgets.button import BigCircleParamControl, BigMultiParamToggle, BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app

POLL_S = 0.25


def ui_context() -> ParamsContext:
  """What the registry's rules look at, from what this process receives."""
  started = ui_state.started
  return ParamsContext(offroad=not started, engaged=ui_state.engaged, parked=started and parked_disengaged(ui_state.sm),
                       CP=ui_state.CP, has_long=ui_state.has_longitudinal_control)


def changeable_in_park() -> bool:
  return in_park(ui_context()) is None


class SettingsTick:
  def __init__(self, params: Any = None, poll_s: float = POLL_S) -> None:
    self._watch = Watch(params if params is not None else ui_state.params, KEYS)
    self._watch.poll()  # the pages read these values themselves
    self._changed = False
    self._debug = False
    self._poll_s = poll_s
    threading.Thread(target=self._run, name="settings_watch", daemon=True).start()

  def _run(self) -> None:
    drop_realtime()
    while True:
      time.sleep(self._poll_s)
      if not self._watch.poll():
        continue
      try:
        ui_state.update_params()
        self._debug = ui_state.params.get_bool("ShowDebugInfo")
      except Exception:
        cloudlog.exception("settings re-read failed")
      self._changed = True

  def __call__(self) -> None:
    if not self._changed:
      return
    self._changed = False  # before reading: a change from now on sets it again
    try:
      gui_app.set_show_touches(self._debug)
      gui_app.set_show_fps(self._debug)
      for page in list(gui_app._nav_stack):
        refresh(page)
    except Exception:
      cloudlog.exception("settings refresh failed")  # never take the UI down for a setting


def refresh(page: Any) -> None:
  for name in ("_update_toggles", "settings_changed"):
    hook: Callable[[], None] | None = getattr(page, name, None)
    if hook is not None:
      hook()
  for widget in getattr(getattr(page, "_scroller", None), "_items", ()):
    if isinstance(widget, BigMultiParamToggle):
      widget._load_value()
    elif isinstance(widget, (BigParamControl, BigCircleParamControl)):
      widget.refresh()
