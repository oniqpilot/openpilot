"""Version details, one update action, and update settings. Opened from the device panel.

A tap writes IonpilotUpdateRequest, then wakes system/updated (SIGUSR1); a pick writes the stock slot
UpdaterTargetBranch and a check request. 재부팅해서 적용 shows only while the launcher's own check passes on the staged
build, re-checked on the tap; the manager checks Park again before rebooting. The same apply path (apply_controller) serves the parked
prompt 「지금 업데이트할까요?」 (mici/layouts/update_prompt.py).
"""
from __future__ import annotations


import time
from collections.abc import Callable
from dataclasses import replace

import pyray as rl

from openpilot.common.time_helpers import system_time_valid
from openpilot.common.vehicle_parked import car_is_unrecognized
from openpilot.selfdrive.hioniq import parked_update
from openpilot.selfdrive.hioniq.parked_update import APPLY_KEY, UpdateScreenLease, monotonic_ms, screen_params
from openpilot.selfdrive.hioniq.release_info import local_release
from openpilot.selfdrive.hioniq.channels import channel_name
from openpilot.selfdrive.hioniq import update_apply
from openpilot.selfdrive.hioniq.update_apply import ApplyState, Phase, Staged
from openpilot.selfdrive.hioniq.update_policy import AUTO, CHANNEL_BRANCHES, MANUAL, channel_branch
from openpilot.selfdrive.ui.ionpilot_update import (MODE_LABELS, PendingRequest, StagedCheck, UpdateView, channel_value,
                                                    check_blocker, effective_pick, follow_request, home_badge, installed_build_text, read_snapshot, ready_build,
                                                    shown_pick, signal_updater, update_view, write_request)
from openpilot.system.hardware import HARDWARE
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog
from openpilot.system.updated import updated as updater
from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import HANGUL_LINE_HEIGHT, HangulParamControl
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigMultiToggle
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FONT_SCALE, FontWeight, MousePos, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.ionpilot_lang import brand_name, read
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label
from openpilot.system.ui.widgets.scroller import NavScroller

REFRESH_S = 0.5  # updated and carrot web change these while the screen is open

WHITE = rl.Color(255, 255, 255, int(255 * 0.9))
GREY = rl.Color(0xAA, 0xAA, 0xAA, 255)
NOTE_GREY = rl.Color(200, 200, 200, 255)
UPDATE_DOT = rl.Color(83, 190, 255, 255)


def update_allowed() -> bool:
  return parked_update.update_allowed(ui_state.sm, ui_state.params)


def update_allowed_now() -> bool:
  # The staged Git and overlay checks can outlast the sample used to draw the button.
  ui_state.sm.update(0)
  return update_allowed()


staged_check = StagedCheck(updater.FINALIZED, install_dir=updater.BASEDIR)  # the launcher's install check on the staged build
DEVICE_TYPE = HARDWARE.get_device_type()


def pick_now() -> str | None:
  return effective_pick(ui_state.params, DEVICE_TYPE)


def ready_now(fresh: bool = False) -> Staged | None:
  """The staged build 재부팅해서 적용 installs (the card's S), from one sample of the pick. fresh: the launcher's check
  run again, never the cache (a tap that reboots)."""
  pick = pick_now()
  return ready_build(ui_state.params, staged_check.fresh(pick) if fresh else staged_check(pick), pick)


class ApplyController:
  """The one apply path: the settings card's 재부팅해서 적용, the prompt's 지금 업데이트 and its 나중에
  (update_apply's state machine). 「나중에」 lives as long as this UI process."""

  def __init__(self):
    self._state = ApplyState()

  @property
  def state(self) -> ApplyState:
    if self._state.applying and ui_state.params.get(APPLY_KEY) is None and not ui_state.params.get_bool("DoReboot"):
      self._state = replace(self._state, applying=False)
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
    ui_state.params.put(APPLY_KEY, {"time": monotonic_ms(), "branch": staged.branch, "commit": staged.commit})
    self._state = update_apply.confirm(self.state, staged, offroad=True)
    return True


apply_controller = ApplyController()


