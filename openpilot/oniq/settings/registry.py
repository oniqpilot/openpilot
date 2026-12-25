"""Every setting on the comma screens, once: its text, its values, when it is shown and when it may change.

The comma pages (ui.py) and the hioniq app (selfdrive/hioniq/settings_hub.py) both read this table. A new setting needs an
entry here and its Korean text in app_ko.po; the app needs no change. A phone may change what the comma may, under the same
rule (user decision 2026-12-23), except the app's own link (HioniqFrame). Changes come over the encrypted link only
(selfdrive/hioniq/link_identity.py): ADB and SSH open a way into the device.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from openpilot.common.constants import CV
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, MAX_OFFSET_KPH, MIN_OFFSET_KPH, OFFSET_PARAM, supports_road_speed_limit
from openpilot.selfdrive.car.cruise import V_CRUISE_INITIAL, V_CRUISE_MAX
from openpilot.system.ui.lib.multilang import tr_noop

NOW, NEXT_DRIVE = "", tr_noop("Applies from the next drive.")
NEXT_IGNITION = tr_noop("Applies after the car is turned off and on.")
NEXT_CHECK = tr_noop("Applies from the next update check.")

CAR_OFF = tr_noop("Can be changed with the car off.")
IN_PARK = tr_noop("Can be changed in Park.")
DISENGAGE = tr_noop("Disengage openpilot to change this.")
LOCKED = tr_noop("Locked on this device.")
ON_COMMA = tr_noop("Can be changed only on the comma.")
BRIDGE_OFF = tr_noop("Hioniq bridge is off")
FOLLOW_OFF = tr_noop("Follow road speed limit is off.")
NOT_AVAILABLE = tr_noop("Not available on this car.")
BAD_VALUE = tr_noop("This value cannot be used.")
STALE = tr_noop("The setting had already changed. Now showing the current value.")
NOT_SAVED = tr_noop("Could not be saved.")

IONIQ_9 = "HYUNDAI_IONIQ_9"
Value = bool | int | str


class Context(Protocol):
  """What the rules look at. The comma UI fills it from ui_state, the bridge from params."""
  offroad: bool
  parked: bool  # the car is on, in P and still, openpilot off (oniq/update/vehicle.py parked_disengaged)
  engaged: bool
  CP: Any  # CarParams, None before the first drive
  has_long: bool
  release: bool
  full_prime: bool

  def flag(self, key: str) -> bool: ...


def always(_ctx: Context) -> bool:
  return True


def free(_ctx: Context) -> str | None:
  return None


def has_long(ctx: Context) -> bool:
  return ctx.has_long


def ioniq_9(ctx: Context) -> bool:
  return ctx.CP is not None and ctx.CP.carFingerprint == IONIQ_9


def ioniq_9_long(ctx: Context) -> bool:
  return ioniq_9(ctx) and ctx.has_long


def road_limit(ctx: Context) -> bool:
  return ctx.CP is not None and supports_road_speed_limit(ctx.CP)


def own_sim(ctx: Context) -> bool:
  return not ctx.full_prime


def not_release(ctx: Context) -> bool:
  return not ctx.release


def car_off(ctx: Context) -> str | None:
  return None if ctx.offroad else CAR_OFF


def in_park(ctx: Context) -> str | None:
  """With the car off or in P. The comma loses its power with the ignition in this car, so the car off alone would mean never.

  Only for settings nothing takes over within the same ignition, or whose change at once does not touch driving."""
  return None if ctx.offroad or (ctx.parked and not ctx.engaged) else IN_PARK


def disengaged(ctx: Context) -> str | None:
  return DISENGAGE if ctx.engaged else None


def unlocked(lock: str, rule: Callable[[Context], str | None] = free) -> Callable[[Context], str | None]:
  return lambda ctx: LOCKED if ctx.flag(lock) else rule(ctx)


def car_off_known_car(ctx: Context) -> str | None:
  return car_off(ctx) or (NOT_AVAILABLE if ctx.CP is None else None)


@dataclass(frozen=True)
class Setting:
  key: str
  section: str
  title: str
  description: str = ""
  kind: str = "bool"  # bool, choice, text
  options: Callable[[Context], list[tuple[int | bool, str]]] | None = None  # choice: (stored value, label), in order
  visible: Callable[[Context], bool] = always
  blocked: Callable[[Context], str | None] = free  # why it may not change now, None when it may
  applies: str = NOW
  restart: bool = False  # a change also restarts a running drive
  clears: tuple[str, ...] = ()  # bool params set to off with every change
  phone_description: str = ""  # instead of description, where that talks about the comma's screen
  confirm: str = ""  # the app asks this before turning it on
  comma_only: str = ""  # why a phone may only look at it

  def phone_blocked(self, ctx: Context) -> str | None:
    return self.comma_only or self.blocked(ctx)


def cruise_options(ctx: Context) -> list[tuple[int | bool, str]]:
  """The comma's 5-unit steps in the display unit, stored in km/h (ui/layouts/settings/initial_cruise_speed.py)."""
  metric = ctx.flag("IsMetric")
  conversion = 1 if metric else CV.KPH_TO_MPH
  unit = "km/h" if metric else "mph"
  return [(round(v / conversion), f"{v} {unit}") for v in range(round(V_CRUISE_INITIAL * conversion), round(V_CRUISE_MAX * conversion) + 1, 5)]


