#!/usr/bin/env python3
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.realtime import DT_DMON, Ratekeeper, config_realtime_process
from openpilot.oniq import owner
from openpilot.selfdrive.monitoring.policy import DriverMonitoring


def dmonitoringd_thread():
  config_realtime_process([0, 1, 2, 3], 5)

  params = Params()
  pm = messaging.PubMaster(['driverMonitoringState'])
  sm = messaging.SubMaster(['driverStateV2', 'extrinsicsCalibration', 'carState', 'selfdriveState', 'modelV2'], poll='driverStateV2')

  # oniq: AlwaysOnDM means what it means in openpilot: also while disengaged. Only on the owner's comma does off turn it all off
  may_turn_off = owner.allows(owner.MONITORING_OFF)
  monitoring_enabled = None
  next_param_read = 0.
  demo_mode = False

  while True:
    now = time.monotonic()
    if now >= next_param_read:
      always_on = params.get_bool("AlwaysOnDM")
      enabled = always_on or not may_turn_off
      if enabled != monitoring_enabled:
        if not enabled:
          off_rate = Ratekeeper(1 / DT_DMON, print_delay_threshold=None)
          params.remove("DriverTooDistracted")
          params.remove("Offroad_DriverMonitoringUncertain")
        # Start a fresh policy when monitoring goes on or off. The setting alone must not: it would clear a lockout.
        DM = DriverMonitoring(rhd_saved=params.get_bool("IsRhdDetected"), always_on=always_on)
        monitoring_enabled = enabled
      DM.always_on = always_on
      demo_mode = params.get_bool("IsDriverViewEnabled")
      next_param_read = now + 0.25

    # Keep a valid heartbeat with alerts off even if the DM model has no new output.
    sm.update(int(DT_DMON * 1000) if monitoring_enabled else 0)
    if not sm.updated['driverStateV2'] and monitoring_enabled:
      continue

    pm.send('driverMonitoringState', monitoring_packet(DM, sm, monitoring_enabled, demo_mode))

    # save rhd virtual toggle every 5 mins
    if (sm.updated['driverStateV2'] and sm['driverStateV2'].frameId % 6000 == 0 and not demo_mode and
     DM.wheelpos_offsetter.filtered_stat.n > DM.settings._WHEELPOS_FILTER_MIN_COUNT and
     DM.wheel_on_right == (DM.wheelpos_offsetter.filtered_stat.M > DM.settings._WHEELPOS_THRESHOLD)):
      params.put_bool("IsRhdDetected", DM.wheel_on_right)

    if not monitoring_enabled:
      off_rate.keep_time()


def monitoring_packet(dm, sm, enabled, demo=False):
  valid = sm.all_checks()
  if sm.updated['driverStateV2'] and (valid or (demo and sm.valid['driverStateV2'])):
    dm.run_step(sm, demo=demo, alerts_enabled=enabled)
  return dm.get_state_packet(valid=valid or not enabled, alerts_enabled=enabled)


def main():
  dmonitoringd_thread()


if __name__ == '__main__':
  main()
