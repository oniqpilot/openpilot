"""Tells the driver to steer: when the car isn't getting openpilot's steering (opendbc hyundai steer_watch.py, sent by card as
oniqSteering), or when a started lane change was withdrawn (oniqLaneGate.holdLane from modeld). Also says that a blue line keeps
a lane change from starting (oniqLaneGate.blueLine). It only warns: it is no event, so openpilot's state machine never sees it,
and it replaces only an alert that asks the cluster for nothing (VisualAlert.none, as its own), because the cluster and LFAHDA
copies on CAN depend on that."""
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import Alert, Priority

VisualAlert = car.CarControl.HUDControl.VisualAlert
SHOW_FRAMES = int(1. / DT_CTRL)  # after the last frame that asked for it

STEER_ALERT = Alert("Steer Now", "Steering Assist Stopped",
                    log.SelfdriveState.AlertStatus.userPrompt, log.SelfdriveState.AlertSize.mid,
                    Priority.LOW, VisualAlert.none, log.SelfdriveState.AudibleAlert.promptRepeat, SHOW_FRAMES * DT_CTRL)
STEER_ALERT.alert_type = "oniqSteeringLost/warning"
HOLD_LANE_ALERT = Alert("Hold Your Lane", "Next Lane Not Clear",
                        log.SelfdriveState.AlertStatus.userPrompt, log.SelfdriveState.AlertSize.mid,
                        Priority.LOW, VisualAlert.none, log.SelfdriveState.AudibleAlert.promptRepeat, SHOW_FRAMES * DT_CTRL)
HOLD_LANE_ALERT.alert_type = "oniqHoldLane/warning"
BLUE_LINE_ALERT = Alert("Blue Line, No Lane Change", "",
                        log.SelfdriveState.AlertStatus.userPrompt, log.SelfdriveState.AlertSize.small,
                        Priority.LOW, VisualAlert.none, log.SelfdriveState.AudibleAlert.prompt, .1)
BLUE_LINE_ALERT.alert_type = "oniqBlueLine/warning"


def blue_line_alert(blue_line: bool, current: Alert) -> Alert:
  """In place of the alert that asks the driver to steer into the next lane, and of no other."""
  return BLUE_LINE_ALERT if blue_line and current.alert_type.startswith("preLaneChange") else current


class SteerAlert:
  def __init__(self, alert: Alert = STEER_ALERT):
    self.alert = alert
    self.frames_left = 0

  def update(self, lost: bool, enabled: bool, current: Alert) -> Alert:
    """The alert to show: ours, or the current one while it matters more or already changes what the cluster gets."""
    self.frames_left = 0 if not enabled else SHOW_FRAMES if lost else max(self.frames_left - 1, 0)
    if self.frames_left > 0 and current.priority <= Priority.LOW and current.visual_alert == VisualAlert.none:
      return self.alert
    return current
