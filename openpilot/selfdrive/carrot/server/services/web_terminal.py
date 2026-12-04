"""The carrot web's shell and command routes run only while the device screen allows it (IonpilotWebTerminalAllowed).

The param is CLEAR_ON_MANAGER_START, so it is off again after every boot, and the web can never write it
(services/params.py DEVICE_ONLY_PARAMS). Each gated route checks this before it creates any process or pty.
"""
from aiohttp import web

from .params import HAS_PARAMS, Params

PARAM = "IonpilotWebTerminalAllowed"


def web_terminal_allowed() -> bool:
  if not HAS_PARAMS:
    return False
  try:
    return bool(Params().get_bool(PARAM))
  except Exception:
    return False


def web_terminal_off_response() -> web.Response:
  """The standard 403 for a route that found the terminal off."""
  return web.json_response({"ok": False, "error": "web terminal is off: allow it on the device (Settings > Developer)",
                            "error_code": "WEB_TERMINAL_OFF"}, status=403)


def web_terminal_forbidden() -> web.Response | None:
  """A 403 while the terminal is off, else None."""
  return None if web_terminal_allowed() else web_terminal_off_response()
