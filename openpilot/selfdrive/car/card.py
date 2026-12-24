#!/usr/bin/env python3
import os
import time
import threading

import openpilot.cereal.messaging as messaging

from openpilot.cereal import log
from opendbc.car.structs import car

from openpilot.common.params import Params
from openpilot.common.realtime import config_realtime_process, Priority, Ratekeeper
from openpilot.common.swaglog import cloudlog, ForwardingHandler

from opendbc.car import DT_CTRL, structs
from opendbc.car.can_definitions import CanData, CanRecvCallable, CanSendCallable
from opendbc.car.carlog import carlog
from opendbc.car.fw_versions import ObdCallback
from opendbc.car.car_helpers import get_car, interfaces
from opendbc.car.interfaces import CarInterfaceBase, RadarInterfaceBase
from opendbc.car.hyundai.values import CAR as HyundaiCar, HyundaiSafetyFlags
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.selfdrive.pandad import can_capnp_to_list, can_list_to_can_capnp
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.oniq.blinker.piggyback import BlinkerPiggyback
from openpilot.oniq.lanechange.cancel import LeverVeto
from openpilot.oniq.lanechange.corner import CornerReader
from openpilot.oniq.main_off_engage import MainOffEngage
from openpilot.oniq.resume_start import ResumeStart
from openpilot.oniq.settings.live import LiveSettings, parse_bool
from openpilot.oniq.start_button import StartPress
from openpilot.oniq.steer_test import REQUEST, STOP, StatusFile, parse_request, read_link

REPLAY = "REPLAY" in os.environ

EventName = log.OnroadEvent.EventName

# forward
carlog.addHandler(ForwardingHandler(cloudlog))


def obd_callback(params: Params) -> ObdCallback:
  def set_obd_multiplexing(obd_multiplexing: bool):
    if params.get_bool("ObdMultiplexingEnabled") != obd_multiplexing:
      cloudlog.warning(f"Setting OBD multiplexing to {obd_multiplexing}")
      params.remove("ObdMultiplexingChanged")
      params.put_bool("ObdMultiplexingEnabled", obd_multiplexing, block=True)
      params.get_bool("ObdMultiplexingChanged", block=True)
      cloudlog.warning("OBD multiplexing set successfully")
  return set_obd_multiplexing


def can_comm_callbacks(logcan: messaging.SubSocket, sendcan: messaging.PubSocket) -> tuple[CanRecvCallable, CanSendCallable]:
  def can_recv(wait_for_one: bool = False) -> list[list[CanData]]:
    """
    wait_for_one: wait the normal logcan socket timeout for a CAN packet, may return empty list if nothing comes

    Returns: CAN packets comprised of CanData objects for easy access
    """
    ret = []
    for can in messaging.drain_sock(logcan, wait_for_one=wait_for_one):
      ret.append([CanData(msg.address, msg.dat, msg.src) for msg in can.can])
    return ret

  def can_send(msgs: list[CanData]) -> None:
    sendcan.send(can_list_to_can_capnp(msgs, msgtype='sendcan'))

  return can_recv, can_send


