"""Roadmap 0.2: the onroad alert texts selfdrived sends (selfdrived/events.py, static ones), listed for the catalog.

The comma four alert renderer translates an alert's text when it draws it; selfdrived itself stays untouched and English.
update_translations.py reads this file, so regenerating the catalog keeps these entries. events.py builds its table at
import and, on a comma four (device type "mici"), replaces some alerts with shorter texts; the list holds both tables'
texts, and tests/test_ko_catalog.py fails when either gains, loses or rewords a static text, so this list follows
upstream. Texts built at runtime from values (speeds, percentages, process names) stay English, except those fixed
for the cars we drive, listed in RUNTIME_EVENT_TEXTS below.
"""
import importlib.util
from types import ModuleType
from unittest import mock

from openpilot.system.ui.lib.multilang import tr_noop

EVENT_TEXTS = (
  tr_noop("AEB: Risk of Collision"),
  tr_noop("Adaptive Cruise Disabled"),
  tr_noop("Always keep hands on wheel and eyes on road"),
  tr_noop("BRAKE!"),
  tr_noop("Be ready to take over at any time"),
  tr_noop("Big Model Failed "),
  tr_noop("Big Model Loading"),
  tr_noop("Bookmark Saved"),
  tr_noop("CAN Bus Disconnected"),
  tr_noop("CAN Bus Disconnected: Check Connections"),
  tr_noop("CAN Bus Disconnected: Likely Faulty Cable"),
  tr_noop("Calibrating"),
  tr_noop("Calibration Invalid: Remount Device & Recalibrate"),
  tr_noop("Calibration in Progress"),
  tr_noop("Camera Frame Rate Low"),
  tr_noop("Camera Frame Rate Low: Reboot Your Device"),
  tr_noop("Camera Malfunction: Reboot Your Device"),
  tr_noop("Cancel Pressed"),
  tr_noop("Car Not Ready"),
  tr_noop("Car Unrecognized"),
  tr_noop("Changing Lanes"),
  tr_noop("Confirm Lane Change"),
  tr_noop("Contact comma.ai/support"),
  tr_noop("Controls Mismatch"),
  tr_noop("Cruise Canceled"),
  tr_noop("Cruise Fault: Restart the Car"),
  tr_noop("Cruise Fault: Restart the car to engage"),
  tr_noop("Cruise Is Off"),
  tr_noop("Cruise was on at startup"),
  tr_noop("DISENGAGE IMMEDIATELY"),
  tr_noop("Dashcam Mode"),
  tr_noop("Dashcam mode"),
  tr_noop("Dashcam mode for unsupported car"),
  tr_noop("Door Open"),
  tr_noop("Drive to Calibrate"),
  tr_noop("Driver Distracted"),
  tr_noop("Driver Unresponsive"),
  tr_noop("Driving Model Lagging"),
  tr_noop("Electronic Stability Control Active"),
  tr_noop("Electronic Stability Control Disabled"),
  tr_noop("Emergency Braking: Risk of Collision"),
  tr_noop("Ensure road ahead is clear"),
  tr_noop("Excessive Actuation"),
  tr_noop("Fan Malfunction"),
  tr_noop("Gear not D"),
  tr_noop("Harness Relay Malfunction"),
  tr_noop("Invalid LKAS setting"),
  tr_noop("Joystick Mode"),
  tr_noop("LKAS Fault: Restart the Car"),
  tr_noop("LKAS Fault: Restart the car to engage"),
  tr_noop("Lane Departure Detected"),
  tr_noop("Lateral Maneuver Mode"),
  tr_noop("Longitudinal Maneuver Mode"),
  tr_noop("Low Communication Rate Between Processes"),
  tr_noop("Low Memory: Reboot Your Device"),
  tr_noop("Model uncertain at this speed"),
  tr_noop("Out of Storage"),
  tr_noop("PAY ATTENTION"),
  tr_noop("Parking Brake Engaged"),
  tr_noop("Pay Attention"),
  tr_noop("Pedal Pressed"),
  tr_noop("Press Resume"),
  tr_noop("Press Resume to Exit Brake Hold"),
  tr_noop("Press Resume to Exit Standstill"),
  tr_noop("Press Set to Engage"),
  tr_noop("Radar Error: Restart the Car"),
  tr_noop("Radar Temporarily Unavailable"),
  tr_noop("Reboot your Device"),
  tr_noop("Release Brake to Engage"),
  tr_noop("Remount Detected: Recalibrating"),
  tr_noop("Restart the car to retry,\nsmall model is still available"),
  tr_noop("Resume Driving Manually"),
  tr_noop("Reverse"),
  tr_noop("Reverse\nGear"),
  tr_noop("Reverse Gear"),
  tr_noop("Risk of Collision"),
  tr_noop("Seatbelt Unlatched"),
  tr_noop("Security Key Not Available"),
  tr_noop("Selfdrive Process Lagging: Reboot Your Device"),
  tr_noop("Sensor Data Invalid"),
  tr_noop("Sleep Detected"),
  tr_noop("Slow down to engage"),
  tr_noop("Speed Too High"),
  tr_noop("Speed too low"),
  tr_noop("Steer Left"),
  tr_noop("Steer Left to Start Lane Change Once Safe"),
  tr_noop("Steer Right"),
  tr_noop("Steer Right to Start Lane Change Once Safe"),
  tr_noop("Steering Assist Temporarily Unavailable"),
  tr_noop("Steering Pressed"),
  tr_noop("Steering Temporarily Unavailable"),
  tr_noop("Stock AEB: Risk of Collision"),
  tr_noop("Stock LKAS: Lane Departure Detected"),
  tr_noop("System Initializing"),
  tr_noop("System Overheated"),
  tr_noop("TAKE CONTROL"),
  tr_noop("TAKE CONTROL IMMEDIATELY"),
  tr_noop("Take Control"),
  tr_noop("Touch Steering Wheel"),
  tr_noop("Touch Steering Wheel: No Face Detected"),
  tr_noop("Turn Exceeds Steering Limit"),
  tr_noop("Unknown Vehicle Variant"),
  tr_noop("Vehicle Sensors Calibrating"),
  tr_noop("Vehicle Sensors Invalid"),
  tr_noop("Vehicle Steering Time Limit"),
  tr_noop("locationd Temporary Error"),
  tr_noop("openpilot Canceled"),
  tr_noop("openpilot Unavailable"),
  tr_noop("pair to connect\nto view"),
  tr_noop("take control"),
  tr_noop("turn exceeds limit"),
)

