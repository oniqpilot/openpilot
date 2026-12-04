#!/usr/bin/env python3
import argparse
import logging
import os

from aiohttp import web
from openpilot.common.realtime import set_core_affinity

from .server.app import make_app
from .server.config import DEFAULT_SETTINGS_PATH, WEB_DIR
from .server.legacy_port_hint import install_legacy_hint
from .web_port import WEB_PORT, serving_port
from .server.services.settings import settings_cache as _settings_cache


def main():
  # Core affinity is tunable via env. The default shares the background core
  # pool used by Carrot WebRTC; its dedicated video encoder is pinned separately.
  # Format: comma-separated core ids, e.g. CARROT_WEB_CORES="2,3".
  try:
    cores_env = os.environ.get("CARROT_WEB_CORES", "")
    cores = [int(c) for c in cores_env.split(",") if c.strip() != ""] or [0, 1, 2, 3]
    set_core_affinity(cores)
  except Exception:
    print("[carrot_server] failed to set core affinity")

  parser = argparse.ArgumentParser()
  parser.add_argument("--host", type=str, default="0.0.0.0")
  parser.add_argument("--port", type=int, default=WEB_PORT)
  parser.add_argument("--settings", type=str, default=DEFAULT_SETTINGS_PATH,
                      help="path to carrot_settings.json")
  args = parser.parse_args()
  args.port = serving_port(args.port)

  _settings_cache["path"] = args.settings

  if not os.path.isdir(WEB_DIR):
    raise RuntimeError(f"web dir not found: {WEB_DIR}")
  if not os.path.exists(_settings_cache["path"]):
    print(f"[WARN] settings file not found: {_settings_cache['path']}")

  logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
  print(f"[carrot_server] serving {WEB_DIR} on {args.host}:{args.port}")
  app = make_app()
  install_legacy_hint(app, args.host, args.port)
  web.run_app(app, host=args.host, port=args.port)


if __name__ == "__main__":
  main()
