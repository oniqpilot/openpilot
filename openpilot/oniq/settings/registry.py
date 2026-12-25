"""Every setting on the comma screens, once: its text, its values, when it is shown and when it may change.

The comma pages (ui.py) and the hioniq app (selfdrive/hioniq/settings_hub.py) both read this table. A new setting needs an
entry here and its Korean text in app_ko.po; the app needs no change. A feature that brakes, steers or starts the car begins in
EXPERIMENTAL; once proven it is built in and its switch goes (user decision 2026-12-25). A phone may change what the comma may, under the same
rule (user decision 2026-12-23), except the app's own link (HioniqFrame). Changes come over the encrypted link only
(selfdrive/hioniq/link_identity.py): ADB and SSH open a way into the device.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from openpilot.oniq import owner
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, MAX_OFFSET_KPH, MIN_OFFSET_KPH, OFFSET_PARAM, supports_road_speed_limit
from openpilot.system.ui.lib.multilang import tr_noop

NOW, NEXT_DRIVE = "", tr_noop("Applies from the next drive.")
NEXT_IGNITION = tr_noop("Applies after the car is turned off and on.")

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


def developer_items(ctx: Context) -> bool:
  """The tests that drive the car by themselves."""
  return not_release(ctx) and owner.allows(owner.DEVELOPER_ITEMS)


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
  also: tuple[str, ...] = ()  # bool params behind the same switch: set with it; it shows on while any of them is on
  phone_description: str = ""  # instead of description, where that talks about the comma's screen
  confirm: str = ""  # the app asks this before turning it on
  comma_only: str = ""  # why a phone may only look at it

  def phone_blocked(self, ctx: Context) -> str | None:
    return self.comma_only or self.blocked(ctx)


def offset_options(_ctx: Context) -> list[tuple[int | bool, str]]:
  return [(v, offset_label(v)) for v in range(MIN_OFFSET_KPH, MAX_OFFSET_KPH + 1, 5)]


def offset_label(value: int) -> str:
  return (f"{value:+d}".replace("-", "−") if value else "0") + " km/h"


def fixed(*options: tuple[int | bool, str]) -> Callable[[Context], list[tuple[int | bool, str]]]:
  return lambda _ctx: list(options)


DRIVING, EXPERIMENTAL, NETWORK, HIONIQ = tr_noop("driving"), tr_noop("experimental features"), tr_noop("network"), tr_noop("Connect Hioniq")
# Off turns driver monitoring off altogether only on the owner's comma (oniq/owner.py). Elsewhere it is always on while engaged.
MONITORING_TEXT = (tr_noop("Driver Monitoring Alerts"),
                   tr_noop("Turn on distraction and unresponsiveness alerts whether or not openpilot is engaged. "  # noqa: ISC002
                           "Turning this off also disables driver-monitoring slowdown and disengagement.")) \
  if owner.allows(owner.MONITORING_OFF) else (tr_noop("always-on driver monitor"), tr_noop("Monitor the driver even when openpilot is not engaged."))
DEVICE, DEVELOPER = tr_noop("device"), tr_noop("developer")

# In the order of the comma's pages.
SETTINGS: tuple[Setting, ...] = (
  Setting("OpenpilotEnabledToggle", DRIVING, tr_noop("enable openpilot"),
          tr_noop("Enable to use openpilot driver assistance.\n"  # noqa: ISC002
                  "Disable to use your car's stock driver assistance."),
          blocked=disengaged, applies=NEXT_DRIVE, restart=True),
  Setting("LongitudinalPersonality", DRIVING, tr_noop("driving personality"),
          tr_noop("Standard is recommended.\n"  # noqa: ISC002
                  "Aggressive follows closer, with firmer gas and braking.\n"  # noqa: ISC002
                  "Relaxed follows at the same distance as Standard, with gentler acceleration.\n"  # noqa: ISC002
                  "Use the steering wheel distance button on supported cars."),
          kind="choice", options=fixed((0, tr_noop("aggressive")), (1, tr_noop("standard")), (2, tr_noop("relaxed"))),
          visible=lambda ctx: ctx.CP is None or ctx.has_long),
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
  Setting("OniqLeverLaneChange", DRIVING, tr_noop("lane change by turn signal"),
          tr_noop("Turn on the signal and openpilot changes lanes once that side is clear, "  # noqa: ISC002
                  "with no steering nudge.\nMinimum speed is 20 km/h by default. Steer the other way, "  # noqa: ISC002
                  "release a held lever or tap the other side to cancel."),
          visible=ioniq_9),
  Setting("OniqLeadDepartAlert", DRIVING, tr_noop("lead departure alert"),
          tr_noop("When the car ahead leaves and yours is still stopped, show a notice and play a short sound. "  # noqa: ISC002
                  "Works while openpilot controls the speed.\n"  # noqa: ISC002
                  "The car does not start by itself. It can also sound when only the car ahead leaves on a red light. "  # noqa: ISC002
                  "Check the traffic light yourself.\n"  # noqa: ISC002
                  "Turned off, these moments are still recorded."),
          visible=has_long),
  Setting("AlwaysOnDM", DRIVING, *MONITORING_TEXT,
          blocked=unlocked("AlwaysOnDMLock")),
  Setting("IsLdwEnabled", DRIVING, tr_noop("lane departure warnings"),
          tr_noop("Warn when you drift across a detected lane line.\n"  # noqa: ISC002
                  "Only above 31 mph (50 km/h), with no turn signal.")),

  Setting("OniqLaneChangeWait", EXPERIMENTAL, tr_noop("wait for a gap to change lanes"),
          tr_noop("If the next lane is not clear when you signal, keep the signal on, slow down slightly and change lanes once it stays clear. "  # noqa: ISC002
                  "It waits up to 10 seconds, only between 30 and 70 km/h.\n"  # noqa: ISC002
                  "The car cannot see what is behind you. Check behind you.\n"  # noqa: ISC002
                  "Brake or tap the other side to cancel. Needs lane change by turn signal. Applies from the next drive."),
          visible=ioniq_9, applies=NEXT_DRIVE),
  Setting("OniqBlinkerYield", EXPERIMENTAL, tr_noop("make room when signalling"),
          tr_noop("If a car is beside you when you signal, stop accelerating and slow down slightly for a few seconds.\n"  # noqa: ISC002
                  "The car cannot see what is behind you. Check behind you before signalling.\n"  # noqa: ISC002
                  "It can also act when you signal for a turn. Applies from the next drive."),
          visible=has_long, applies=NEXT_DRIVE),
  Setting("OniqCloseUp", EXPERIMENTAL, tr_noop("stop closer behind a car"),
          tr_noop("Behind a stopped car, roll on at about 1 km/h and stop about 3 m away.\n"  # noqa: ISC002
                  "The camera can miss people, bikes and low objects in between, more often at night, and does not see stop lines or crosswalks. "  # noqa: ISC002
                  "Use it by day with nobody around, and keep your foot over the brake.\n"  # noqa: ISC002
                  "Pressing the brake or accelerator ends it at once. Applies from the next drive."),
          visible=ioniq_9_long, applies=NEXT_DRIVE),
  Setting("OniqStartButton", EXPERIMENTAL, tr_noop("start with the RES button"),
          tr_noop("While stopped with no car ahead, press RES once and the car pulls away gently.\n"  # noqa: ISC002
                  "It does not read the light. A wrong press at a red light moves the car about 2 m, more downhill. "  # noqa: ISC002
                  "It can miss people and bikes and may drive toward them. "  # noqa: ISC002
                  "Press only after you have checked the light and the way, and keep your foot over the brake.\n"  # noqa: ISC002
                  "Once it stops again, it stands until you press RES or the accelerator. "  # noqa: ISC002
                  "If you brake or cancel and then switch openpilot on again, the car may drive off by itself. Applies from the next drive."),
          visible=ioniq_9_long, applies=NEXT_DRIVE),
  Setting("OniqLightNotice", EXPERIMENTAL, tr_noop("traffic light notice"),
          tr_noop("Standing first in line, shows and says when the light turns green or a left arrow comes on, and when it turns red again.\n"  # noqa: ISC002
                  "It can be wrong or say nothing, and does not know your lane. It never moves the car. Always check the light and the crossing yourself.\n"  # noqa: ISC002
                  "The voice is machine-made. Applies after the car is turned off and on."),
          blocked=in_park, applies=NEXT_IGNITION),
  Setting("OniqNextTurn", EXPERIMENTAL, tr_noop("next turn display"),
          tr_noop("Show the next left or right turn and the distance to it while the stock navigation guides you.\n"  # noqa: ISC002
                  "Display only. The distance can differ by about 20 m. Slight turns, U-turns and highway exits are not shown.\n"  # noqa: ISC002
                  "Needs speed camera slowdown to be on."),
          visible=ioniq_9_long),
  Setting("OniqGarageSpeed", EXPERIMENTAL, tr_noop("slower in car parks and alleys"),
          tr_noop("Drive at most 20 km/h in underground car parks, narrow alleys and on steep car park ramps.\n"  # noqa: ISC002
                  "It can miss one, or take a narrow one-lane road for an alley. "  # noqa: ISC002
                  "It does not see people, pillars or cars coming out of a side street. Watch the road yourself.\n"  # noqa: ISC002
                  "The accelerator overrides it."),
          visible=ioniq_9_long, also=("OniqAlleySpeed",)),
  Setting("OniqSteadyHand", EXPERIMENTAL, tr_noop("less wheel shake in turns"),
          tr_noop("Smooth the steering request, and do not let go in a turn when only the wheel itself shakes.\n"  # noqa: ISC002
                  "Steering follows about 0.1 seconds later. It still gives way when you push the wheel one way."),
          visible=ioniq_9, also=("OniqSteerSmooth",)),

  Setting("GsmRoaming", NETWORK, tr_noop("enable roaming"), tr_noop("Allow cellular data roaming."), visible=own_sim),
  Setting("GsmApn", NETWORK, tr_noop("apn settings"),
          tr_noop("Set the access point name required by your cellular carrier. Leave blank for automatic configuration."),
          kind="text", visible=own_sim),
  Setting("GsmMetered", NETWORK, tr_noop("cellular metered"), tr_noop("Prevent large uploads over the cellular connection."), visible=own_sim),

  Setting("HioniqFrame", HIONIQ, tr_noop("Hioniq bridge"), tr_noop("Connect the Hioniq app on the same Wi-Fi network."),
          comma_only=ON_COMMA),
  Setting("HioniqRoadVideo", HIONIQ, tr_noop("Road video"),
          tr_noop("Share the full front view with a paired phone until switched off."),
          # once on it can always be switched off
          blocked=lambda ctx: BRIDGE_OFF if not ctx.flag("HioniqFrame") else None if ctx.flag("HioniqRoadVideo") else in_park(ctx)),

  Setting("IsMetric", DEVICE, tr_noop("use metric units")),
  Setting("OniqCommaUpload", DEVICE, tr_noop("upload to comma.ai"),
          tr_noop("Drive summaries with your location and low-resolution road video go to comma.ai by themselves. Needed for comma connect.\n"  # noqa: ISC002
                  "While on, your comma account can also fetch full recordings from this device and connect to it.")),
  Setting("RecordFront", DEVICE, tr_noop("record & upload cabin camera"), tr_noop("Upload cabin camera data to help improve driver monitoring."),
          blocked=unlocked("RecordFrontLock", disengaged), applies=NEXT_DRIVE, restart=True),
  Setting("RecordAudio", DEVICE, tr_noop("record & upload mic audio"),
          tr_noop("Record microphone audio while driving.\n"  # noqa: ISC002
                  "Audio is included in dashcam videos in comma connect."),
          blocked=disengaged, applies=NEXT_DRIVE, restart=True),

  Setting("AdbEnabled", DEVELOPER, tr_noop("enable ADB"), tr_noop("Use Android Debug Bridge (ADB) over USB or the network."),
          blocked=in_park),
  Setting("SshEnabled", DEVELOPER, tr_noop("enable SSH"), tr_noop("Access the device remotely using your SSH keys.")),
  Setting("JoystickDebugMode", DEVELOPER, tr_noop("joystick debug\nmode"), tr_noop("Control the car with a joystick for debugging."),
          visible=developer_items, blocked=car_off, applies=NEXT_DRIVE, clears=("LongitudinalManeuverMode", "LateralManeuverMode")),
  Setting("LongitudinalManeuverMode", DEVELOPER, tr_noop("longitudinal maneuver mode"),
          tr_noop("Run longitudinal maneuvers for testing gas and brake control."),
          visible=developer_items, blocked=lambda ctx: car_off_known_car(ctx) or (None if ctx.has_long else NOT_AVAILABLE),
          applies=NEXT_DRIVE, restart=True, clears=("JoystickDebugMode", "LateralManeuverMode")),
  Setting("LateralManeuverMode", DEVELOPER, tr_noop("lateral maneuver mode"), tr_noop("Run lateral maneuvers for testing steering control."),
          visible=developer_items, blocked=car_off_known_car, applies=NEXT_DRIVE, restart=True,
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
  Setting("StandstillSteerTest", DEVELOPER, tr_noop("standstill steering test"),
          tr_noop("Turns the steering wheel by itself, step by step up to 175 degrees each way, while the car stands still.\n"  # noqa: ISC002
                  "Only in an empty flat lot with nobody near. Hold the brake, press SET, then use one turn signal. Release the brake to stop.\n"  # noqa: ISC002
                  "While this is on, openpilot does not drive. It turns off with the car."),
          visible=lambda ctx: ioniq_9_long(ctx) and owner.allows(owner.DEVELOPER_ITEMS), blocked=disengaged),
)
BY_KEY = {s.key: s for s in SETTINGS}
ALSO = tuple(key for s in SETTINGS for key in s.also)
FLAGS = ("AlwaysOnDMLock", "RecordFrontLock")  # other bools the rules read
