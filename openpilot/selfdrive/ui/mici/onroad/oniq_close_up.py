"""oniq: says at low speed that closing up behind a car is off right now (oniq/closeup/note.py). Display only, only with OniqCloseUp."""
import time

import capnp
import raylib_nb as rl
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.closeup.control import PARAM, SERVICE
from openpilot.oniq.closeup.note import State, Status
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

REFRESH = 0.5  # s
SPEED = 20/3.6  # m/s; faster than this it does not matter
SIZE = 20


class OniqCloseUpNote(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._font = gui_app.font(FontWeight.MEDIUM)
    self._sm: messaging.SubMaster | None = None
    self._state, self._status = State(), None
    self._refresh_at = 0.0

  def _wanted(self) -> bool:
    return (ui_state.started and ui_state.has_longitudinal_control and ui_state.CP is not None and
            ui_state.CP.carFingerprint == "HYUNDAI_IONIQ_9" and self._params.get_bool(PARAM))

  def _read(self, now: float) -> Status | None:
    if not self._wanted():
      self._state = State()
      return None
    if self._sm is None:
      self._sm = messaging.SubMaster([SERVICE])
    self._sm.update(0)
    said = self._sm.logMonoTime[SERVICE]*1e-9 if self._sm.seen[SERVICE] and self._sm[SERVICE].resting else None
    manager = ui_state.sm
    return self._state.update(now, said, manager["managerState"].processes if manager.alive["managerState"] else None)

  def _render(self, rect: rl.Rectangle) -> None:
    now = time.monotonic()
    if now >= self._refresh_at:
      self._refresh_at = now + REFRESH
      try:
        self._status = self._read(now)
      except (messaging.IpcError, capnp.KjException, OSError, ValueError):
        cloudlog.exception("closing up note failed, next try in a minute")
        self._status, self._refresh_at = None, now + 60.0
    if self._status is None or ui_state.sm["carState"].vEgo > SPEED:
      return
    text = tr("closer stop paused") if self._status == Status.rests else tr("closer stop off for this drive")
    # At the top, left of the speed-limit sign: the lead car's distance is under the sign, the rows of the navigation at the bottom
    width = measure_text_cached(self._font, text, SIZE).x
    x, y = rect.x + rect.width - 100 - width, rect.y + 16
    rl.draw_rectangle_rounded(rl.Rectangle(x - 10, y - 6, width + 20, SIZE + 12), 0.5, 8, rl.Color(0, 0, 0, 150))
    rl.draw_text_ex(self._font, text, rl.Vector2(x, y), SIZE, 0, rl.Color(255, 255, 255, 235))