def current_view(pending: PendingRequest | None = None) -> UpdateView:
  release = local_release()
  pick = pick_now()
  # the staged build's own record, only while the launcher would install it: what 재부팅해서 적용 installs
  # one sample of the pick for the whole render: the card, the staged check and 받기's branch all use it
  record = staged_check(pick)
  staged = ready_build(ui_state.params, record, pick)
  view = update_view(read_snapshot(ui_state.params, record, DEVICE_TYPE, pick=pick),
                     release.version if release else ui_state.params.get("Version"), pending=pending, now=time.monotonic())
  return replace(view, pick=pick, staged_key=staged.key if staged is not None else None)


def current_badge() -> str | None:
  """The home screen's update mark (ionpilot_update.home_badge), from one sample of the pick, like the card."""
  pick = pick_now()
  return home_badge(read_snapshot(ui_state.params, staged_check(pick), DEVICE_TYPE, pick=pick))


def done_now() -> int:
  return read_snapshot(ui_state.params, None, DEVICE_TYPE).done


class _Poll:
  def __init__(self, period: float = REFRESH_S):
    self._period = period
    self._next = 0.0

  def due(self) -> bool:
    now = time.monotonic()
    if now < self._next:
      return False
    self._next = now + self._period
    return True


class _UpdateCard(Widget):
  """The headline (state), current → new version, and up to three note lines."""

  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width - 40, gui_app.height))
    self._view = current_view()
    self._installed_build = UnifiedLabel(installed_build_text(ui_state.params), font_size=19, text_color=GREY,
                                         wrap_text=False, scroll=True)
    self.rendered_build: tuple[tuple[str, str] | None, str] = (None, "")
    self._rendered_version = ""
    self._rendered_commit = ""
    self._rendered_notes: tuple[str, ...] = ()
    self._rendered_notes_complete = False
    self._status = UnifiedLabel("", font_size=22, font_weight=FontWeight.BOLD, text_color=WHITE, line_height=1.1)

  def refresh(self, view: UpdateView):
    self._view = view
    self._installed_build.set_text(installed_build_text(ui_state.params))

  def _update_state(self):
    status = self._view.status
    if self._view.summary == tr("New version available") and status.startswith(self._view.summary):
      status = self._view.summary
    self._status.set_text(status)

  def _version_font_size(self, width: float) -> int:
    font = gui_app.font(FontWeight.SEMI_BOLD)
    return next((size for size in (26, 22, 19) if measure_text_cached(font, self._view.versions, size).x <= width), 16)

  def _render(self, rect: rl.Rectangle):
    x, width = rect.x + 8, rect.width - 16
    unrecognized = car_is_unrecognized(ui_state.params)
    if unrecognized:
      gui_label(rl.Rectangle(x, rect.y + 10, width, 18), tr("No vehicle selected. Select your vehicle in the Hioniq app."), 16, rl.GOLD)
    title_top, title_height, title_size = (27, 21, 20) if unrecognized else (19, 32, 28)
    gui_label(rl.Rectangle(x, rect.y + title_top, width, title_height), tr("Version details"), title_size, WHITE,
              font_weight=FontWeight.BOLD)
    version_rect = rl.Rectangle(x, rect.y + 48, width, 29)
    version = gui_label(version_rect, self._view.versions, self._version_font_size(width), WHITE, font_weight=FontWeight.SEMI_BOLD,
                        alignment=TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.TOP)
    self._installed_build.render(rl.Rectangle(x, rect.y + 78, width, 23))
    commit_rect = rl.Rectangle(x, rect.y + 101, width, 24)
    commits = []
    if self._view.target_commit:
      commits.append(tr("Commit {}").format(self._view.target_commit))
    if self._view.newer_commit:
      commits.append(tr("Newer commit {}").format(self._view.newer_commit))
    if commits:
      gui_label(commit_rect, " | ".join(commits), 19, GREY, elide_right=False)
    self._status.render(rl.Rectangle(x, rect.y + (126 if commits else 106), width, 28))
    viewport = self._hit_rect
    rendered_notes = []
    for i, note in enumerate(self._view.notes):
      note_rect = rl.Rectangle(x, rect.y + 156 + i * 27, width, 27)
      displayed = gui_label(note_rect, tr("- {}").format(note), 22, NOTE_GREY, font_weight=FontWeight.MEDIUM,
                            alignment=TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.TOP, elide_right=True)
      if i < self._view.shown_staged_note_count:
        size = measure_text_cached(gui_app.font(FontWeight.MEDIUM), displayed, 22)
        if note_rect.y >= viewport.y and note_rect.y + size.y <= viewport.y + viewport.height:
          rendered_notes.append(displayed)

    visible = rl.get_collision_rec(version_rect, viewport)
    if not (self._view.shows_staged_build and self.enabled and self._touch_valid()
            and visible.width >= version_rect.width and visible.height >= version_rect.height):
      return
    commit = self._view.target_commit
    if commit:
      visible_commit = rl.get_collision_rec(commit_rect, viewport)
      if visible_commit.width < commit_rect.width or visible_commit.height < commit_rect.height:
        return
    key, reboot_version = self._view.staged_key, self._view.reboot_version
    previous_key, _ = self.rendered_build
    notes = tuple(rendered_notes)
    notes_complete = len(notes) == self._view.staged_note_count
    shared = min(len(notes), len(self._rendered_notes))
    # A warning can take a release-note row. Losing sight of that row is not a change to the build.
    notes_changed = (notes[:shared] != self._rendered_notes[:shared]
                     or (len(notes) > shared and self._rendered_notes_complete)
                     or (len(self._rendered_notes) > shared and notes_complete))
    if previous_key is None or key == previous_key or version != self._rendered_version or commit != self._rendered_commit or notes_changed:
      self.rendered_build = (key, reboot_version)
      self._rendered_commit = commit
      self._rendered_version, self._rendered_notes, self._rendered_notes_complete = version, notes, notes_complete

  def show_event(self):
    super().show_event()
    self.rendered_build = (None, "")
    self._rendered_commit = ""
    self._rendered_version, self._rendered_notes, self._rendered_notes_complete = "", (), False


