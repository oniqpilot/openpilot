"""「실험 기능」: every setting of the registry's experimental section, with its text and rules from there."""
from openpilot.oniq.settings.registry import EXPERIMENTAL, SETTINGS, Setting
from openpilot.oniq.settings.store import read
from openpilot.oniq.settings.ui import ui_context
from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import MousePos
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.scroller import NavScroller


class SettingToggle(BigParamControl):
  def __init__(self, setting: Setting):
    self._setting = setting
    super().__init__(tr(setting.title), setting.key, description=tr(setting.description))
    self.set_visible(lambda: setting.visible(ui_context()))
    self.set_enabled(lambda: setting.blocked(ui_context()) is None)
    self.refresh()

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    for key in self._setting.also:
      self.params.put_bool(key, self._checked, block=True)

  def refresh(self):
    self.set_checked(read(self.params, self._setting) is True)


class ExperimentalLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._toggles = [SettingToggle(setting) for setting in SETTINGS if setting.section == EXPERIMENTAL]
    self._scroller.add_widgets(self._toggles)

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    for toggle in self._toggles:
      toggle.refresh()
