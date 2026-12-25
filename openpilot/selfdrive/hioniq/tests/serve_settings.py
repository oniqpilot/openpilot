#!/usr/bin/env python3
"""The real bridge on this computer with a parked Ioniq 9 and params of its own, for the app's CarSettingsTest and for an emulator.

  python openpilot/selfdrive/hioniq/tests/serve_settings.py --pair-file FILE [--port 8767] [--plain-port 8765] [--host 127.0.0.1] [--drive]
      [--paired-before]

The comma's side, one command a line on stdin: `Key value` stores a param (true, false, a number or text), `drive` and
`park` start and stop the car. One thing happens by itself, so a test needs no stdin: IsMetric follows
SpeedCameraSlowdown, as if someone tapped the comma. The identity is made for this run and gone after it; the QR's text goes to
--pair-file, for the owner only, and never to the output. --paired-before: the plain link of 1.0.25 is still open for a phone with the token "test".
"""
import argparse
import asyncio
import os
import sys
import tempfile
import threading
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.settings.registry import SETTINGS
from openpilot.oniq.settings.tests.test_store import car_params
from openpilot.selfdrive.hioniq import bridged, link_identity
from openpilot.selfdrive.hioniq.bridged import Bridge
from openpilot.selfdrive.hioniq.tests.test_bridge_e2e import FreshBus


def comma(params: Params) -> None:
  for line in sys.stdin:
    words = line.split(maxsplit=1)
    if words and words[0] in ("drive", "park"):
      params.put_bool("IsOffroad", words[0] == "park", block=True)
    elif len(words) == 2:
      text = words[1].strip()
      params.put(words[0], {"true": True, "false": False}.get(text, int(text) if text.lstrip("-").isdigit() else text), block=True)


async def serve(params: Params, host: str, port: int, plain_port: int, directory: Path) -> None:
  bridge = Bridge(params, params.get("HioniqBridgeToken"), lookup=lambda _: host, port=port, plain_port=plain_port, link_directory=directory)
  bridge.make_session = bridged.live_session(bridge.params_dir, bridged.SharedBus(lambda _: FreshBus()), on_message=bridge.on_message,
                                             offroad=bridge.is_offroad, settings=bridge.settings, link=lambda: bridge.link,
                                             plain_port=plain_port, on_secure=bridge.phone_is_secure)
  loop = asyncio.get_running_loop()
  threading.Thread(target=comma, args=(params,), daemon=True).start()
  next_step = 0.0
  while True:
    if loop.time() >= next_step:
      await bridge.step()
      next_step = loop.time() + 1.0
      print("status", bridge.status.status["state"], bridge.status.status["clients"], flush=True)
    if (slow := params.get_bool("SpeedCameraSlowdown")) != params.get_bool("IsMetric"):
      params.put_bool("IsMetric", slow, block=True)
    await asyncio.sleep(0.05)


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument("--port", type=int, default=bridged.PORT)
  parser.add_argument("--plain-port", type=int, default=bridged.PLAIN_PORT)
  parser.add_argument("--pair-file", type=Path, required=True)
  parser.add_argument("--paired-before", action="store_true")
  parser.add_argument("--host", default="127.0.0.1")
  parser.add_argument("--drive", action="store_true")
  args = parser.parse_args()
  with OpenpilotPrefix():
    params = Params()
    for setting in SETTINGS:
      if (value := params.get_default_value(setting.key)) is not None:
        params.put(setting.key, value, block=True)
    params.put("CarParamsPersistent", car_params(), block=True)
    if args.paired_before:
      params.put("HioniqBridgeToken", "test", block=True)
    params.put_bool("HioniqFrame", True, block=True)
    params.put_bool("IsEngaged", False, block=True)
    params.put_bool("IsOffroad", not args.drive, block=True)
    with tempfile.TemporaryDirectory() as made:
      link = link_identity.ensure(Path(made) / "link", had_token=args.paired_before)
      pair = os.open(args.pair_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
      try:
        with os.fdopen(pair, "w") as f:
          f.write(f"HIONIQ2:{args.host}:{args.port}:{link.secret}:{link.pin}")
        asyncio.run(serve(params, args.host, args.port, args.plain_port, link.directory))
      finally:
        args.pair_file.unlink(missing_ok=True)


if __name__ == "__main__":
  main()