class _HangulButton(BigButton):
  def __init__(self, text: str, value: str = "", icon=None, font_size: int | None = None):
    self._font_size = font_size
    super().__init__(text, value, icon)
    self._label.set_line_height(HANGUL_LINE_HEIGHT)

  def _get_label_font_size(self):
    return self._font_size or super()._get_label_font_size()

  def _width_hint(self) -> int:
    # keep the label clear of the top-right icon: with a value under it, the label moves up beside the icon
    icon = self._txt_icon.width + 10 if self._txt_icon else 0
    return int(self._rect.width - self.LABEL_HORIZONTAL_PADDING * 2 - icon)


class StagedUpdateButton(_HangulButton):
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


class _PrimaryUpdateButton(StagedUpdateButton):
  def __init__(self, card: _UpdateCard, action: Callable[[str, tuple[str, str] | None], None]):
    self._card = card
    self._rendered_key: tuple[str, str] | None = None
    self._rendered_text: tuple[str, ...] = ()
    self._input_key: tuple[str, str] | None = None
    self.action: str | None = None
    self._input_action: str | None = None
    self._pressed_action: str | None = None
    super().__init__(tr("check now"), self._actionable_key, self._activate, font_size=32,
                     icon=gui_app.texture("icons_mici/settings/device/update.png", 64, 75))
    self._action = action

  def _activate(self, key: tuple[str, str] | None):
    if self.action is not None and self.action == self._pressed_action == self._input_action and self.enabled:
      self._action(self.action, key)

  def _handle_mouse_press(self, mouse_pos: MousePos) -> None:
    self._pressed_action = self._input_action
    super()._handle_mouse_press(mouse_pos)

  def _actionable_key(self) -> tuple[str, str] | None:
    return self._input_key if self._input_key == self._card._view.staged_key else None

  def render(self, rect: rl.Rectangle | None = None) -> bool | int | None:
    # Widget.render draws before consuming queued touches. Use the previous frame's key until it returns.
    try:
      return super().render(rect)
    finally:
      self._input_key = self._rendered_key
      self._input_action = self.action

  def _render(self, _: rl.Rectangle):
    super()._render(_)
    text_label = self._sub_label if self.value else self._label
    label_rect, viewport = text_label.rect, self._hit_rect
    if not (self.action == "install" and self.enabled and self._touch_valid() and rl.check_collision_recs(label_rect, viewport)):
      return
    key = self._card._view.staged_key
    card_key, card_version = self._card.rendered_build
    text = text_label.rendered_lines
    if key != self._rendered_key and key != card_key:
      if self.value:
        # Version text is left-aligned with no padding. The rest of the label box can be offscreen.
        width = measure_text_cached(text_label._font, self.value, text_label.font_size, text_label._spacing_pixels).x
        if width > label_rect.width or label_rect.x < viewport.x or label_rect.x + width > viewport.x + viewport.width:
          return
      # The button alone cannot distinguish two different builds labeled with the same version.
      if (self._rendered_key is not None and text == self._rendered_text) or (card_key is not None and self.value == card_version):
        return
    self._rendered_key, self._rendered_text = key, text

  def show_event(self):
    super().show_event()
    self._input_key = self._rendered_key = None
    self._input_action = self._pressed_action = None
    self._rendered_text = ()


