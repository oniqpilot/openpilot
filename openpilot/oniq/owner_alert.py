"""Tells the owner at the start of a drive that his file could not be read (oniq/owner.py), so this comma behaves as a public one: driver
monitoring is on whatever the setting says. It only informs: no event, and it takes only a screen that asks the cluster for nothing."""
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import Alert, Priority

VisualAlert = car.CarControl.HUDControl.VisualAlert
SHOW_FRAMES = int(15. / DT_CTRL)
MIN_FRAMES = int(5. / DT_CTRL)  # shown at least this long, even when he engages at once

OWNER_LOST_ALERT = Alert("Owner Settings Not Read", "Driver Monitoring Is On",
                         log.SelfdriveState.AlertStatus.userPrompt, log.SelfdriveState.AlertSize.mid,
                         Priority.LOW, VisualAlert.none, log.SelfdriveState.AudibleAlert.prompt, .1)
OWNER_LOST_ALERT.alert_type = "oniqOwnerLost/permanent"


class OwnerAlert:
  def __init__(self, lost: bool):
    self.shown = 0
    self.done = not lost

  def update(self, enabled: bool, current: Alert) -> Alert:
    self.done |= self.shown >= (MIN_FRAMES if enabled else SHOW_FRAMES)
    if self.done or current.priority > Priority.LOW or current.visual_alert != VisualAlert.none:
      return current
    self.shown += 1
    return OWNER_LOST_ALERT
