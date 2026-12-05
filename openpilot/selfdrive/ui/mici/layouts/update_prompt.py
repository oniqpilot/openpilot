"""「지금 업데이트할까요? 약 N분 걸려요」 [지금 업데이트] [나중에]: asked when parked (offroad) with a ready build, on top
of the main layout only (never over settings, onboarding or another screen). update_apply decides; the settings
screen's apply_controller holds 「나중에」 and is the one apply path (the card's 재부팅해서 적용 uses it too).

The question closes by itself when the build stops being ready or the car goes onroad; that is not 「나중에」, so it
comes back when parked again. It has no swipe-back: a system pop also fires the back callback, so only the buttons
choose.
"""
import time

import pyray as rl

from openpilot.selfdrive.ionview.update_apply import Phase
from openpilot.selfdrive.ui.ionpilot_update import prompt_text
from openpilot.selfdrive.ui.mici.layouts.settings import ionpilot_update as update_screen
from openpilot.selfdrive.ui.mici.layouts.settings.ionpilot_update import GREY, WHITE, StagedUpdateButton, offroad, update_allowed
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller

POLL_S = 1.0
CARD_WIDTH = 420  # the first button shows at the right edge: the choices are there


def _controller():
  return update_screen.apply_controller  # read at call time: one controller for the card and the prompt


class _QuestionCard(Widget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, CARD_WIDTH, gui_app.height))
    self._ready = UnifiedLabel("", font_size=24, font_weight=FontWeight.SEMI_BOLD, text_color=GREY)
    self._question = UnifiedLabel("", font_size=36, font_weight=FontWeight.BOLD, text_color=WHITE, line_height=1.1)
    self.polled_key: tuple[str, str] | None = None
    self.drawn_key: tuple[str, str] | None = None
    self._estimate = UnifiedLabel("", font_size=26, font_weight=FontWeight.MEDIUM, text_color=GREY, line_height=1.1)

  def set_texts(self, ready: str, question: str, key: tuple[str, str]):
    self.polled_key = key
    head, _, rest = question.partition("\n")
    self._ready.set_text(ready)
    self._question.set_text(head)
    self._estimate.set_text(rest)

  def _render(self, rect: rl.Rectangle):
    x, width = rect.x + 8, rect.width - 16
    ready_rect = rl.Rectangle(x, rect.y + 16, width, 30)
    self._ready.render(ready_rect)
    visible = rl.get_collision_rec(ready_rect, self._hit_rect)
    if visible.width >= ready_rect.width and visible.height >= ready_rect.height:
      self.drawn_key = self.polled_key
    self._question.render(rl.Rectangle(x, rect.y + 52, width, 46))
    self._estimate.render(rl.Rectangle(x, rect.y + 104, width, 110))  # up to three lines


class UpdatePrompt(NavScroller):
  def __init__(self):
    super().__init__()
    self.question = ""
    self._rendered_key: tuple[str, str] | None = None
    self._card = _QuestionCard()
    self._now_btn = StagedUpdateButton(tr("update now"), self._actionable_key, self._update_now,
                                       icon=gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70))
    self._later_btn = StagedUpdateButton(tr("later"), self._actionable_key, self._later)
    for button in (self._now_btn, self._later_btn):
      button.set_enabled(lambda: offroad() and update_allowed() and not _controller().state.applying)
    self._next_poll = 0.0
    self._scroller.add_widgets([self._card, self._now_btn, self._later_btn])

  def _back_enabled(self) -> bool:
    return False

  def show_event(self):
    super().show_event()
    self._rendered_key = None
    self._refresh_or_close()

  def _refresh(self) -> bool:
    """False when there is nothing to ask any more (the build is gone, or onroad); applying keeps the screen."""
    self._next_poll = time.monotonic() + POLL_S
    staged = update_screen.ready_now()
    if _controller().state.applying:
      return True
    if staged is None or not (offroad() and update_allowed()):
      self._card.polled_key = None
      return False
    ready = tr("Your update is ready")
    if staged.version:  # 「업데이트 준비됐어요 · 2026.12.1」
      ready = tr("{} - {}").format(ready, staged.version)
    self.question = prompt_text(staged)
    self._card.set_texts(ready, self.question, staged.key)
    return True

  def _actionable_key(self) -> tuple[str, str] | None:
    return self._rendered_key if self._rendered_key == self._card.polled_key else None

  def _render(self, rect: rl.Rectangle):
    self._card.drawn_key = None
    super()._render(rect)
    # Promote the drawn build only after the scroller processes this frame's input.
    if self.enabled and not self.is_dismissing and self._card.drawn_key is not None:
      self._rendered_key = self._card.drawn_key

  def _update_state(self):
    super()._update_state()
    if time.monotonic() >= self._next_poll:
      self._refresh_or_close()

  def _refresh_or_close(self):
    if not self._refresh():
      self._close()

  def _close(self):
    if not self.is_dismissing:
      self.dismiss()

  def _update_now(self, expected: tuple[str, str] | None):
    if not _controller().confirm(expected):
      self._refresh_or_close()

  def _later(self, expected: tuple[str, str] | None):
    if _controller().later(expected):
      self._close()
    else:
      self._refresh_or_close()


_prompt: UpdatePrompt | None = None


def open_prompt() -> None:
  """Show the question (the notice's tap, or PromptTick). Offroad with a ready build only."""
  global _prompt
  if not (offroad() and update_allowed()) or update_screen.ready_now() is None:
    return
  if _prompt is None:
    _prompt = UpdatePrompt()
  if not gui_app.widget_in_stack(_prompt):
    gui_app.push_widget(_prompt)


class PromptTick:
  """A nav stack tick: asks when update_apply says prompted and the main layout is on top (nothing else open)."""

  def __init__(self, main: Widget):
    self._main = main
    self._next = 0.0

  def __call__(self) -> None:
    now = time.monotonic()
    if now < self._next:
      return
    self._next = now + POLL_S
    if gui_app.get_active_widget() is self._main and _controller().phase() == Phase.PROMPTED:
      open_prompt()