# oniq/steer_alert.py's own alerts, which are in none of events.py's tables (tests/test_steer_alert.py keeps the two the same)
STEER_ALERT_TEXTS = (
  tr_noop("Steer Now"),
  tr_noop("Steering Assist Stopped"),
)
# what events.py lane_change_blocked_alert can say (oniq/lanechange/tests/test_wait.py keeps the two the same)
LANE_WAIT_TEXTS = (
  tr_noop("Next Lane Not Clear"),
  tr_noop("Signal Again to Go"),
  tr_noop("Waiting for a Gap"),
)
HOLD_LANE_TEXTS = (
  tr_noop("Hold Your Lane"),
  tr_noop("Next Lane Not Clear"),
)

REFUSED_TEXTS = (
  tr_noop("Blue Line, No Lane Change"),
  tr_noop("No Lane on the Left"),
  tr_noop("No Lane on the Right"),
)

START_HOLD_TEXTS = (
  tr_noop("Press RES or the Accelerator"),
  tr_noop("Press the Accelerator to Go"),
)

# oniq/lead_depart.py's own alert, likewise (tests/test_lead_depart.py)
LEAD_DEPART_ALERT_TEXTS = (
  tr_noop("Lead Car Departed"),
)

# oniq/owner_alert.py's own alert, likewise (tests/test_owner.py)
OWNER_ALERT_TEXTS = (
  tr_noop("Owner Settings Not Read"),
  tr_noop("Driver Monitoring Is On"),
)

# Texts selfdrived builds at runtime but that are fixed for the cars we drive, each with an exact catalog key. None now:
# belowSteerSpeed (events.py below_steer_speed_alert formats CP.minSteerSpeed) was the Ioniq 9's "12 km/h" / "7 mph";
# since 2026-12-19 the Ioniq 9 has no minSteerSpeed (it steers down to 0.3 m/s, as stock v1.0) and its CarState never
# raises lowSpeedAlert, so the alert never fires. tests/test_ko_catalog.py (test_runtime_alert_texts_follow_the_car)
# fails if the car gets a minSteerSpeed again, so its texts come back here with Korean.
RUNTIME_EVENT_TEXTS: tuple[str, ...] = ()


def events_on(device_type: str) -> ModuleType:
  """selfdrived's events module as built on a device type: a fresh copy, so the table the process uses is untouched."""
  from openpilot.common.hardware import HARDWARE
  spec = importlib.util.find_spec("openpilot.selfdrive.selfdrived.events")
  assert spec is not None and spec.loader is not None
  module = importlib.util.module_from_spec(spec)
  with mock.patch.object(HARDWARE, "get_device_type", return_value=device_type):
    spec.loader.exec_module(module)
  return module


DEVICE_TYPES = ("pc", "mici")  # every other device builds the same table as a PC


def runtime_alerts(events: ModuleType) -> list[tuple[str, bool, object]]:
  """The alerts RUNTIME_EVENT_TEXTS stands for, built by selfdrived's own function (events: a module from events_on) from
  the Ioniq 9's real CarParams, metric and imperial: [(alert_type, metric, Alert)]. None while it has no minSteerSpeed."""
  from opendbc.car import gen_empty_fingerprint
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR
  CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, gen_empty_fingerprint(), [], alpha_long=False, is_release=False, docs=False)
  if CP.minSteerSpeed <= 0.:
    return []
  return [("belowSteerSpeed/warning", metric, events.below_steer_speed_alert(CP, None, None, metric, 0, None))
          for metric in (True, False)]
