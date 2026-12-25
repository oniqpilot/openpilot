#!/usr/bin/env python3
import time
import json
import jwt
from typing import cast
from pathlib import Path

from datetime import datetime, timedelta, UTC
from openpilot.common.api import api_get, get_key_pair
from openpilot.common.params import Params
from openpilot.common.spinner import Spinner
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.common.hardware import HARDWARE, PC
from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog


UNREGISTERED_DONGLE_ID = "UnregisteredDevice"
# oniqpilot: nothing goes to comma.ai until the driver turns this on (settings, "upload to comma.ai"; default off). The DongleId itself is kept,
# so turning it on, an older version or stock openpilot finds the device as it was.
UPLOAD_PARAM = "OniqCommaUpload"
REGISTER_TIMEOUT_S = 20.  # it can be turned on in a car without internet: that must not hold up the start


def comma_dongle_id(params: Params | None = None) -> str | None:
  """The id to talk to comma's servers with: None before registration, UNREGISTERED_DONGLE_ID while uploads are off."""
  params = params or Params()
  return params.get("DongleId") if params.get_bool(UPLOAD_PARAM) else UNREGISTERED_DONGLE_ID


def is_registered_device() -> bool:
  return comma_dongle_id() not in (None, UNREGISTERED_DONGLE_ID)


def register(show_spinner=False) -> str | None:
  """
  All devices built since March 2024 come with all
  info stored in /persist/. This is kept around
  only for devices built before then.

  With a backend update to take serial number instead
  of dongle ID to some endpoints, this can be removed
  entirely.
  """
  params = Params()

  dongle_id: str | None = params.get("DongleId")
  if dongle_id is None and Path(Paths.persist_root()+"/comma/dongle_id").is_file():
    # not all devices will have this; added early in comma 3X production (2/28/24)
    with open(Paths.persist_root()+"/comma/dongle_id") as f:
      dongle_id = f.read().strip()

  # oniqpilot: never ask comma's servers for an id while uploads are off. Not stored: without a DongleId the next start asks, once they are on
  uploads = params.get_bool(UPLOAD_PARAM)
  if dongle_id is None and not uploads:
    set_offroad_alert("Offroad_UnregisteredHardware", False)
    return UNREGISTERED_DONGLE_ID

  # Create registration token, in the future, this key will make JWTs directly
  jwt_algo, private_key, public_key = get_key_pair()

  if not public_key:
    dongle_id = UNREGISTERED_DONGLE_ID
    cloudlog.warning("missing public key")
  elif dongle_id is None:
    if show_spinner:
      spinner = Spinner()
      spinner.update("registering device")

    # Block until we get the imei
    serial = HARDWARE.get_serial()
    start_time = time.monotonic()
    imei: str | None = None
    while imei is None:
      try:
        imei = HARDWARE.get_imei()
      except Exception:
        cloudlog.exception("Error getting imei, trying again...")
        if time.monotonic() - start_time > REGISTER_TIMEOUT_S:
          if show_spinner:
            spinner.close()
          return UNREGISTERED_DONGLE_ID
        time.sleep(1)

      if time.monotonic() - start_time > 60 and show_spinner:
        spinner.update(f"registering device - serial: {serial}, IMEI: {imei}")

    backoff = 0
    start_time = time.monotonic()
    while True:
      try:
        register_token = jwt.encode({'register': True, 'exp': datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)},
                                    cast(str, private_key), algorithm=jwt_algo)
        cloudlog.info("getting pilotauth")
        resp = api_get("v2/pilotauth/", method='POST', timeout=15,
                       imei=imei, imei2="", serial=serial, public_key=public_key, register_token=register_token)

        if resp.status_code in (402, 403):
          cloudlog.info(f"Unable to register device, got {resp.status_code}")
          dongle_id = UNREGISTERED_DONGLE_ID
        else:
          dongleauth = json.loads(resp.text)
          dongle_id = dongleauth["dongle_id"]
        break
      except NotImplementedError:
        # dependency issues with PyJWT will hang the registration test in backoff loop otherwise
        raise
      except Exception:
        cloudlog.exception("failed to authenticate")
        if time.monotonic() - start_time > REGISTER_TIMEOUT_S:
          if show_spinner:
            spinner.close()
          return UNREGISTERED_DONGLE_ID
        backoff = min(backoff + 1, 15)
        time.sleep(backoff)

      if time.monotonic() - start_time > 60 and show_spinner:
        spinner.update(f"registering device - serial: {serial}, IMEI: {imei}")

    if show_spinner:
      spinner.close()

  if dongle_id:
    params.put("DongleId", dongle_id, block=True)
    # oniqpilot: said only to who wants the uploads. With them off an unregistered device misses nothing, and it drives either way
    set_offroad_alert("Offroad_UnregisteredHardware", uploads and dongle_id == UNREGISTERED_DONGLE_ID and not PC)
  return dongle_id


if __name__ == "__main__":
  print(register())
