"""Parked, read-only display of the packaged manual-driving reference."""
import raylib_nb as rl

from openpilot.oniq.driver_style.reference import load_reference
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller


def _number(value: float | None, digits: int = 1) -> str:
  return tr("Not measured") if value is None else f"{value:.{digits}f}"


class _ReferenceCard(Widget):
  def __init__(self, title: str, rows: list[str]):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 450, 190))
    self.labels = [UnifiedLabel(title, font_size=30, font_weight=FontWeight.BOLD, max_width=430)]
    self.labels += [UnifiedLabel(row, font_size=23, max_width=430) for row in rows]

  def _render(self, _):
    y = self.rect.y + 4
    for label in self.labels:
      label.set_position(self.rect.x + 6, y)
      label.render()
      y += 42 if label is self.labels[0] else 31

  def clear(self):
    for label in self.labels:
      label.set_text("")


class ManualReferencePage(NavScroller):
  def __init__(self, reference):
    super().__init__()
    side = tr("Right") if (reference.offset_cm or 0) > 0 else tr("Left") if (reference.offset_cm or 0) < 0 else tr("Centre")
    lane_row = (tr("{}: {} cm from lane centre").format(side, _number(abs(reference.offset_cm), 0))
                if reference.offset_cm is not None else tr("Lane position not measured"))
    self.cards = [
      _ReferenceCard(tr("My driving reference"), [
        tr("{} manual trips").format(reference.trip_count),
        tr("Measured driving, shown for reference."),
        tr("Driving settings stay unchanged."),
      ]),
      _ReferenceCard(tr("Following and coasting"), [
        tr("Following: {} s ({} samples)").format(_number(reference.following_s), reference.follow_count),
        tr("Coasting: {} s ({} samples)").format(_number(reference.coast_s), reference.coast_count),
      ]),
      _ReferenceCard(tr("Final part of a stop"), [
        tr("From 0.3 m/s to standstill"),
        tr("{} s / {} cm ({} samples)").format(_number(reference.stop_s), _number(reference.stop_cm, 0), reference.stop_count),
        tr("This is after initial braking."),
      ]),
      _ReferenceCard(tr("Camera in lane"), [
        lane_row,
        tr("{} seconds of lane samples").format(reference.lane_seconds),
      ]),
    ]
    self._scroller.add_widgets(self.cards)

  def _update_state(self):
    if not ui_state.is_offroad():
      self.set_visible(False)
      for card in self.cards:
        card.clear()
      if gui_app.get_active_widget() is self:
        gui_app.pop_widget()
      return
    super()._update_state()


class ManualReferenceButton(BigButton):
  def __init__(self):
    super().__init__(tr("My driving reference"), tr("View measured manual driving"), scroll=True)
    self._reference = load_reference()
    self.set_visible(lambda: ui_state.is_offroad() and self._reference is not None)
    self.set_click_callback(self._open)

  def refresh(self):
    self._reference = load_reference()

  def _open(self):
    if not ui_state.is_offroad():
      return
    self.refresh()
    if self._reference is not None:
      gui_app.push_widget(ManualReferencePage(self._reference))
