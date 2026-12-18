"""설정 → 장치 → 오닉파일럿 / 버전: the version details, one update action and the update settings.

Ported from the 12.16 release line (selfdrive/ui/mici/layouts/settings/ionpilot_update.py) onto stock v1.0's mici
widgets. A tap writes OniqUpdateRequest, then wakes system/updated (SIGUSR1). 재부팅해서 적용 shows only while the
launcher's own check passes on the staged build, re-checked on the tap; it writes OniqUpdateApplyRequest and the manager
checks the car again (parked or off) before it sets DoReboot. The same apply path (apply_controller) serves the prompt
「지금 업데이트할까요?」 (prompt.py).

Simplified from 12.16: the stale-tap guard compares the action and the staged build at press and at release (12.16 also
compared the rendered label lines, which stock v1.0's labels do not expose).
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace

import raylib_nb as rl

from openpilot.common.time_helpers import system_time_valid
from openpilot.oniq.update import apply as update_apply
from openpilot.oniq.update import parked
from openpilot.oniq.update.apply import ApplyState, Phase, Staged
from openpilot.oniq.update.channels import channel_name
from openpilot.oniq.update.parked import APPLY_KEY, UpdateScreenLease, monotonic_ms, screen_params
from openpilot.oniq.update.policy import CHANNEL_BRANCHES, channel_branch
from openpilot.oniq.update.release_info import local_release
from openpilot.oniq.update.ui.model import (MODE_LABELS, PendingRequest, StagedCheck, UpdateView, channel_value, check_blocker,
                                            effective_pick, follow_request, home_badge, installed_build_text, read_snapshot,
                                            ready_build, signal_updater, update_view, write_request)
from openpilot.oniq.update.vehicle import car_is_unrecognized
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigMultiToggle, BigParamControl
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, MousePos, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.system.updated import updated as updater

REFRESH_S = 0.5  # updated changes these while the screen is open
HANGUL_LINE_HEIGHT = 1.15

WHITE = rl.Color(255, 255, 255, int(255 * 0.9))
GREY = rl.Color(0xAA, 0xAA, 0xAA, 255)
NOTE_GREY = rl.Color(200, 200, 200, 255)
UPDATE_DOT = rl.Color(83, 190, 255, 255)
UPDATE_ICON = "icons_mici/settings/device/update.png"


def update_allowed() -> bool:
  return parked.update_allowed(ui_state.sm, ui_state.params)


def update_allowed_now() -> bool:
  # The staged git and overlay checks can outlast the sample used to draw the button.
  ui_state.sm.update(0)
  return update_allowed()


staged_check = StagedCheck(updater.FINALIZED, install_dir=updater.BASEDIR)  # the launcher's install check


def pick_now() -> str:
  return effective_pick()


def ready_now(fresh: bool = False) -> Staged | None:
  """The staged build 재부팅해서 적용 installs (the card's S). fresh: the launcher's check run again (a tap that reboots)."""
  pick = pick_now()
  return ready_build(ui_state.params, staged_check.fresh(pick) if fresh else staged_check(pick), pick)


class ApplyController:
  """The one apply path: the card's 재부팅해서 적용, the prompt's 지금 업데이트 and its 나중에 (apply.py's state machine).
  「나중에」 lives as long as this UI process."""

  def __init__(self):
    self._state = ApplyState()

  @property
  def state(self) -> ApplyState:
    if self._state.applying and ui_state.params.get(APPLY_KEY) is None and not ui_state.params.get_bool("DoReboot"):
      self._state = replace(self._state, applying=False)  # the manager refused it
    return self._state

  def status(self) -> str:
    if not self.state.applying:
      return ""
    return tr("Restarting...") if ui_state.params.get_bool("DoReboot") else tr("Installing update...")

  def phase(self) -> Phase:
    return update_apply.phase(self.state, ready_now(), update_allowed())

  def later(self, expected: tuple[str, str] | None) -> bool:
    staged = ready_now(fresh=True)
    if staged is None or staged.key != expected or not update_allowed_now():
      return False
    self._state = update_apply.choose_later(self.state, staged)
    return True

  def confirm(self, expected: tuple[str, str] | None) -> bool:
    if not update_allowed():
      return False
    if self.state.applying:
      return True
    staged = ready_now(fresh=True)
    if staged is None or staged.key != expected or not update_allowed_now():
      return False
    ui_state.params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": staged.branch, "commit": staged.commit}, block=True)
    self._state = update_apply.confirm(self.state, staged, offroad=True)
    return True


apply_controller = ApplyController()


def current_version() -> str | None:
  release = local_release()
  return release.version if release else ui_state.params.get("Version")


def current_view(pending: PendingRequest | None = None) -> UpdateView:
  pick = pick_now()
  record = staged_check(pick)  # one sample for the whole render: the card, the staged check and 받기 share it
  staged = ready_build(ui_state.params, record, pick)
  view = update_view(read_snapshot(ui_state.params, record, pick=pick), current_version(), pending=pending, now=time.monotonic())
  return replace(view, pick=pick, staged_key=staged.key if staged is not None else None)


def current_badge() -> str | None:
  """The home screen's update mark (model.home_badge), from one sample, like the card."""
  pick = pick_now()
  return home_badge(read_snapshot(ui_state.params, staged_check(pick), pick=pick))


def done_now() -> int:
  return read_snapshot(ui_state.params, None).done


class Poll:
  def __init__(self, period: float = REFRESH_S):
    self._period = period
    self._next = 0.0

  def due(self) -> bool:
    now = time.monotonic()
    if now < self._next:
      return False
    self._next = now + self._period
    return True


class UpdateCard(Widget):
  """버전 상세: the versions (installed → target), the installed build, the commits, the state and up to three notes."""

  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width - 40, gui_app.height))
    self.view = current_view()
    self._installed_build = UnifiedLabel(installed_build_text(ui_state.params), font_size=19, text_color=GREY,
                                         wrap_text=False, scroll=True)
    self._status = UnifiedLabel("", font_size=22, font_weight=FontWeight.BOLD, text_color=WHITE, line_height=1.1)

  def refresh(self, view: UpdateView):
    self.view = view
    self._installed_build.set_text(installed_build_text(ui_state.params))
    status = view.status
    if view.summary == tr("New version available") and status.startswith(view.summary):
      status = view.summary
    self._status.set_text(status)

  def _version_font_size(self, width: float) -> int:
    font = gui_app.font(FontWeight.SEMI_BOLD)
    return next((size for size in (26, 22, 19) if measure_text_cached(font, self.view.versions, size).x <= width), 16)

  def _render(self, rect: rl.Rectangle):
    x, width = rect.x + 8, rect.width - 16
    unrecognized = car_is_unrecognized(ui_state.params)
    if unrecognized:
      gui_label(rl.Rectangle(x, rect.y + 10, width, 18), tr("Car not recognized"), 16, rl.GOLD)
    title_top, title_height, title_size = (27, 21, 20) if unrecognized else (19, 32, 28)
    gui_label(rl.Rectangle(x, rect.y + title_top, width, title_height), tr("Version details"), title_size, WHITE,
              font_weight=FontWeight.BOLD)
    gui_label(rl.Rectangle(x, rect.y + 48, width, 29), self.view.versions, self._version_font_size(width), WHITE,
              font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.TOP)
    self._installed_build.render(rl.Rectangle(x, rect.y + 78, width, 23))
    commits = []
    if self.view.target_commit:
      commits.append(tr("Commit {}").format(self.view.target_commit))
    if self.view.newer_commit:
      commits.append(tr("Newer commit {}").format(self.view.newer_commit))
    if commits:
      gui_label(rl.Rectangle(x, rect.y + 101, width, 24), " | ".join(commits), 19, GREY, elide_right=False)
    self._status.render(rl.Rectangle(x, rect.y + (126 if commits else 106), width, 28))
    for i, note in enumerate(self.view.notes):
      gui_label(rl.Rectangle(x, rect.y + 156 + i * 27, width, 27), tr("- {}").format(note), 22, NOTE_GREY,
                font_weight=FontWeight.MEDIUM, alignment=TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.TOP,
                elide_right=True)


