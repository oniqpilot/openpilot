"""Provisioned interface for the local TLS setup origin, shared with the device UI."""
import ipaddress
import json
import re

from openpilot.selfdrive.remote_debug.protocol import ROOT

SETUP = ROOT / "setup"


def load_setup(path=SETUP / "config.json"):
  with path.open("rb") as stream:
    config = json.loads(stream.read(4096))
  authority, port, bind = config["authority"], config["port"], config["bind"]
  if type(port) is not int or not 1 <= port <= 65535:
    raise ValueError("invalid port")
  host = authority if port == 443 else authority.removesuffix(f":{port}")
  if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}", host) or (
    authority != (host if port == 443 else f"{host}:{port}")
  ):
    raise ValueError("invalid hostname")
  address = ipaddress.ip_address(bind)
  if address.is_unspecified or address.is_multicast:
    raise ValueError("invalid bind address")
  return config


def setup_authority():
  try:
    return load_setup()["authority"]
  except (OSError, ValueError, KeyError, AttributeError, TypeError):
    return ""
