import os
import operator
import platform
import signal

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware import PC, COMMA_HARDWARE
from openpilot.system.manager.process import PythonProcess, NativeProcess, DaemonProcess
from openpilot.oniq.lanecenter.process import OptionalProcess  # oniq
from openpilot.oniq.logsend.process import LogsendProcess  # oniq
from openpilot.oniq.update.gate import manager_gate  # oniq: device update stack

WEBCAM = os.getenv("USE_WEBCAM") is not None


class ObserverProcess(PythonProcess):
  """Optional observer with one start attempt per drive and no required-process alert."""
  def __init__(self, name: str, module: str, param: str):
    super().__init__(name, module, self._should_run)
    self._param = param
    self._attempted = False
    self._reported = False

  def _should_run(self, started: bool, params: Params, CP: car.CarParams) -> bool:
    if not started:
      self._attempted = False
      self._reported = False
      return False
    return observer_wanted(self.name, self._param, started, params)

  def start(self) -> None:
    if self._attempted:
      if self.proc is not None and self.proc.exitcode not in (None, 0) and not self._reported:
        reason = " (watchdog timeout)" if self.proc.exitcode == -signal.SIGALRM else ""
        cloudlog.warning(f"{self.name} exited with {self.proc.exitcode}{reason}; disabled until the next drive")
        self._reported = True
      return
    if self.shutting_down and self.proc is not None and self.proc.exitcode is None:
      return  # the last drive's process is still ending: try again next tick instead of making the manager wait
    self._attempted = True
    try:
      super().start()
    except Exception:
      cloudlog.exception(f"{self.name} start failed; disabled until the next drive")
      self._reported = True
      self.proc = None

  def stop(self, retry: bool = True, block: bool = True, sig=None):
    if not block and self.shutting_down and self.proc is not None and self.proc.exitcode is None:
      return None
    try:
      return super().stop(retry, block, sig)
    except Exception:
      if not self._reported:
        cloudlog.exception(f"{self.name} stop failed")
        self._reported = True
      return None

  def get_process_state_msg(self):
    state = super().get_process_state_msg()
    state.shouldBeRunning = False
    return state


