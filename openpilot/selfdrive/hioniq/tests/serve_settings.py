#!/usr/bin/env python3
"""The real bridge on this computer with a parked Ioniq 9 and params of its own, for the app's CarSettingsTest and for an emulator.

  python openpilot/selfdrive/hioniq/tests/serve_settings.py [--port 8765] [--host 127.0.0.1] [--drive]

The comma's side, one command a line on stdin: `Key value` stores a param (true, false, a number or text), `drive` and
`park` start and stop the car. One thing happens by itself, so a test needs no stdin: IsMetric follows
SmoothStop, as if someone tapped the comma. The token is "test".
"""
import argparse
import asyncio
import sys
import threading

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.settings.registry import SETTINGS
from openpilot.oniq.settings.tests.test_store import car_params
from openpilot.selfdrive.hioniq import bridged
from openpilot.selfdrive.hioniq.bridged import Bridge
from openpilot.selfdrive.hioniq.settings_hub import SettingsHub
from openpilot.selfdrive.hioniq.tests.test_bridge_e2e import FreshBus


def comma(params: Params) -> None:
  for line in sys.stdin:
    words = line.split(maxsplit=1)
    if words and words[0] in ("drive", "park"):
      params.put_bool("IsOffroad", words[0] == "park", block=True)
    elif len(words) == 2:
      text = words[1].strip()
      params.put(words[0], {"true": True, "false": False}.get(text, int(text) if text.lstrip("-").isdigit() else text), block=True)


async def serve(params: Params, host: str, port: int) -> None:
  bridge = Bridge(params, "test", lookup=lambda _: host, port=port)
  bridge.make_session = bridged.live_session(bridge.params_dir, bridged.SharedBus(lambda _: FreshBus()), on_message=bridge.on_message,
                                             offroad=bridge.is_offroad, settings=SettingsHub(params))
  loop = asyncio.get_running_loop()
  threading.Thread(target=comma, args=(params,), daemon=True).start()
  next_step = 0.0
  while True:
    if loop.time() >= next_step:
      await bridge.step()
      next_step = loop.time() + 1.0
      print("status", bridge.status.status["state"], bridge.status.status["clients"], flush=True)
    if (smooth := params.get_bool("SmoothStop")) != params.get_bool("IsMetric"):
      params.put_bool("IsMetric", smooth, block=True)
    await asyncio.sleep(0.05)


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument("--port", type=int, default=8765)
  parser.add_argument("--host", default="127.0.0.1")
  parser.add_argument("--drive", action="store_true")
  args = parser.parse_args()
  with OpenpilotPrefix():
    params = Params()
    for setting in SETTINGS:
      if (value := params.get_default_value(setting.key)) is not None:
        params.put(setting.key, value, block=True)
    params.put("CarParamsPersistent", car_params(), block=True)
    params.put("HioniqBridgeToken", "test", block=True)
    params.put_bool("HioniqFrame", True, block=True)
    params.put_bool("IsEngaged", False, block=True)
    params.put_bool("IsOffroad", not args.drive, block=True)
    asyncio.run(serve(params, args.host, args.port))


if __name__ == "__main__":
  main()
