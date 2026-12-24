"""Tells the driver to steer: when the car isn't getting openpilot's steering (opendbc hyundai steer_watch.py, sent by card as
oniqSteering), or when a started lane change was withdrawn (oniqLaneGate.holdLane from modeld). Also says that a blue line or
a missing lane keeps a lane change from starting (oniqLaneGate), and what ends the hold after a start by button (oniqStart).
It only warns: it is no event, so openpilot's state machine never sees it, and it replaces only an alert that asks the cluster for
nothing (VisualAlert.none, as its own), because the cluster and LFAHDA copies on CAN depend on that."""
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import Alert, EmptyAlert, Priority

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


def _refused(text: str, name: str) -> Alert:
  alert = Alert(text, "", log.SelfdriveState.AlertStatus.userPrompt, log.SelfdriveState.AlertSize.small,
                Priority.LOW, VisualAlert.none, log.SelfdriveState.AudibleAlert.prompt, .1)
  alert.alert_type = f"{name}/warning"
  return alert


def _start_hold(text: str, name: str) -> Alert:
  alert = Alert(text, "", log.SelfdriveState.AlertStatus.normal, log.SelfdriveState.AlertSize.small,
                Priority.LOWEST, VisualAlert.none, log.SelfdriveState.AudibleAlert.none, DT_CTRL)
  alert.alert_type = f"{name}/permanent"
  return alert


START_HOLD_ALERT = _start_hold("Press RES or the Accelerator", "oniqStartHold")
START_HOLD_PEDAL_ALERT = _start_hold("Press the Accelerator to Go", "oniqStartHoldPedal")  # RES would be refused
BLUE_LINE_ALERT = _refused("Blue Line, No Lane Change", "oniqBlueLine")
NO_LEFT_LANE_ALERT = _refused("No Lane on the Left", "oniqNoLeftLane")
NO_RIGHT_LANE_ALERT = _refused("No Lane on the Right", "oniqNoRightLane")


def refused_alert(gate, current: Alert) -> Alert:
  """Why a lane change does not start, in place of the alert that asks the driver to steer into the next lane and of no other:
  "Next Lane Not Clear" stays, whatever sees or remembers something there. Nothing while a push would not start the change."""
  if not current.alert_type.startswith("preLaneChange"):
    return current
  if gate.noLeftLane or gate.noRightLane:
    return NO_LEFT_LANE_ALERT if gate.noLeftLane else NO_RIGHT_LANE_ALERT
  if gate.blueLine:
    return BLUE_LINE_ALERT
  return EmptyAlert if gate.pushIgnored else current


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
