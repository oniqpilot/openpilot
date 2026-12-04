"""python -m ionview_bridge --route <route> [--port 8765], or on the device:
python -m ionview_bridge --live --token <token> --host hotspot   (the app connects to ws://192.168.43.1:8765/?token=<token>)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets

from .live import LiveSource
from .server import serve
from .sources import DEMO_ROUTE, HeldSource, ReplaySource

TOKEN_ENV = "IONVIEW_BRIDGE_TOKEN"
# carrotpilot's hotspot: NetworkManager connection "Hotspot" on wlan0, IPv4 "shared" at this address
# (openpilot/system/ui/lib/wifi_manager.py, TETHERING_IP_ADDRESS). Binding it fails unless the hotspot is up.
HOTSPOT_IP = "192.168.43.1"


def main() -> None:
    parser = argparse.ArgumentParser(prog="ionview_bridge", description="Stream openpilot scene frames over WebSocket.")
    parser.add_argument("--route", default=f"{DEMO_ROUTE}/1:3/r", help="LogReader route spec or local log path")
    parser.add_argument("--live", action="store_true", help="read the device's cereal bus instead (read-only); needs a token")
    parser.add_argument(
        "--host", help=f"address to listen on: an IP, or 'hotspot' for the device's hotspot ({HOTSPOT_IP}). "
        "Default 0.0.0.0 for a replay, 127.0.0.1 live",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--token", help=f"clients must send ?token=<this>; also read from ${TOKEN_ENV}. Required with --live")
    parser.add_argument("--new-token", action="store_true", help="make a random token and print it once")
    parser.add_argument("--once", action="store_true", help="play the route once instead of looping")
    parser.add_argument("--hold", type=float, metavar="SECONDS", help="repeat the frame nearest this time (screenshots)")
    args = parser.parse_args()
    if args.live and args.hold is not None:
        parser.error("--hold needs a replay: a live stream has no end to pick a moment from")

    token = args.token or os.environ.get(TOKEN_ENV) or None
    if args.new_token:
        token = secrets.token_urlsafe(32)
        print(f"bridge token: {token}", flush=True)
    if args.live and token is None:
        parser.error(f"--live needs a token: --token <token>, ${TOKEN_ENV}, or --new-token to make one")
    host = args.host or ("127.0.0.1" if args.live else "0.0.0.0")
    if host == "hotspot":
        host = HOTSPOT_IP

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.live:
        source = LiveSource()
    else:
        source = ReplaySource(args.route)
        n = sum(1 for _ in source.frames())
        logging.info("loaded %s: %d frames (%.0f s)", args.route, n, n / 20)
    if args.hold is not None:
        source = HeldSource(source, args.hold)
    asyncio.run(serve(source, host, args.port, loop=not args.once, token=token))


if __name__ == "__main__":
    main()