class UpdateModeToggle(BigMultiToggle):
  """Auto/manual as IonpilotUpdateMode 0/1. Any other stored value reads as the default (auto)."""

  def __init__(self):
    super().__init__(tr("update method"), [tr(label) for label in MODE_LABELS])
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._sub_label.set_font_size(26)  # 「자동으로 받아 두기」 in one line next to the pills
    self.refresh()

  def _get_label_font_size(self):
    return 32  # 「업데이트 방식」 in one line beside the pills

  def refresh(self):
    self.set_value(self._options[MANUAL if ui_state.params.get("IonpilotUpdateMode") == MANUAL else AUTO])

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    ui_state.params.put("IonpilotUpdateMode", self._options.index(self.value))


class NoAutoOnMeteredToggle(HangulParamControl):
  def __init__(self):
    super().__init__(tr("don't download automatically on mobile data (hotspot)"), "IonpilotNoAutoOnMetered")
    self.refresh()

  def _get_label_font_size(self):
    return 32  # the longest label here; the Korean text breaks into three lines at word boundaries

  def refresh(self):
    # unset until the manager writes the default: on
    self.set_checked(bool(self.params.get(self.param, return_default=True)))


class _ChannelPicker(NavScroller):
  """A tap writes UpdaterTargetBranch (allow-list only), asks updated to check, and goes back."""

  def __init__(self, current: str, on_pick):
    super().__init__()
    self._on_pick = on_pick
    self._buttons = {}
    for branch in CHANNEL_BRANCHES:
      button = _HangulButton(channel_name(branch), tr("current channel") if branch == current else "")
      button.set_click_callback(lambda branch=branch: self._pick(branch))
      self._buttons[branch] = button
    self._scroller.add_widgets(list(self._buttons.values()))

  def _pick(self, choice: str):
    branch = channel_branch(choice)
    if branch is None:
      return
    blocker = self._on_pick(branch)  # written now; why updated cannot check it opens once the picker is gone
    self.dismiss(lambda: blocker is not None and gui_app.push_widget(BigDialog("", blocker)))


class IonpilotUpdateLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._card = _UpdateCard()

    self._primary_btn = _PrimaryUpdateButton(self._card, self._activate)
    self._primary_btn.set_enabled(self._primary_enabled)

    self._mode_toggle = UpdateModeToggle()
    self._metered_toggle = NoAutoOnMeteredToggle()
    self._channel_btn = _HangulButton(tr("update channel"))
    self._channel_btn._sub_label.set_font_size(28)
    self._channel_btn.set_click_callback(self._open_channels)
    self._channel_btn.set_enabled(lambda: not apply_controller.state.applying)

    self._lease = UpdateScreenLease(screen_params())
    self._pending: PendingRequest | None = None
    self._poll = _Poll()
    self._apply_status = ""
    self._refresh_settings()
    self._show(self._card._view)
    self._scroller.add_widgets([self._card, self._primary_btn,
                                self._mode_toggle, self._metered_toggle, self._channel_btn])

  @staticmethod
  def _blocker() -> str | None:
    return check_blocker(ui_state.params.get_bool("DisableUpdates"), system_time_valid())

  def _send(self, kind: str, pick: str | None):
    # the request first, then the wake: updated reads what to do from the request, whenever the signal lands
    rid = write_request(ui_state.params, kind, pick)
    self._pending = PendingRequest(kind, time.monotonic(), id=rid)
    self._show(current_view(self._pending))
    signal_updater()

  def _request_status(self) -> str:
    return self._card._view.busy_status or apply_controller.status()

  def _request(self, kind: str):
    if self._request_status():
      return
    blocker = self._blocker()
    if blocker is not None:
      gui_app.push_widget(BigDialog("", blocker))
      return
    # the branch of the card on screen: a 받기 for it after another pick was adopted is only a check in updated
    self._send(kind, self._card._view.pick)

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
    """Adopt the choice unless a download is still busy, and return any blocker to show."""
    if self._pending is not None and self._pending.kind == "fetch":
      self._follow_pending()
      if self._pending is not None:
        status = current_view(self._pending).busy_status
        if status:
          return status
    # the stock slot, as the stock selector and carrot web write it; the manager and updated adopt it
    ui_state.params.put("UpdaterTargetBranch", branch)
    self._refresh_settings()  # the row shows the choice at once, not at the next poll
    blocker = self._blocker()
    if blocker is None:
      self._send("check", branch)  # so the card shows the new channel's version, then offers 받기
    else:
      self._show(current_view(self._pending))
    return blocker

  def _reboot(self, expected: tuple[str, str] | None):
    if not self._request_status():
      apply_controller.confirm(expected)
      self._show(current_view(self._pending))

  def _open_channels(self):
    gui_app.push_widget(_ChannelPicker(self._current_branch(), self._set_channel))

  @staticmethod
  def _current_branch() -> str:
    return shown_pick(ui_state.params, DEVICE_TYPE) or ""

  def _refresh_settings(self):
    self._mode_toggle.refresh()
    self._metered_toggle.refresh()
    self._channel_btn.set_value(channel_value(shown_pick(ui_state.params, DEVICE_TYPE)))

  def _update_state(self):
    self._lease.update(not self.is_dismissing, monotonic_ms())
    super()._update_state()
    if self._poll.due() or self._apply_status != apply_controller.status():
      self._follow_pending()
      self._show(current_view(self._pending))
      self._refresh_settings()

  def _follow_pending(self):
    params = ui_state.params
    if self._pending is not None:
      taken = params.get("IonpilotUpdateTaken")
      self._pending = follow_request(self._pending, params.get("UpdaterState") or "", done_now(), taken)

  def show_event(self):
    super().show_event()
    self._lease.update(True, monotonic_ms())
    self._follow_pending()  # a pass may have finished while the screen was away
    self._show(current_view(self._pending))
    self._refresh_settings()

  def hide_event(self):
    self._lease.update(False, monotonic_ms())
    super().hide_event()


class IonpilotUpdateBigButton(BigButton):
  """The installed version in device settings, with a dot when an update is detected."""

  def __init__(self):
    super().__init__(brand_name(read(ui_state.params)), "", gui_app.texture("icons_mici/settings/device/update.png", 64, 75))
    self._label.set_line_height(HANGUL_LINE_HEIGHT)
    self._sub_label.set_font_size(26)
    self._poll = _Poll(1.0)
    self._screen: IonpilotUpdateLayout | None = None
    self._has_update = False
    self.set_click_callback(self._open)
    self._refresh()

  def _get_label_font_size(self):
    return 34

  def _refresh(self):
    view = current_view()
    value = tr("Version {}").format(view.installed_version)
    if value != self.value:
      self.set_value(value)
    self._has_update = view.has_update

  def _draw_content(self, btn_y: float):
    super()._draw_content(btn_y)
    if self._has_update and self._sub_label.rendered_lines:
      label = self._sub_label
      rect = label.rect
      width = measure_text_cached(label._font, label.rendered_lines[-1], label.font_size, label._spacing_pixels).x
      x = min(rect.x + width + 13, rect.x + rect.width + 10)
      y = rect.y + rect.height - label.font_size * FONT_SCALE / 2
      rl.draw_circle(int(x), int(y), 5, UPDATE_DOT)

  def _update_state(self):
    super()._update_state()
    if self._poll.due():
      self._refresh()

  def _open(self):
    if self._screen is None:
      self._screen = IonpilotUpdateLayout()
    gui_app.push_widget(self._screen)