def offset_options(_ctx: Context) -> list[tuple[int | bool, str]]:
  return [(v, offset_label(v)) for v in range(MIN_OFFSET_KPH, MAX_OFFSET_KPH + 1, 5)]


def offset_label(value: int) -> str:
  return (f"{value:+d}".replace("-", "−") if value else "0") + " km/h"


def fixed(*options: tuple[int | bool, str]) -> Callable[[Context], list[tuple[int | bool, str]]]:
  return lambda _ctx: list(options)


DRIVING, NETWORK, HIONIQ = tr_noop("driving"), tr_noop("network"), tr_noop("Connect Hioniq")
DEVICE, SOFTWARE, DEVELOPER = tr_noop("device"), tr_noop("software"), tr_noop("developer")

# In the order of the comma's pages.
SETTINGS: tuple[Setting, ...] = (
  Setting("LongitudinalPersonality", DRIVING, tr_noop("driving personality"),
          tr_noop("Standard is recommended.\n"  # noqa: ISC002
                  "Aggressive follows closer, with firmer gas and braking.\n"  # noqa: ISC002
                  "Relaxed follows at the same distance as Standard, with gentler acceleration.\n"  # noqa: ISC002
                  "Use the steering wheel distance button on supported cars."),
          kind="choice", options=fixed((0, tr_noop("aggressive")), (1, tr_noop("standard")), (2, tr_noop("relaxed"))),
          visible=lambda ctx: ctx.CP is None or ctx.has_long),
  Setting("InitialCruiseSpeedKph", DRIVING, tr_noop("initial max speed"),
          tr_noop("Max speed when engaging openpilot.\n"  # noqa: ISC002
                  "If you are already driving faster, your current speed is used.\n"  # noqa: ISC002
                  "Resume restores the previous max speed."),
          kind="choice", options=cruise_options, visible=lambda ctx: ctx.CP is not None and ctx.has_long and not ctx.CP.pcmCruise),
  Setting("AlwaysOnDM", DRIVING, tr_noop("Driver Monitoring Alerts"),
          tr_noop("Turn on distraction and unresponsiveness alerts whether or not openpilot is engaged. "  # noqa: ISC002
                  "Turning this off also disables driver-monitoring slowdown and disengagement."),
          blocked=unlocked("AlwaysOnDMLock")),
  Setting("IsLdwEnabled", DRIVING, tr_noop("lane departure warnings"),
          tr_noop("Warn when you drift across a detected lane line.\n"  # noqa: ISC002
                  "Only above 31 mph (50 km/h), with no turn signal.")),
  Setting("OniqHudExtras", DRIVING, tr_noop("driving screen extras"),
          tr_noop("Show the clock, the gap to the car ahead and blind-spot warnings on the driving screen.\n"  # noqa: ISC002
                  "Display only. Does not change how the car drives.")),
  Setting("OniqNextTurn", DRIVING, tr_noop("next turn display"),
          tr_noop("Show the next left or right turn and the distance to it "  # noqa: ISC002
                  "on the driving screen while the stock navigation guides you.\n"  # noqa: ISC002
                  "Display only. Does not change how the car drives. The distance can differ from the navigation by about 20 m. "  # noqa: ISC002
                  "Slight turns, U-turns and highway exits are not shown.\n"  # noqa: ISC002
                  "Needs speed camera slowdown to be on."),
          visible=ioniq_9_long),
  Setting("OniqSignalShadow", DRIVING, tr_noop("traffic light observation"),
          tr_noop("Show observed red lights and record experimental stop decisions. "  # noqa: ISC002
                  "Does not control braking. Applies after the car is turned off and on."),
          blocked=in_park, applies=NEXT_IGNITION),
  Setting("OniqLightNotice", DRIVING, tr_noop("traffic light notice (experimental)"),
          tr_noop("Standing first in line, shows and says the light the camera sees: green for straight on, left arrow, and red again after that. "  # noqa: ISC002
                  "It does not start the car and never touches the gas or the brake.\n"  # noqa: ISC002
                  "It can be wrong, does not know your lane and does not see people. Always check the light and the crossing yourself. "  # noqa: ISC002
                  "The notice may come after you have already driven off. If the car moves and stops again, it starts over and may not tell the red. "  # noqa: ISC002
                  "The voice is machine-made.\n"  # noqa: ISC002
                  "Applies after the car is turned off and on."),
          blocked=in_park, applies=NEXT_IGNITION),
  Setting("OniqPersonShadow", DRIVING, tr_noop("pedestrian slowdown record"),
          tr_noop("Record where the car would have slowed gently for people. "  # noqa: ISC002
                  "Records only. Does not slow the car. Applies after the car is turned off and on."),
          blocked=in_park, applies=NEXT_IGNITION),
  Setting("OniqClusterCars", DRIVING, tr_noop("cluster car icons"),
          tr_noop("Show vehicles ahead and beside you as car icons on the instrument cluster."  # noqa: ISC002
                  " Applies from the next drive."),
          visible=ioniq_9, applies=NEXT_DRIVE),
  Setting("OniqLeadSmooth", DRIVING, tr_noop("steady lead display"),
          tr_noop("Keep the car ahead from blinking on the instrument cluster. "  # noqa: ISC002
                  "Works with cluster car icons on. Applies after the car is turned off and on."),
          visible=ioniq_9, blocked=in_park, applies=NEXT_IGNITION),
  Setting("OniqLaneChangeIcon", DRIVING, tr_noop("cluster lane change icon"),
          tr_noop("Show the lane change icons on the instrument cluster. "  # noqa: ISC002
                  "Green while openpilot is steering, gray on the side with a car in the blind spot, off while stopped. "  # noqa: ISC002
                  "Green does not mean that the next lane is clear. Always check the lane yourself. "  # noqa: ISC002
                  "On by default. Changes apply after the car is turned off and on."),
          visible=ioniq_9, blocked=in_park, applies=NEXT_IGNITION),
  Setting("OniqCornerRadarActivate", DRIVING, tr_noop("corner radar activation"),
          tr_noop("Request stock corner radar display data. Applies after the car is turned off and on. "  # noqa: ISC002
                  "Turn off if the stock HDA display, navigation or warning lights change unexpectedly."),
          visible=ioniq_9, blocked=in_park, applies=NEXT_IGNITION),
  Setting("StandstillSteerTest", DRIVING, tr_noop("standstill steering test"),
          tr_noop("Turns the steering wheel by itself, step by step up to 175 degrees each way, while the car stands still.\n"  # noqa: ISC002
                  "Only in an empty flat lot with nobody near. Hold the brake, press SET, then use one turn signal. Release the brake to stop.\n"  # noqa: ISC002
                  "While this is on, openpilot does not drive. It turns off with the car."),
          visible=ioniq_9_long, blocked=disengaged),
  Setting("SmoothStop", DRIVING, tr_noop("smooth stop"),
          tr_noop("With openpilot longitudinal, brake lightly in the last moment of a stop "  # noqa: ISC002
                  "and hold firmly only after the car has stopped.\n"  # noqa: ISC002
                  "A change in that last moment applies from the next stop. Not an emergency braking function."),
          visible=has_long),
  Setting(FOLLOW_PARAM, DRIVING, tr_noop("follow road speed limit"),
          tr_noop("Swipe sideways to adjust the posted road limit by up to 30 km/h. "  # noqa: ISC002
                  "Cruise stays at or below your set speed.\n"  # noqa: ISC002
                  "Turning this off can speed the car up to your set speed right away. Camera slowdown has its own setting."),
          phone_description=tr_noop("Follow the posted road limit plus the allowance below. Cruise stays at or below your set speed.\n"  # noqa: ISC002
                                    "Turning this off can speed the car up to your set speed right away. Camera slowdown has its own setting."),
          visible=road_limit),
  Setting(OFFSET_PARAM, DRIVING, tr_noop("road speed allowance"), kind="choice", options=offset_options, visible=road_limit,
          phone_description=tr_noop("Raising this while driving can speed the car up right away, but never above your set speed."),
          blocked=lambda ctx: None if ctx.flag(FOLLOW_PARAM) else FOLLOW_OFF),
  Setting("SpeedCameraSlowdown", DRIVING, tr_noop("speed camera slowdown"),
          tr_noop("With openpilot longitudinal, slow down gently for speed cameras reported by the stock navigation.\n"  # noqa: ISC002
                  "Keep watching the road and control speed when needed."),
          visible=has_long),
  Setting("OniqGarageSpeed", DRIVING, tr_noop("slower in car parks"),
          tr_noop("With openpilot longitudinal, drive at most 20 km/h in an underground car park, and slow to about 12 km/h by "  # noqa: ISC002
                  "the foot of a down ramp.\n"  # noqa: ISC002
                  "Never faster than openpilot would drive. It starts after you come down a ramp. "  # noqa: ISC002
                  "A flat way in, or a start inside, is not recognised until the next down ramp.\n"  # noqa: ISC002
                  "It does not see people or pillars. Watch the road yourself. The accelerator overrides it."),
          visible=ioniq_9_long),
  Setting("OniqAlleySpeed", DRIVING, tr_noop("slower in alleys"),
          tr_noop("With openpilot longitudinal, drive at most 20 km/h in narrow alleys and on steep car park ramps, and speed up gently there.\n"  # noqa: ISC002
                  "Never faster than openpilot would drive. It starts about 15 m into the alley, from how narrow the camera sees the way. "  # noqa: ISC002
                  "It can miss an alley, or take a narrow one-lane road for one.\n"  # noqa: ISC002
                  "It does not see people or cars coming out of a side street. Watch the road yourself. "  # noqa: ISC002
                  "Pressing the accelerator above 24 km/h turns it off until the end of the alley."),
          visible=ioniq_9_long),
  Setting("OniqLaneCenterBias", DRIVING, tr_noop("lane centring"),
          tr_noop("Slowly nudge the car toward the middle of the lane, up to about 20 cm.\n"  # noqa: ISC002
                  "Pauses in curves, while signalling or changing lanes, near a line and when you steer.")),
  Setting("OniqSteerSmooth", DRIVING, tr_noop("smoother steering"),
          tr_noop("Take the small back-and-forth jumps out of the steering request, so the wheel shakes less in turns.\n"  # noqa: ISC002
                  "Steering follows about 0.1 seconds later."),
          visible=ioniq_9),
  Setting("OniqSteadyHand", DRIVING, tr_noop("keep steering when the wheel shakes"),
          tr_noop("Tell the wheel's own shaking from your hand, so openpilot does not let go in the middle of a turn.\n"  # noqa: ISC002
                  "It still gives way when you push the wheel one way."),
          visible=ioniq_9),
  Setting("LaneChangeLeverOnly", DRIVING, tr_noop("lane change by turn signal"),
          tr_noop("Turn on the signal and openpilot changes lanes once that side is clear, "  # noqa: ISC002
                  "with no steering nudge.\nMinimum speed is 20 km/h by default. Steer the other way, "  # noqa: ISC002
                  "release a held lever or tap the other side to cancel.")),
  Setting("OniqLaneChangeLamp", DRIVING, tr_noop("keep turn signal on"),
          tr_noop("Keeps the turn signal flashing until openpilot's lane change is done.\n"  # noqa: ISC002
                  "Your own lever always wins. Applies from the next drive."),
          blocked=disengaged, applies=NEXT_DRIVE, restart=True),
  Setting("OniqLaneChangeWait", DRIVING, tr_noop("wait for a gap to change lanes"),
          tr_noop("Experimental. If the next lane is not clear when you signal, keep the signal on, "  # noqa: ISC002
                  "slow down slightly and change lanes once the lane stays clear. "  # noqa: ISC002
                  "It goes by itself only between 30 and 70 km/h; otherwise signal again.\n"  # noqa: ISC002
                  "It waits up to 10 seconds. If it has not changed lanes by then, the request ends: signal again.\n"  # noqa: ISC002
                  "If only the blind-spot light was on, it changes by itself only when that light goes out early.\n"  # noqa: ISC002
                  "Tap the other side, brake or steer the other way to cancel.\n"  # noqa: ISC002
                  "The car cannot see what is behind you. Check behind you.\n"  # noqa: ISC002
                  "Needs lane change by turn signal and keep turn signal on. Applies from the next drive."),
          applies=NEXT_DRIVE),
  Setting("EarlyLeadDecel", DRIVING, tr_noop("early slowdown for the car ahead"),
          tr_noop("With openpilot longitudinal, when the radar sees a slower or stopped car ahead, "  # noqa: ISC002
                  "start slowing down gently earlier instead of braking harder later.\n"  # noqa: ISC002
                  "Never brakes less than openpilot would."),
          visible=has_long),
  Setting("CloserLeadStop", DRIVING, tr_noop("shorter stop gap behind a car"),
          tr_noop("Reduce the target gap by up to 1.5 m when approaching a stopped car detected by radar. "  # noqa: ISC002
                  "Actual distance may vary. Turned off while adjusting a stop, it finishes that stop first."),
          visible=has_long),
  Setting("SmoothModelStop", DRIVING, tr_noop("smooth stop with no car ahead"),
          tr_noop("With openpilot longitudinal, when openpilot plans a stop with no car ahead "  # noqa: ISC002
                  "(e.g. first at a red light), adjust braking near the stop. "  # noqa: ISC002
                  "The stopping position may change.\n"  # noqa: ISC002
                  "Turned off while adjusting a stop, it finishes that stop first. This adjustment stops when a lead is detected."),
          visible=has_long),
  Setting("OniqRampBoostGate", DRIVING, tr_noop("gentler on steep ramps"),
          tr_noop("With openpilot longitudinal, drop the extra acceleration on steep uphill ramps at low speed. "  # noqa: ISC002
                  "What openpilot itself asks for is unchanged.\n"  # noqa: ISC002
                  "Applies from the next drive. It does not slow the car for the top of a ramp."),
          visible=has_long, applies=NEXT_DRIVE),
  Setting("OniqLeadDepartAlert", DRIVING, tr_noop("lead departure alert"),
          tr_noop("When the car ahead leaves and yours is still stopped, show a notice and play a short sound. "  # noqa: ISC002
                  "Works while openpilot controls the speed.\n"  # noqa: ISC002
                  "The car does not start by itself. It can also sound when only the car ahead leaves on a red light. "  # noqa: ISC002
                  "Check the traffic light yourself.\n"  # noqa: ISC002
                  "Turned off, these moments are still recorded."),
          visible=has_long),
  Setting("OniqBlinkerYield", DRIVING, tr_noop("make room when signalling"),
          tr_noop("With openpilot longitudinal, if a car is beside you when you signal, "  # noqa: ISC002
                  "stop accelerating and slow down slightly for a few seconds. "  # noqa: ISC002
                  "Below 36 km/h it only stops accelerating.\n"  # noqa: ISC002
                  "The car cannot see what is behind you. Check behind you before signalling.\n"  # noqa: ISC002
                  "Applies from the next drive. It can also act when you signal for a turn."),
          visible=has_long, applies=NEXT_DRIVE),
  Setting("OniqCloseUp", DRIVING, tr_noop("stop closer behind a car (experimental)"),
          tr_noop("With openpilot longitudinal, behind a stopped car, roll on at about 1 km/h and stop about 3 m away. "  # noqa: ISC002
                  "If it has already stopped, it creeps closer. "  # noqa: ISC002
                  "Starts only when the camera sees no person or two-wheeler in between.\n"  # noqa: ISC002
                  "Experimental. The camera can miss people and bikes between the cars, more often at night, and cannot see low objects near the bumper. "  # noqa: ISC002
                  "It does not see stop lines or crosswalks and may cross them. Use it by day with nobody around, and keep your foot over the brake.\n"  # noqa: ISC002
                  "When the device is too slow or too hot, it takes a break of half a minute to five minutes and tries again. "  # noqa: ISC002
                  "Meanwhile the car just stays where it stopped, and the screen says so. After a fault it stays off for that drive.\n"  # noqa: ISC002
                  "Pressing the brake or accelerator ends it at once. Changes apply from the next drive."),
          visible=ioniq_9_long, applies=NEXT_DRIVE),
  Setting("OniqStartButton", DRIVING, tr_noop("start with the RES button (experimental)"),
          tr_noop("With openpilot longitudinal, press RES once while stopped with no car ahead. "  # noqa: ISC002
                  "The car first crawls, then pulls away gently.\n"  # noqa: ISC002
                  "It does not read the light. A wrong press at a red light moves the car about 2 m, more downhill. Then it stops again.\n"  # noqa: ISC002
                  "It can miss people and bikes and may drive toward them. "  # noqa: ISC002
                  "It does not see people beside the path and drives past them. "  # noqa: ISC002
                  "Press only after you have checked the light and the way. Keep your foot over the brake.\n"  # noqa: ISC002
                  "Once it stops again, it stands until you press RES or the accelerator, "  # noqa: ISC002
                  "also when the car ahead drives off or the light turns green. "  # noqa: ISC002
                  "With anything within 40 m ahead RES does nothing; use the accelerator.\n"  # noqa: ISC002
                  "The brake or cancel ends this hold. "  # noqa: ISC002
                  "Switching openpilot on again is then a normal start: the car may drive off by itself.\n"  # noqa: ISC002
                  "While this is on, a short RES press at a standstill does not raise the set speed. "  # noqa: ISC002
                  "Changes apply from the next drive."),
          visible=ioniq_9_long, applies=NEXT_DRIVE),
  Setting("OpenpilotEnabledToggle", DRIVING, tr_noop("enable openpilot"),
          tr_noop("Enable to use openpilot driver assistance.\n"  # noqa: ISC002
                  "Disable to use your car's stock driver assistance."),
          blocked=disengaged, applies=NEXT_DRIVE, restart=True),

  Setting("GsmRoaming", NETWORK, tr_noop("enable roaming"), tr_noop("Allow cellular data roaming."), visible=own_sim),
  Setting("GsmApn", NETWORK, tr_noop("apn settings"),
          tr_noop("Set the access point name required by your cellular carrier. Leave blank for automatic configuration."),
          kind="text", visible=own_sim),
  Setting("GsmMetered", NETWORK, tr_noop("cellular metered"), tr_noop("Prevent large uploads over the cellular connection."), visible=own_sim),
  Setting("OniqHotspotLogs", NETWORK, tr_noop("send drive logs over hotspot"),
          tr_noop("Sends light drive logs home over the phone hotspot while parked or right after the car is turned off. "  # noqa: ISC002
                  "Uses mobile data up to the daily limit. Video and audio files are only sent at home.")),

  Setting("HioniqFrame", HIONIQ, tr_noop("Hioniq bridge"), tr_noop("Connect the Hioniq app on the same Wi-Fi network."),
          comma_only=ON_COMMA),
  Setting("HioniqRoadVideo", HIONIQ, tr_noop("Road video"),
          tr_noop("Share the full front view with a paired phone until switched off."),
          # once on it can always be switched off
          blocked=lambda ctx: BRIDGE_OFF if not ctx.flag("HioniqFrame") else None if ctx.flag("HioniqRoadVideo") else in_park(ctx)),

  Setting("IsMetric", DEVICE, tr_noop("use metric units")),
  Setting("RecordFront", DEVICE, tr_noop("record & upload cabin camera"), tr_noop("Upload cabin camera data to help improve driver monitoring."),
          blocked=unlocked("RecordFrontLock", disengaged), applies=NEXT_DRIVE, restart=True),
  Setting("RecordAudio", DEVICE, tr_noop("record & upload mic audio"),
          tr_noop("Record microphone audio while driving.\n"  # noqa: ISC002
                  "Audio is included in dashcam videos in comma connect."),
          blocked=disengaged, applies=NEXT_DRIVE, restart=True),

  Setting("OniqUpdateAuto", SOFTWARE, tr_noop("update method"), kind="choice",
          options=fixed((False, tr_noop("check, then download")), (True, tr_noop("download automatically"))), applies=NEXT_CHECK),
  Setting("OniqNoAutoOnMetered", SOFTWARE, tr_noop("don't download automatically on mobile data (hotspot)"), applies=NEXT_CHECK),

  Setting("AdbEnabled", DEVELOPER, tr_noop("enable ADB"), tr_noop("Use Android Debug Bridge (ADB) over USB or the network."),
          blocked=in_park),
  Setting("SshEnabled", DEVELOPER, tr_noop("enable SSH"), tr_noop("Access the device remotely using your SSH keys.")),
  Setting("JoystickDebugMode", DEVELOPER, tr_noop("joystick debug\nmode"), tr_noop("Control the car with a joystick for debugging."),
          visible=not_release, blocked=car_off, applies=NEXT_DRIVE, clears=("LongitudinalManeuverMode", "LateralManeuverMode")),
  Setting("LongitudinalManeuverMode", DEVELOPER, tr_noop("longitudinal maneuver mode"),
          tr_noop("Run longitudinal maneuvers for testing gas and brake control."),
          visible=not_release, blocked=lambda ctx: car_off_known_car(ctx) or (None if ctx.has_long else NOT_AVAILABLE),
          applies=NEXT_DRIVE, restart=True, clears=("JoystickDebugMode", "LateralManeuverMode")),
  Setting("LateralManeuverMode", DEVELOPER, tr_noop("lateral maneuver mode"), tr_noop("Run lateral maneuvers for testing steering control."),
          visible=not_release, blocked=car_off_known_car, applies=NEXT_DRIVE, restart=True,
          clears=("JoystickDebugMode", "LongitudinalManeuverMode")),
  Setting("AlphaLongitudinalEnabled", DEVELOPER, tr_noop("alpha longitudinal"),
          tr_noop("Use alpha openpilot longitudinal control instead of stock ACC. This may disable Automatic Emergency "  # noqa: ISC002
                  "Braking (AEB)."),
          visible=lambda ctx: not ctx.release and ctx.CP is not None and ctx.CP.alphaLongitudinalAvailable,
          blocked=disengaged, applies=NEXT_DRIVE, restart=True,
          confirm=tr_noop("WARNING: alpha longitudinal control may disable Automatic Emergency Braking (AEB)")),
  Setting("ShowDebugInfo", DEVELOPER, tr_noop("ui debug mode"), tr_noop("Show touch locations and the UI frame rate.")),
  Setting("NavigationEnabled", DEVELOPER, tr_noop("navigation (alpha)"),
          tr_noop("Turn-by-turn navigation with a route map. Set a destination from comma connect."), visible=not_release),
)
BY_KEY = {s.key: s for s in SETTINGS}
FLAGS = ("AlwaysOnDMLock", "RecordFrontLock")  # other bools the rules read
