#!/usr/bin/env python3
import gc

from openpilot.system.hardware import HARDWARE, TICI
from openpilot.common.realtime import set_core_affinity
from openpilot.common.display_scheduling import DisplayScheduler
from openpilot.selfdrive.hioniq.parked_update import SCREEN_KEY, screen_params
from openpilot.selfdrive.ui.carrot_ui_sched import ensure_ui_sched_other
from openpilot.system.ui.lib.application import gui_app
from openpilot.selfdrive.ui.layouts.main import MainLayout
from openpilot.selfdrive.ui.mici.layouts.main import MiciMainLayout
from openpilot.selfdrive.remote_debug.config import setup_authority
from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import RemoteDebugStopOverlay
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.impact_dashcam import ImpactDashcamPrompt
from openpilot.selfdrive.ui.ionpilot_language import LanguageWatcher
from openpilot.system.ui.lib import ionpilot_lang
from openpilot.system.ui.lib.multilang import multilang

BIG_UI = gui_app.big_ui()


def main():
  ui_state.params.put_bool("IsDriverViewEnabled", False)
  screen_params().remove(SCREEN_KEY)
  # C3/C3X can use core7 as well as little cores and core6.
  # C4 retains core6; all onroad UI workers remain SCHED_OTHER/nice19.
  c3 = TICI and HARDWARE.get_device_type() in ('tici', 'tizi')
  scheduler = DisplayScheduler(6, enabled=TICI, include_little=c3, extra_onroad_cores=(7,) if c3 else ())
  # GC는 계속 끈다 — 기존 config_realtime_process가 하던 GC pause(프레임
  # 히치) 방지는 유지해야 한다.
  gc.disable()
  # Offroad power-save offlines cores4..7; bootstrap on always-online core0.
  set_core_affinity([0])
  # SCHED_OTHER 계약 명시 적용 + readback 검증 (실패는 fail-stop)
  ensure_ui_sched_other()
  scheduler.update(False, force=True)

  # A restarted UI can inherit the manager's already-imported translator.
  multilang.change_language(ionpilot_lang.read(ui_state.params), persist=False)
  language_watcher = LanguageWatcher(ui_state.params, multilang.language)

  gui_app.init_window("UI")
  remote_debug = None
  if BIG_UI:
    MainLayout()
  else:
    if setup_authority():
      remote_debug = RemoteDebugStopOverlay()
      gui_app.add_nav_stack_tick(remote_debug.tick)
    MiciMainLayout()
  impact_prompt = ImpactDashcamPrompt()

  for rendered in gui_app.render():
    ui_state.update()
    scheduler.update(ui_state.started)
    if language_watcher.changed(offroad=ui_state.is_offroad()):
      gui_app.request_close()  # the manager restarts the UI in the language the phone wizard or carrot web chose
    if rendered:
      if remote_debug is not None:
        remote_debug.render()
      impact_prompt.render()


if __name__ == "__main__":
  main()
