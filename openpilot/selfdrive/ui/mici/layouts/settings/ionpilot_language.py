"""The device panel's 「언어 · Language」 entry and its picker: 한국어 / English, written as LanguageSetting main_ko | main_en.

The same param moves the screen text, soundd's voice and carrot web (see system/ui/lib/ionpilot_lang.py). A pick restarts
the UI so the new language is loaded from the start; the manager brings it back at once. Offroad only.
"""
from openpilot.selfdrive.ui.ionpilot_language import choose
from openpilot.selfdrive.ui.mici.layouts.settings.ionpilot_update import _Poll as Poll
from openpilot.selfdrive.ui.mici.layouts.settings.ionview import HANGUL_LINE_HEIGHT
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib import ionpilot_lang as lang
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import multilang, tr
from openpilot.system.ui.widgets.scroller import NavScroller


def offroad() -> bool:
  return ui_state.is_offroad()


def pick(language: str) -> bool:
  """What a tap on one of the two choices does."""
  return choose(ui_state.params, language, loaded=multilang.language, offroad=offroad(), restart=gui_app.request_close)


class _LanguagePicker(NavScroller):
  """Two choices, each named in its own language and never translated; the one in use says so."""

  def __init__(self):
    super().__init__()
    self._buttons = {}
    current = lang.read(ui_state.params)
    for language in lang.CHOICES:
      button = BigButton(lang.NAME[language], tr("current language") if language == current else "")
      button._label.set_line_height(HANGUL_LINE_HEIGHT)
      button.set_enabled(offroad)
      button.set_click_callback(lambda language=language: self._pick(language))
      self._buttons[language] = button
    self._scroller.add_widgets(list(self._buttons.values()))

  def _pick(self, language: str):
    if pick(language):
      self.dismiss()


class IonpilotLanguageBigButton(BigButton):
  """In the device panel: 「언어」 / 「Language」 with the language in use as its value; a tap opens the picker."""

  def __init__(self):
    super().__init__(tr("language"), lang.NAME[lang.read(ui_state.params)])
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._poll = Poll(1.0)
    self.set_enabled(offroad)
    self.set_click_callback(lambda: gui_app.push_widget(_LanguagePicker()))

  def _update_state(self):
    super()._update_state()
    if not self._poll.due():  # the phone wizard and carrot web can change it while the panel is open
      return
    value = lang.NAME[lang.read(ui_state.params)]
    if self.value != value:
      self.set_value(value)
