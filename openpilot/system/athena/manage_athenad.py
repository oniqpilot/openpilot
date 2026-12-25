#!/usr/bin/env python3

import os
import signal
import time
from typing import cast
from multiprocessing import Process

from openpilot.common.params import Params
from openpilot.system.athena.registration import UPLOAD_PARAM
from openpilot.system.manager.process import launcher
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware import HARDWARE
from openpilot.common.version import get_build_metadata

ATHENA_MGR_PID_PARAM = "AthenadPid"


def main():
  params = Params()
  dongle_id = params.get("DongleId")
  build_metadata = get_build_metadata()

  cloudlog.bind_global(dongle_id=dongle_id,
                       version=build_metadata.openpilot.version,
                       origin=build_metadata.openpilot.git_normalized_origin,
                       branch=build_metadata.channel,
                       commit=build_metadata.openpilot.git_commit,
                       dirty=build_metadata.openpilot.is_dirty,
                       device=HARDWARE.get_device_type())

  try:
    while params.get_bool(UPLOAD_PARAM):  # oniq: the manager starts it again once it is on
      cloudlog.info("starting athena daemon")
      proc = Process(name='athenad', target=launcher, args=('openpilot.system.athena.athenad', 'athenad'))
      proc.start()
      while proc.is_alive():
        proc.join(2)
        if proc.is_alive() and not params.get_bool(UPLOAD_PARAM):  # oniq: turned off, so the connection ends now and not at the next start
          os.kill(cast(int, proc.pid), signal.SIGINT)  # athenad ends its own children
          proc.join(5)
          proc.kill()
          proc.join()
      cloudlog.event("athenad exited", exitcode=proc.exitcode)
      time.sleep(5)
  except Exception:
    cloudlog.exception("manage_athenad.exception")
  finally:
    params.remove(ATHENA_MGR_PID_PARAM)


if __name__ == '__main__':
  main()
