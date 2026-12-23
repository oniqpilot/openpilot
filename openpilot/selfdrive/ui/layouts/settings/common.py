from openpilot.selfdrive.ui.ui_state import ui_state


def restart_needed_callback(_=None):
  # hardwared cycles the drive without checking engagement, so a restart never starts here while engaged
  if ui_state.engaged:
    return
  ui_state.params.put_bool("OnroadCycleRequested", True)