class HangulButton(BigButton):
  def __init__(self, text: str, value: str = "", icon=None, font_size: int | None = None):
    self._font_size = font_size
    super().__init__(text, value, icon)
    self._label.set_line_height(HANGUL_LINE_HEIGHT)

  def _get_label_font_size(self):
    return self._font_size or super()._get_label_font_size()


class StagedUpdateButton(HangulButton):
  """A button whose action names a staged build: the build on screen at press must still be the one at release."""

  def __init__(self, text: str, displayed_key: Callable[[], tuple[str, str] | None],
               action: Callable[[tuple[str, str] | None], None], icon=None, font_size: int | None = None):
    super().__init__(text, icon=icon, font_size=font_size)
    self._displayed_key = displayed_key
    self._pressed_key: tuple[str, str] | None = None
    self.set_click_callback(lambda: action(self._pressed_key if self._pressed_key == self._displayed_key() else None))

  def _handle_mouse_press(self, mouse_pos: MousePos) -> None:
    super()._handle_mouse_press(mouse_pos)
    self._pressed_key = self._displayed_key()

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    try:
      super()._handle_mouse_release(mouse_pos)
    finally:
      self._pressed_key = None


class PrimaryUpdateButton(StagedUpdateButton):
  """지금 확인 → 확인하는 중… → 받기 → 받는 중… → 설치 준비 중… → 재부팅해서 적용 → 재부팅합니다: one button, the label
  from the view model. A press acts only if the action at release is the one shown at press."""

  def __init__(self, card: UpdateCard, action: Callable[[str, tuple[str, str] | None], None]):
    self._card = card
    self.action: str | None = None
    self._pressed_action: str | None = None
    super().__init__(tr("check now"), lambda: self._card.view.staged_key, self._activate, font_size=32,
                     icon=gui_app.texture(UPDATE_ICON, 64, 75))
    self._on_action = action

  def _activate(self, key: tuple[str, str] | None):
    if self.action is not None and self.action == self._pressed_action and self.enabled:
      self._on_action(self.action, key)

  def _handle_mouse_press(self, mouse_pos: MousePos) -> None:
    self._pressed_action = self.action
    super()._handle_mouse_press(mouse_pos)


