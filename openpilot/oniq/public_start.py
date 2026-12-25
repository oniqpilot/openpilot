"""The first start of 1.0.31 or later on a comma that is not its owner's (oniq/owner.py). The manager runs it once per device.

Trials off: until 1.0.30 the features below were on by default and the manager stored that 1 on every comma, so a stored 1 does not say that
anybody chose it. It goes back to off once; what the driver switches on afterwards stays (user decision 2026-12-25).
Uploads: they stop with this version unless he turns them on (athena/registration.py), so he is told once, on the home screen until the next start.
"""
import os

from openpilot.oniq import owner
from openpilot.system.athena.registration import UPLOAD_PARAM

DONE = "OniqPublicStart"
UPLOAD_ALERT = "Offroad_OniqCommaUpload"
TRIALS = ("OniqCloseUp", "OniqGarageSpeed", "OniqAlleySpeed", "OniqSteadyHand", "OniqSteerSmooth")


def init(params) -> None:
  """After owner.init, before the defaults are stored."""
  from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert

  if params.get_bool(DONE):
    return
  if owner.ENV not in os.environ:
    for key in TRIALS:
      params.put_bool(key, False, block=True)
    set_offroad_alert(UPLOAD_ALERT, not params.get_bool(UPLOAD_PARAM))
  params.put_bool(DONE, True, block=True)  # last: a start cut short does it again