def driverview(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started or params.get_bool("IsDriverViewEnabled")

def notcar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and CP.notCar

def iscar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not CP.notCar

def logging(started: bool, params: Params, CP: car.CarParams) -> bool:
  run = (not CP.notCar) or not params.get_bool("DisableLogging")
  return started and run

def ublox_available() -> bool:
  return os.path.exists('/dev/ttyHS0') and not os.path.exists('/persist/comma/use-quectel-gps')

def ublox(started: bool, params: Params, CP: car.CarParams) -> bool:
  use_ublox = ublox_available()
  if use_ublox != params.get_bool("UbloxAvailable"):
    params.put_bool("UbloxAvailable", use_ublox, block=True)
  return started and use_ublox

def joystick(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("JoystickDebugMode")

def not_joystick(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not params.get_bool("JoystickDebugMode")

def long_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LongitudinalManeuverMode")

def lat_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LateralManeuverMode")

def not_long_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not params.get_bool("LongitudinalManeuverMode")

def qcomgps(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not ublox_available()

def always_run(started: bool, params: Params, CP: car.CarParams) -> bool:
  return True

def only_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started

def navigation(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("NavigationEnabled")

def lane_center_shadow(started: bool, params: Params, CP: car.CarParams) -> bool:
  # oniq: the lane-centre shadow estimator is opt-in (Params LaneCenterShadow); it only logs
  return started and params.get_bool("LaneCenterShadow")

def lane_change_yield_shadow(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and CP.carFingerprint == "HYUNDAI_IONIQ_9"

def oniq_navi(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and (params.get_bool("OniqNavi") or
                      (getattr(CP, "carFingerprint", "") == "HYUNDAI_IONIQ_9" and CP.openpilotLongitudinalControl and
                       params.get_bool("SpeedCameraSlowdown")))

def oniq_garage(started: bool, params: Params, CP: car.CarParams) -> bool:
  # oniq: the car park camera check (oniq/garage), for the speed limit in the planner. Off with its setting, also while driving
  return started and params.get_bool("OniqGarageSpeed") and CP.openpilotLongitudinalControl and CP.carFingerprint == "HYUNDAI_IONIQ_9"

def oniq_blinker(started: bool, params: Params, CP: car.CarParams) -> bool:
  # oniq: turn-lamp triggers while driving (oniq/blinker blinkerd) only in drive mode (OniqLaneChangeLamp, default on, or
  # OniqBlinkerPiggyback 2); it only publishes requests, card's owner decides the lamp. Never raises.
  if not started:
    return False
  try:
    from openpilot.oniq.blinker.piggyback import MODE_DRIVE, read_mode
    return read_mode(params) == MODE_DRIVE
  except Exception:
    return False

HIONIQ_BODY_CARS = ("HYUNDAI_IONIQ_9",)  # oniq: the cars oniq/body decodes (opendbc ioniq9_body.IONIQ9_BODY_CARS)

def hioniq_body(started: bool, params: Params, CP: car.CarParams) -> bool:
  # oniq: the hioniq app's body state (oniq/body); display only, it reads `can` and sends nothing. On by default on the
  # Ioniq 9 (Params HioniqBodyOff turns it off); any other car, or no carParams yet, only with Params HioniqBody.
  # HioniqBody is not the Ioniq 9 switch: the manager already stored its default 0 on the car.
  if not started:
    return False
  if getattr(CP, "carFingerprint", "") in HIONIQ_BODY_CARS:
    return not params.get_bool("HioniqBodyOff")
  return params.get_bool("HioniqBody")

def hioniq_bridge(started: bool, params: Params, CP: car.CarParams) -> bool:
  # oniq: the hioniq app bridge is opt-in (Params HioniqFrame); display only, LAN on wlan0, encrypted (link_identity.py). It reads the bus
  # and accepts authenticated bookmark and video-consent requests. Offroad, the app can change video consent.
  # Its own gate (bridged.may_run: tripped latch, launch budget) is imported only once it is on. Never raises.
  if not params.get_bool("HioniqFrame"):
    return False
  try:
    from openpilot.selfdrive.hioniq.bridged import may_run
    p = managed_processes["hioniq_bridged"]
    # stock ensure_running asks before it reaps (12.16's reaped first): a dead child is not running, so its relaunch
    # goes through the launch caps instead of skipping them as a "running" one would
    alive = p.proc is not None and p.proc.exitcode is None and not p.shutting_down
    return may_run(params, running=alive)
  except Exception:
    return False

def only_offroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not started

def livestream(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("IsLiveStreaming")

def or_(*fns):
  return lambda *args: operator.or_(*(fn(*args) for fn in fns))

def and_(*fns):
  return lambda *args: operator.and_(*(fn(*args) for fn in fns))

procs = [
  DaemonProcess("manage_athenad", "openpilot.system.athena.manage_athenad", "AthenadPid", always_run),

  NativeProcess("loggerd", "openpilot/system/loggerd", ["./loggerd"], logging),
  NativeProcess("encoderd", "openpilot/system/loggerd", ["./encoderd"], only_onroad),
  NativeProcess("stream_encoderd", "openpilot/system/loggerd", ["./encoderd", "--stream"], or_(livestream, notcar)),
  PythonProcess("logmessaged", "openpilot.system.logmessaged", always_run),

  NativeProcess("camerad", "openpilot/system/camerad", ["./camerad"], or_(driverview, livestream), enabled=not WEBCAM),
  PythonProcess("webcamerad", "openpilot.system.camerad.webcam.camerad", driverview, enabled=WEBCAM),
  PythonProcess("proclogd", "openpilot.system.proclogd", only_onroad, enabled=platform.system() != "Darwin"),
  PythonProcess("journald", "openpilot.system.journald", only_onroad, platform.system() != "Darwin"),
  PythonProcess("micd", "openpilot.system.micd", iscar),
  PythonProcess("timed", "openpilot.system.timed", always_run, enabled=not PC),

  PythonProcess("modeld", "openpilot.selfdrive.modeld.modeld", only_onroad),
  PythonProcess("navd", "openpilot.selfdrive.navigation.navd", navigation),
  PythonProcess("mapsd", "openpilot.selfdrive.navigation.mapsd", navigation),
  PythonProcess("dmonitoringmodeld", "openpilot.selfdrive.modeld.dmonitoringmodeld", driverview, enabled=(WEBCAM or not PC)),

  PythonProcess("sensord", "openpilot.system.sensord.sensord", only_onroad, enabled=not PC),
  PythonProcess("ui", "openpilot.selfdrive.ui.ui", always_run),
  PythonProcess("soundd", "openpilot.selfdrive.ui.soundd", driverview),
  PythonProcess("locationd", "openpilot.selfdrive.locationd.locationd", only_onroad),
  NativeProcess("_pandad", "openpilot/selfdrive/pandad", ["./pandad"], always_run, enabled=False),
  PythonProcess("calibrationd", "openpilot.selfdrive.locationd.calibrationd", only_onroad),
  PythonProcess("torqued", "openpilot.selfdrive.locationd.torqued", only_onroad),
  PythonProcess("controlsd", "openpilot.selfdrive.controls.controlsd", and_(not_joystick, iscar)),
  PythonProcess("joystickd", "openpilot.tools.joystick.joystickd", or_(joystick, notcar)),
  PythonProcess("selfdrived", "openpilot.selfdrive.selfdrived.selfdrived", only_onroad),
  PythonProcess("card", "openpilot.selfdrive.car.card", only_onroad),
  PythonProcess("deleter", "openpilot.system.loggerd.deleter", always_run),
  PythonProcess("dmonitoringd", "openpilot.selfdrive.monitoring.dmonitoringd", driverview, enabled=(WEBCAM or not PC)),
  PythonProcess("qcomgpsd", "openpilot.system.qcomgpsd.qcomgpsd", qcomgps, enabled=COMMA_HARDWARE),
  PythonProcess("pandad", "openpilot.selfdrive.pandad.pandad", always_run),
  PythonProcess("paramsd", "openpilot.selfdrive.locationd.paramsd", only_onroad),
  OptionalProcess("lanechangeyieldd", "openpilot.oniq.lanechange.yield_shadow", lane_change_yield_shadow),
  OptionalProcess("lanecenterd", "openpilot.oniq.lanecenter.lanecenterd", lane_center_shadow),  # oniq: shadow log only, never required
  OptionalProcess("navid", "openpilot.oniq.navi.navid", oniq_navi),  # oniq: stock navi receive, never required
  OptionalProcess("blinkerd", "openpilot.oniq.blinker.blinkerd", oniq_blinker),  # oniq: turn-lamp requests while driving, never required
  OptionalProcess("garaged", "openpilot.oniq.garage.garaged", oniq_garage),  # oniq: car park check, never required: without it there is no car park limit
  OptionalProcess("bodyd", "openpilot.oniq.body.bodyd", hioniq_body),  # oniq: hioniq app body state, display only, never required
  OptionalProcess("hioniq_bridged", "openpilot.selfdrive.hioniq.bridged", hioniq_bridge),  # oniq: hioniq app bridge, display only, never required
  LogsendProcess(),  # oniq: drive logs over the hotspot, opt-in, never required, at most one start per drive
  PythonProcess("lagd", "openpilot.selfdrive.locationd.lagd", only_onroad),
  PythonProcess("ubloxd", "openpilot.system.ubloxd.ubloxd", ublox, enabled=COMMA_HARDWARE),
  PythonProcess("pigeond", "openpilot.system.ubloxd.pigeond", ublox, enabled=COMMA_HARDWARE),
  PythonProcess("plannerd", "openpilot.selfdrive.controls.plannerd", not_long_maneuver),
  PythonProcess("maneuversd", "openpilot.tools.longitudinal_maneuvers.maneuversd", long_maneuver),
  PythonProcess("lateral_maneuversd", "openpilot.tools.lateral_maneuvers.lateral_maneuversd", lat_maneuver),
  PythonProcess("radard", "openpilot.selfdrive.controls.radard", only_onroad),
  PythonProcess("hardwared", "openpilot.system.hardware.hardwared", always_run),
  PythonProcess("tombstoned", "openpilot.system.tombstoned", always_run, enabled=not PC),
  PythonProcess("updated", "openpilot.system.updated.updated", manager_gate.should_run, enabled=not PC),  # oniq: oniq/update/gate.py
  PythonProcess("uploader", "openpilot.system.loggerd.uploader", always_run),

  # debug procs
  PythonProcess("webrtcd", "openpilot.system.webrtc.webrtcd", or_(livestream, notcar)),
  PythonProcess("joystick", "openpilot.tools.joystick.joystick_control", and_(joystick, iscar)),
]

managed_processes = {p.name: p for p in procs}


OBSERVERS = {  # oniq: never required
  "signal6d": ("openpilot.oniq.signal6.observer", "OniqSignalShadow"),
  "persond": ("openpilot.oniq.person.observer", "OniqPersonShadow"),
  "gapviewd": ("openpilot.oniq.closeup.watcher", "OniqCloseUp"),  # without its result the planner does not close up
  "yellowlined": ("openpilot.oniq.yellowline.recorder", "OniqYellowLineLog"),  # a log only
}


# The light notice runs inside the red-light observer: one model for both (oniq/signal6/notice.py).
ALSO = {"signal6d": "OniqLightNotice"}
AT_START = ("signal6d", "persond", "yellowlined")  # a change in P applies from the next ignition (oniq/settings/registry.py in_park)
_at_start: dict[str, bool] = {}


def observer_asked(name: str, param: str, params: Params) -> bool:
  return params.get_bool(param) or (name in ALSO and params.get_bool(ALSO[name]))


def observer_wanted(name: str, param: str, started: bool, params: Params) -> bool:
  if not started:
    _at_start.pop(name, None)
    return False
  if name not in AT_START:
    return observer_asked(name, param, params)
  if name not in _at_start:
    _at_start[name] = observer_asked(name, param, params)
  return _at_start[name]


def sync_observers(started: bool, params: Params) -> None:
  # Keep the default registry and managerState identical when the options are off.
  for name, (module, param) in OBSERVERS.items():
    observer, wanted = managed_processes.get(name), observer_wanted(name, param, started, params)
    if observer is None:
      if wanted:
        managed_processes[name] = ObserverProcess(name, module, param)
    elif not started and observer.proc is None:
      del managed_processes[name]