class UpdateModeToggle(BigMultiToggle):
  """업데이트 방식: 확인 후 받기 (OniqUpdateAuto off, the default) or 자동으로 받아 두기 (on)."""

  def __init__(self):
    super().__init__(tr("update method"), [tr(label) for label in MODE_LABELS])
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._sub_label.set_font_size(26)
    self.refresh()

  def _get_label_font_size(self):
    return 32

  def refresh(self):
    self.set_value(self._options[1 if ui_state.params.get_bool("OniqUpdateAuto") else 0])

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    ui_state.params.put_bool("OniqUpdateAuto", self._options.index(self.value) == 1, block=True)


class NoAutoOnMeteredToggle(BigParamControl):
  def __init__(self):
    super().__init__(tr("don't download automatically on mobile data (hotspot)"), "OniqNoAutoOnMetered")
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self.refresh()

  def _get_label_font_size(self):
    return 32

  def refresh(self):
    # unset until the manager writes the default: on
    self.set_checked(bool(self.params.get(self.param, return_default=True)))


class ChannelPicker(NavScroller):
  """The one channel; a tap asks updated to check it and goes back."""

  def __init__(self, current: str, on_pick: Callable[[str], str | None]):
    super().__init__()
    self._on_pick = on_pick
    buttons = []
    for branch in CHANNEL_BRANCHES:
      button = HangulButton(channel_name(branch), tr("current channel") if branch == current else "")
      button.set_click_callback(lambda branch=branch: self._pick(branch))
      buttons.append(button)
    self._scroller.add_widgets(buttons)

  def _pick(self, choice: str):
    branch = channel_branch(choice)
    if branch is None:
      return
    blocker = self._on_pick(branch)
    self.dismiss(lambda: blocker is not None and gui_app.push_widget(BigDialog("", blocker)))


class OniqUpdateLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._card = UpdateCard()
    self._primary_btn = PrimaryUpdateButton(self._card, self._activate)
    self._primary_btn.set_enabled(self._primary_enabled)
    self._mode_toggle = UpdateModeToggle()
    self._metered_toggle = NoAutoOnMeteredToggle()
    self._channel_btn = HangulButton(tr("update channel"))
    self._channel_btn._sub_label.set_font_size(28)
    self._channel_btn.set_click_callback(self._open_channels)
    self._channel_btn.set_enabled(lambda: not apply_controller.state.applying)

    self._lease = UpdateScreenLease(screen_params())
    self._pending: PendingRequest | None = None
    self._poll = Poll()
    self._apply_status = ""
    self._visible = False
    self._refresh_settings()
    self._show(self._card.view)
    self._scroller.add_widgets([self._card, self._primary_btn, self._mode_toggle, self._metered_toggle, self._channel_btn])

  @staticmethod
  def _blocker() -> str | None:
    return check_blocker(ui_state.params.get_bool("DisableUpdates"), system_time_valid())

  def _send(self, kind: str, pick: str | None, commit: str | None = None):
    # the request first, then the wake: updated reads what to do from the request, whenever the signal lands
    rid = write_request(ui_state.params, kind, pick, commit)
    self._pending = PendingRequest(kind, time.monotonic(), id=rid)
    self._show(current_view(self._pending))
    signal_updater()

  def _request_status(self) -> str:
    return self._card.view.busy_status or apply_controller.status()

  def _request(self, kind: str):
    if self._request_status():
      return
    blocker = self._blocker()
    if blocker is not None:
      gui_app.push_widget(BigDialog("", blocker))
      return
    view = self._card.view
    self._send(kind, view.pick, view.fetch_commit if kind == "fetch" else None)

  def _primary_enabled(self) -> bool:
    action = self._primary_btn.action
    return action is not None and (action != "install" or update_allowed())

  def _activate(self, action: str, key: tuple[str, str] | None):
    if action == "install":
      self._reboot(key)
    else:
      self._request(action)

  def _show(self, view: UpdateView):
    self._apply_status = apply_controller.status()
    if self._apply_status:
      view = replace(view, status=self._apply_status, busy_status=self._apply_status)
    self._card.refresh(view)

    action, text, version = None, tr("check now"), ""
    if view.busy_status:
      text = view.busy_status
    elif view.can_fetch and (not view.can_reboot or self._blocker() is None or not update_allowed()):
      action, text, version = "fetch", tr("download"), view.fetch_version
    elif view.can_reboot:
      action, text, version = "install", tr("Install update"), view.reboot_version
    elif view.can_check:
      action = "check"
    self._primary_btn.action = action
    if self._primary_btn.text != text:
      self._primary_btn.set_text(text)
    if self._primary_btn.value != version:
      self._primary_btn.set_value(version)

  def _set_channel(self, branch: str) -> str | None:
    """The channel never changes (there is one); picking it asks for a check unless a download is busy."""
    if self._pending is not None and self._pending.kind == "fetch":
      self._follow_pending()
      if self._pending is not None and (status := current_view(self._pending).busy_status):
        return status
    self._refresh_settings()
    blocker = self._blocker()
    if blocker is None:
      self._send("check", branch)
    else:
      self._show(current_view(self._pending))
    return blocker

  def _reboot(self, expected: tuple[str, str] | None):
    if not self._request_status():
      apply_controller.confirm(expected)
      self._show(current_view(self._pending))

  def _open_channels(self):
    gui_app.push_widget(ChannelPicker(pick_now(), self._set_channel))

  def _refresh_settings(self):
    self._mode_toggle.refresh()
    self._metered_toggle.refresh()
    self._channel_btn.set_value(channel_value(pick_now()))

  def _update_state(self):
    self._lease.update(self._visible, monotonic_ms())
    super()._update_state()
    if self._poll.due() or self._apply_status != apply_controller.status():
      self._follow_pending()
      self._show(current_view(self._pending))
      self._refresh_settings()

  def _follow_pending(self):
    if self._pending is not None:
      params = ui_state.params
      self._pending = follow_request(self._pending, params.get("UpdaterState") or "", done_now(), params.get("OniqUpdateTaken"))

  def show_event(self):
    super().show_event()
    self._visible = True
    self._lease.update(True, monotonic_ms())
    self._follow_pending()  # a pass may have finished while the screen was away
    self._show(current_view(self._pending))
    self._refresh_settings()

  def hide_event(self):
    self._visible = False
    self._lease.update(False, monotonic_ms())
    super().hide_event()


class OniqUpdateBigButton(BigButton):
  """설정 → 장치: 오닉파일럿 / 버전 1.0.1, with a blue dot when an update is found or staged."""

  def __init__(self):
    super().__init__(tr("ONIQPILOT"), "", gui_app.texture(UPDATE_ICON, 64, 75))  # lang.BRAND, through the catalog: its syllables are in the font atlas
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._sub_label.set_font_size(26)
    self._poll = Poll(1.0)
    self._screen: OniqUpdateLayout | None = None
    self.has_update = False
    self.set_click_callback(self._open)
    self._refresh()

  def _get_label_font_size(self):
    return 34

  def _refresh(self):
    view = current_view()
    value = tr("Version {}").format(view.installed_version)
    if value != self.value:
      self.set_value(value)
    self.has_update = view.has_update

  def _draw_content(self, btn_y: float):
    super()._draw_content(btn_y)
    if self.has_update and self.value:
      font = gui_app.font(FontWeight.ROMAN)
      width = measure_text_cached(font, self.value, 26).x
      x = self._rect.x + self.LABEL_HORIZONTAL_PADDING + width + 13
      y = btn_y + self._rect.height - self.LABEL_VERTICAL_PADDING - 14
      rl.draw_circle(int(x), int(y), 5, UPDATE_DOT)

  def _update_state(self):
    super()._update_state()
    if self._poll.due():
      self._refresh()

  def _open(self):
    if self._screen is None:
      self._screen = OniqUpdateLayout()
    gui_app.push_widget(self._screen)
