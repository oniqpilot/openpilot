"""Small read-only presentation helpers for the cached connection check."""
import math
import time

from openpilot.selfdrive.hioniq_setup.cars import IONIQ9
from openpilot.system.ui.lib.multilang import tr


def result_status(result, now_ms):
  if not isinstance(result, dict) or result.get("schemaVersion") != 1:
    return tr("No connection check yet")
  if any(not isinstance(result.get(key), dict) for key in ("context", "capture", "health")):
    return tr("Run the connection check again")
  stamp = result.get("capturedAtUnixMs")
  expiry = result.get("expiresAtUnixMs")
  if not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or stamp > now_ms:
    return tr("Run the connection check again")
  minutes = max(0, int((now_ms - stamp) / 60000))
  age = tr("Just now") if minutes == 0 else tr("{minutes} min ago").format(minutes=minutes)
  if result.get("stale") is True or not isinstance(expiry, (int, float)) or not math.isfinite(expiry) or expiry <= now_ms:
    status = tr("Repeat check needed")
  elif result.get("context", {}).get("recognition") != "recognized":
    status = tr("Vehicle recognition in progress")
  elif result.get("capture", {}).get("motion") != "parked":
    status = tr("Reception status only")
  elif result.get("health", {}).get("status") != "healthy":
    status = tr("Check communication")
  else:
    verdict = result.get("status")
    if verdict in ("match", "healthy"):
      status = tr("Settings match")
    elif verdict == "mismatch":
      status = tr("Check connection settings")
    else:
      status = tr("View check result")
  return f"{status} / {age}"


def cached_result(params):
  from openpilot.selfdrive.carrot.server.services.link_check import ADAS_SETTINGS, CAPTURE_SETTINGS, read_result

  result = read_result(params)
  if result is None:
    return None
  context = result.get("context")
  snapshot = context.get("settings") if isinstance(context, dict) else None
  try:
    stale = (not isinstance(snapshot, dict) or not ADAS_SETTINGS.keys() <= snapshot.keys()
             or context.get("selectedConnection") != ("adas" if params.get("CarSelected3") == IONIQ9 else None)
             or any(params.get_int(key) != value for key, value in snapshot.items() if key in CAPTURE_SETTINGS))
  except Exception:
    stale = True
  return {**result, "stale": True} if stale else result


def can_start_check(sm, params):
  from openpilot.common.vehicle_parked import car_state_parked

  try:
    age = time.monotonic_ns() - sm.logMonoTime["selfdriveState"]
    return (params.get("CarSelected3") == IONIQ9
            and sm["carParams"].carFingerprint == "HYUNDAI_IONIQ_9"
            and car_state_parked(sm) and sm["carState"].canValid and sm["carState"].vEgo == 0
            and 0 <= age <= 250_000_000 and sm.valid["selfdriveState"] and not sm["selfdriveState"].enabled)
  except (KeyError, AttributeError, TypeError):
    return False
