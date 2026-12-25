"""What this build does only on its owner's comma. Every other comma gets openpilot's own behaviour.

The owner's comma has a file his installer writes; nothing else writes it, and no version ships one:
  {"version": 1, "allow": ["monitoring_off", "developer_items"], "defaults": {"OniqLeverLaneChange": true}}
allow: "monitoring_off" lets AlwaysOnDM off turn driver monitoring off while engaged, "developer_items" shows the tests that drive the
  car by themselves (joystick, maneuvers, standstill steering).
defaults: his value for a setting whose public default differs.
Any other name, value or shape makes the whole file unreadable, and that is the same as none: public.

It marks a device, it is no lock: whoever has a shell on the comma can write it.

The manager reads it once, at its start, and hands it to its processes in the environment, so it cannot change during a drive. A process
the manager did not start is public.
"""
import json
import os
from pathlib import Path

from openpilot.common.swaglog import cloudlog

FILE = Path("/data/oniq/owner.json")
ENV = "ONIQ_OWNER"
SEEN = "OniqOwnerSeen"  # the file was good once: from then on its absence is told
OFFROAD_ALERT = "Offroad_OniqOwner"
MONITORING_OFF, DEVELOPER_ITEMS = "monitoring_off", "developer_items"
ALLOW = frozenset((MONITORING_OFF, DEVELOPER_ITEMS))
DEFAULTS = dict.fromkeys(("OniqLeverLaneChange", "OniqCloseUp", "OniqGarageSpeed", "OniqAlleySpeed", "OniqSteadyHand", "OniqSteerSmooth"), bool)
MAX_BYTES = 4096


def parse(raw: bytes) -> dict:
  data = json.loads(raw.decode())
  if type(data) is not dict or set(data) != {"version", "allow", "defaults"} or type(data["version"]) is not int or data["version"] != 1:
    raise ValueError("unknown shape")
  allow, defaults = data["allow"], data["defaults"]
  if type(allow) is not list or not all(type(name) is str and name in ALLOW for name in allow):
    raise ValueError("unknown name in allow")
  if type(defaults) is not dict or not all(key in DEFAULTS and type(value) is DEFAULTS[key] for key, value in defaults.items()):
    raise ValueError("unknown default")
  return data


def init(params, path: Path | None = None) -> None:
  """The manager, before it stores the defaults and starts anything."""
  from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert

  os.environ.pop(ENV, None)
  path = FILE if path is None else path
  data = None
  try:
    with path.open("rb") as f:
      raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
      raise ValueError("too long")
    data = parse(raw)
  except FileNotFoundError:
    pass
  except (OSError, ValueError, RecursionError) as e:
    cloudlog.error(f"owner file not readable, public behaviour: {type(e).__name__}")

  seen = params.get_bool(SEEN)
  if data is not None:
    os.environ[ENV] = json.dumps(data["allow"])
    for key, value in data["defaults"].items():
      if not seen or params.get(key) is None:  # the first time over the public default an earlier start may have stored
        params.put(key, value, block=True)
    params.put_bool(SEEN, True, block=True)
  set_offroad_alert(OFFROAD_ALERT, data is None and seen)


def allows(name: str) -> bool:
  if name not in ALLOW:
    raise KeyError(name)
  try:
    allow = json.loads(os.environ.get(ENV, "[]"))
  except ValueError:
    return False
  return type(allow) is list and name in allow


def lost(params) -> bool:
  """This comma had the owner's file, and at this start it could not be read."""
  return ENV not in os.environ and params.get_bool(SEEN)