class Car:
  CI: CarInterfaceBase
  RI: RadarInterfaceBase
  CP: car.CarParams

  def __init__(self, CI=None, RI=None) -> None:
    self.can_sock = messaging.sub_sock('can', timeout=20)
    self.sm = messaging.SubMaster(['pandaStates', 'carControl', 'onroadEvents'])
    self.pm = messaging.PubMaster(['sendcan', 'carState', 'carParams', 'carOutput', 'radarTracks', 'oniqLever', 'oniqSteering', 'oniqSide'])

    self.can_rcv_cum_timeout_counter = 0

    self.CC_prev = car.CarControl.new_message()
    self.CS_prev = car.CarState.new_message()
    self.initialized_prev = False

    self.last_actuators_output = structs.CarControl.Actuators()

    self.params = Params()

    self.can_callbacks = can_comm_callbacks(self.can_sock, self.pm.sock['sendcan'])

    is_release = self.params.get_bool("IsReleaseBranch")

    if CI is None:
      # wait for one pandaState and one CAN packet
      print("Waiting for CAN messages...")
      while True:
        can = messaging.recv_one_retry(self.can_sock)
        if len(can.can) > 0:
          break

      alpha_long_allowed = self.params.get_bool("AlphaLongitudinalEnabled")

      cached_params = None
      cached_params_raw = self.params.get("CarParamsCache")
      if cached_params_raw is not None:
        with car.CarParams.from_bytes(cached_params_raw) as _cached_params:
          cached_params = _cached_params

      self.CI = get_car(*self.can_callbacks, obd_callback(self.params), alpha_long_allowed, is_release, cached_params)
      self.RI = interfaces[self.CI.CP.carFingerprint].RadarInterface(self.CI.CP)
      self.CP = self.CI.CP

      # continue onto next fingerprinting step in pandad
      self.params.put_bool("FirmwareQueryDone", True, block=True)
    else:
      assert RI is not None
      self.CI, self.CP = CI, CI.CP
      self.RI = RI

    self.CP.alternativeExperience = 0
    openpilot_enabled_toggle = self.params.get_bool("OpenpilotEnabledToggle")
    controller_available = self.CI.CC is not None and openpilot_enabled_toggle and not self.CP.dashcamOnly
    self.CP.passive = not controller_available or self.CP.dashcamOnly
    if self.CP.passive:
      safety_config = structs.CarParams.SafetyConfig()
      safety_config.safetyModel = structs.CarParams.SafetyModel.noOutput
      self.CP.safetyConfigs = [safety_config]

    if self.CP.secOcRequired:
      # Copy user key if available
      try:
        with open("/cache/params/SecOCKey") as f:
          user_key = f.readline().strip()
          if len(user_key) == 32:
            self.params.put("SecOCKey", user_key, block=True)
      except Exception:
        pass

      secoc_key = self.params.get("SecOCKey")
      if secoc_key is not None:
        saved_secoc_key = bytes.fromhex(secoc_key.strip())
        if len(saved_secoc_key) == 16:
          self.CP.secOcKeyAvailable = True
          self.CI.CS.secoc_key = saved_secoc_key
          if controller_available:
            self.CI.CC.secoc_key = saved_secoc_key
        else:
          cloudlog.warning("Saved SecOC key is invalid")

    # oniq: SPAS2 blinker piggyback, off unless OniqBlinkerPiggyback (sets or clears the panda flag before CarParams is written)
    self.blinker_piggyback = BlinkerPiggyback(self.CP, self.params)
    # oniq: smooth stop (opendbc hyundai smooth_stop.py), re-read by params_thread; off sends exactly what stock sends
    # and a hand told from the wheel's shaking (opendbc hyundai steady_hand.py); off, steeringPressed decides as before
    self.live = LiveSettings(self.params, {**{key: (lambda key=key: self.params.get_bool(key), parse_bool)
                                              for key in ("SmoothStop", "OniqSteadyHand", "StandstillSteerTest")},
                                           REQUEST: (lambda: None, parse_request), STOP: (lambda: None, int)},
                             absent={"StandstillSteerTest": False, REQUEST: None, STOP: None})
    self.steady_hand = getattr(self.CI.CC, "steady_hand", None) if controller_available else None
    self.smooth_stop = getattr(self.CI.CC, "smooth_stop", None) if controller_available else None
    if self.smooth_stop is not None:
      self.smooth_stop.enabled = self.live.values["SmoothStop"]
    if controller_available and self.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9:
      config = self.CP.safetyConfigs[-1]
      config.safetyParam &= ~int(HyundaiSafetyFlags.CANFD_CLUSTER_CARS)
      if config.safetyParam & HyundaiSafetyFlags.CANFD_ANGLE_STEERING and self.params.get("OniqClusterCars", return_default=True):
        config.safetyParam |= int(HyundaiSafetyFlags.CANFD_CLUSTER_CARS)
    # The opt-in is sampled with CarParams once per drive, alongside the Panda safety mode.
    # Ignore the optional lamp and cluster display bits when checking the installed IONIQ 9 camera-SCC config.
    if self.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9:
      for config in self.CP.safetyConfigs:
        if config.safetyModel != structs.CarParams.SafetyModel.hyundaiCanfd:
          continue
        corner_radar_flag = int(HyundaiSafetyFlags.CANFD_CORNER_RADAR)
        config.safetyParam &= ~corner_radar_flag
        if (controller_available and not self.CP.passive and self.CP.openpilotLongitudinalControl
            and config.safetyParam in (0x040d, 0x240d, 0x440d, 0x640d) and self.params.get_bool("OniqCornerRadarActivate")):
          config.safetyParam |= corner_radar_flag
    # oniq: SET / RES engages with the camera's MAIN off, stopped or moving, on every Ioniq 9 with openpilot longitudinal. The panda decides;
    # both sides are set here, once per drive
    self.standstill_engage = None
    self.main_off_engage = None
    self.resume_start = None
    if (controller_available and self.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9 and self.CP.openpilotLongitudinalControl
        and self.CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_ANGLE_STEERING
        and not self.CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_ALT_BUTTONS):
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_STANDSTILL_ENGAGE
      self.standstill_engage = self.CI.CS.standstill_engage
      self.standstill_engage.enabled = True
      self.main_off_engage = MainOffEngage(self.CI.CS)
      self.resume_start = ResumeStart()
    # oniq: the cluster's lead does not blink when the camera drops it for a moment; the panda's opt-in and the 0x161 copy together
    if (controller_available and self.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9
        and self.CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_CLUSTER_CARS and self.params.get_bool("OniqLeadSmooth")):
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_LEAD_SMOOTH
      self.CI.CS.lead_smooth.enabled = True
    # oniq: the cluster's lane change icons while openpilot drives; the panda's opt-in and the 0x161 copy together
    if (controller_available and self.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9
        and self.CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_ANGLE_STEERING and self.params.get_bool("OniqLaneChangeIcon")):
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_LCA_ICON
      self.CI.CC.lca_icon = True
    # oniq: the standstill steering test (opendbc hyundai standstill_steer_test.py), armed from the setting while disengaged
    self.standstill_steer = None
    if (controller_available and self.CP.carFingerprint == HyundaiCar.HYUNDAI_IONIQ_9 and self.CP.openpilotLongitudinalControl
        and self.CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CANFD_ANGLE_STEERING):
      self.standstill_steer = self.CI.CC.standstill_steer
    self.oniq_steering = (False, False, 0)  # oniq: the last oniqSteering sent
    self.start_press = StartPress.create(self.CP)  # oniq: None unless OniqStartButton (default off), Ioniq 9 and openpilot longitudinal
    self.lever_veto = LeverVeto() if self.CP.carFingerprint == "HYUNDAI_IONIQ_9" else None
    self.corner_reader = CornerReader() if self.CP.carFingerprint == "HYUNDAI_IONIQ_9" else None

    # Write previous route's CarParams
    prev_cp = self.params.get("CarParamsPersistent")
    if prev_cp is not None:
      self.params.put("CarParamsPrevRoute", prev_cp, block=True)

    # Write CarParams for controls and radard
    cp_bytes = self.CP.to_bytes()
    self.params.put("CarParams", cp_bytes, block=True)
    self.params.put("CarParamsCache", cp_bytes)
    self.params.put("CarParamsPersistent", cp_bytes)

    self.v_cruise_helper = VCruiseHelper(self.CP)

    self.is_metric = self.params.get_bool("IsMetric")
    self.initial_cruise_speed = self.params.get("InitialCruiseSpeedKph", return_default=True)

    # card is driven by can recv, expected at 100Hz
    self.rk = Ratekeeper(100, print_delay_threshold=None)

  def state_update(self) -> tuple[car.CarState, structs.RadarDataT | None]:
    """carState update loop, driven by can"""

    can_strs = messaging.drain_sock_raw(self.can_sock, wait_for_one=True)
    can_list = can_capnp_to_list(can_strs)

    # Update carState from CAN
    CS = self.CI.update(can_list)
    if self.corner_reader is not None and self.corner_reader.observe(can_list):
      msg = messaging.new_message("oniqSide", valid=True)
      msg.oniqSide = self.corner_reader.state
      self.pm.send("oniqSide", msg)

    # Update radar tracks from CAN
    RD: structs.RadarDataT | None = self.RI.update(can_list)

    self.sm.update(0)
    self.blinker_piggyback.observe(CS, can_list, self.sm)  # oniq: drive mode only; masks our own turn lamp in CS
    # after observe and before carState goes out: modeld must not see the lamp hidden before it hears that card holds it
    if self.lever_veto is not None and (self.lever_veto.observe(can_list) | self.lever_veto.hold_lamp(self.blinker_piggyback.held)):
      msg = messaging.new_message("oniqLever", valid=True)
      msg.oniqLever = self.lever_veto.state
      self.pm.send("oniqLever", msg)

    can_rcv_valid = len(can_strs) > 0

    # Check for CAN timeout
    if not can_rcv_valid:
      self.can_rcv_cum_timeout_counter += 1

    if can_rcv_valid and REPLAY:
      self.can_log_mono_time = messaging.log_from_bytes(can_strs[0]).logMonoTime

    if self.standstill_steer is not None:  # oniq
      live = self.live.values
      self.standstill_steer.requested, self.standstill_steer.request, self.standstill_steer.stop = live["StandstillSteerTest"], live[REQUEST], live[STOP]
      if not self.standstill_steer.available(CS, self.sm['carControl'].enabled):
        CS.cruiseState.available = False  # disengages on this carState: the car must not set off when the brake is released
    self.v_cruise_helper.update_v_cruise(CS, self.sm['carControl'].enabled, self.is_metric)
    if self.standstill_engage is not None and self.resume_start is not None and self.main_off_engage is not None:  # oniq: all or none
      self.resume_start.update(self.v_cruise_helper, CS, self.sm['carControl'].enabled, self.initial_cruise_speed)
      self.standstill_engage.openpilot(self.sm['carControl'].enabled)
      if self.sm.updated['pandaStates']:
        self.standstill_engage.panda_state(any(ps.controlsAllowed for ps in self.sm['pandaStates']), self.sm.logMonoTime['pandaStates'])
      self.main_off_engage.update(CS, self.sm['carControl'].enabled)
    if self.start_press is not None:  # oniq: RES at a standstill asks the planner to pull away and leaves the set speed alone
      self.start_press.update(self.v_cruise_helper, CS, self.sm['carControl'].enabled)
    if self.sm['carControl'].enabled and not self.CC_prev.enabled:
      # Use CarState w/ buttons from the step selfdrived enables on
      self.v_cruise_helper.initialize_v_cruise(self.CS_prev, self.initial_cruise_speed)

    # TODO: mirror the carState.cruiseState struct?
    CS.vCruise = float(self.v_cruise_helper.v_cruise_kph)
    CS.vCruiseCluster = float(self.v_cruise_helper.v_cruise_cluster_kph)

    return CS, RD

  def state_publish(self, CS: car.CarState, RD: structs.RadarDataT | None):
    """carState and carParams publish loop"""

    # carParams - logged every 50 seconds (> 1 per segment)
    if self.sm.frame % int(50. / DT_CTRL) == 0:
      cp_send = messaging.new_message('carParams')
      cp_send.valid = True
      cp_send.carParams = self.CP
      self.pm.send('carParams', cp_send)

    # publish new carOutput
    co_send = messaging.new_message('carOutput')
    co_send.valid = self.sm.all_checks(['carControl'])
    co_send.carOutput.actuatorsOutput = self.last_actuators_output
    self.pm.send('carOutput', co_send)

    # kick off controlsd step while we actuate the latest carControl packet
    cs_send = messaging.new_message('carState')
    cs_send.valid = CS.canValid
    cs_send.carState = CS
    cs_send.carState.canErrorCounter = self.can_rcv_cum_timeout_counter
    cs_send.carState.cumLagMs = -self.rk.remaining * 1000.
    self.pm.send('carState', cs_send)

    if RD is not None:
      tracks_msg = messaging.new_message('radarTracks')
      # only CAN errors are invalid like carState, selfdrived handles the radar's own errors
      tracks_msg.valid = not RD.errors.canError
      tracks_msg.radarTracks = RD
      self.pm.send('radarTracks', tracks_msg)

  def controls_update(self, CS: car.CarState, CC: car.CarControl):
    """control update loop, driven by carControl"""

    if not self.initialized_prev:
      # Initialize CarInterface, once controls are ready
      # TODO: this can make us miss at least a few cycles when doing an ECU knockout
      self.CI.init(self.CP, *self.can_callbacks)
      # signal pandad to switch to car safety mode
      self.params.put_bool("ControlsReady", True)

    if self.sm.all_alive(['carControl']):
      # send car controls over can
      now_nanos = self.can_log_mono_time if REPLAY else int(time.monotonic() * 1e9)
      CC = self.blinker_piggyback.update(CS, CC, now_nanos)  # oniq: unchanged when off
      if self.smooth_stop is not None and self.smooth_stop.phase == "idle":  # oniq: never switched during a stop
        self.smooth_stop.enabled = self.live.values["SmoothStop"]
      if self.steady_hand is not None:  # oniq
        self.steady_hand.enabled = self.live.values["OniqSteadyHand"]
      self.last_actuators_output, can_sends = self.CI.apply(CC, now_nanos)
      self.pm.send('sendcan', can_list_to_can_capnp(can_sends, msgtype='sendcan', valid=CS.canValid))

      # oniq: whether to tell the driver to steer (opendbc hyundai steer_watch.py), and to disengage (oniq/main_off_engage.py)
      steer_watch = getattr(self.CI.CC, "steer_watch", None)
      if steer_watch is not None:
        state = (steer_watch.alert, self.main_off_engage is not None and self.main_off_engage.lost,
                 self.start_press.count if self.start_press is not None else 0)
        if state != self.oniq_steering or self.sm.frame % 20 == 0:
          self.oniq_steering = state
          msg = messaging.new_message("oniqSteering", valid=True)
          msg.oniqSteering.notSteering, msg.oniqSteering.cruiseLost, msg.oniqSteering.startPress = state
          self.pm.send("oniqSteering", msg)

      self.CC_prev = CC

  def step(self):
    CS, RD = self.state_update()

    self.state_publish(CS, RD)

    initialized = (not any(e.name == EventName.selfdriveInitializing for e in self.sm['onroadEvents']) and
                   self.sm.seen['onroadEvents'])
    if not self.CP.passive and initialized:
      self.controls_update(CS, self.sm['carControl'])

    self.initialized_prev = initialized
    self.CS_prev = CS

  def params_thread(self, evt):
    steer_status = StatusFile()  # oniq
    while not evt.is_set():
      self.is_metric = self.params.get_bool("IsMetric")
      self.initial_cruise_speed = self.params.get("InitialCruiseSpeedKph", return_default=True)
      self.live.poll()  # oniq
      if self.standstill_steer is not None:
        steer_status.write(self.standstill_steer.status)
        if self.standstill_steer.running:
          self.standstill_steer.link = read_link()
      time.sleep(0.1)

  def card_thread(self):
    e = threading.Event()
    t = threading.Thread(target=self.params_thread, args=(e, ))
    try:
      t.start()
      while True:
        self.step()
        self.rk.monitor_time()
    finally:
      e.set()
      t.join()


def main():
  config_realtime_process(4, Priority.CTRL_HIGH)
  car = Car()
  car.card_thread()


if __name__ == "__main__":
  main()
