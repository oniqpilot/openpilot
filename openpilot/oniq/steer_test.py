#!/usr/bin/env python3
"""Ask the standstill steering test for an angle, over ssh, and print what the wheel did.

  steer_test.py to 90 left | max right | center | stop | status

This only asks. The driver arms the test on the car's settings page and holds the brake; every condition, limit and stop is in
the car controller (opendbc hyundai standstill_steer_test.py), and the wheel comes back by itself whether or not this runs on.

The other end keeps the link alive by sending a line a few times a second on stdin; without that the car takes only the first
step, holds it and comes back. ssh alone would not notice a dead network for minutes. From the Mac:
  (while sleep 0.3; do echo; done) | ssh <comma> PYTHONPATH=/data/openpilot /usr/local/venv/bin/python \\
    /data/openpilot/openpilot/oniq/steer_test.py to 90 left
"""
from __future__ import annotations

import argparse
import json
import os
import select
import sys
import time
from pathlib import Path
from typing import Any

REQUEST, STOP = "StandstillSteerRequest", "StandstillSteerStop"
STATUS_PATH = Path("/dev/shm/oniq-steer-test")
LINK_PATH = Path("/dev/shm/oniq-steer-test-link")
MAX_DEG = 175.
REACHED_DEG = 3.  # as the car
STALE_NS = 1_000_000_000
ANSWER_S = 3.5  # the car looks at a request for 3 s
RUN_S = 95.


def parse_request(raw: bytes) -> tuple[int, float]:
  sent_ns, angle = raw.split()
  return int(sent_ns), float(angle)


class StatusFile:
  """card's settings thread: hands the test's status on whenever it changed. Never written while the test is not armed or asked."""

  def __init__(self, path: Path = STATUS_PATH) -> None:
    self._path = path
    self._last: dict | None = None

  def write(self, status: dict | None) -> None:
    if status is self._last:
      return
    self._last = status
    tmp = self._path.with_name(self._path.name + ".tmp")
    try:
      tmp.write_text(json.dumps(status))
      os.replace(tmp, self._path)
    except OSError:
      pass  # only for reading along


def read_status(path: Path) -> dict | None:
  try:
    return json.loads(path.read_text())
  except (OSError, ValueError):
    return None


def read_link(path: Path = LINK_PATH) -> tuple[int, int]:
  """A request and when its sender was last heard (monotonic ns); zeros when never"""
  try:
    request, heard_ns = path.read_bytes()[:64].split()
    return int(request), int(heard_ns)
  except (OSError, ValueError):
    return 0, 0


def heard() -> bool:
  """Whether the other end sent anything on stdin since the last call"""
  return bool(select.select([sys.stdin], [], [], 0)[0]) and bool(os.read(sys.stdin.fileno(), 4096))


def fault_names(faults: int | None) -> str:
  if faults is None:
    return "MDPS not read"
  names = (("WrngLmpSta", 0, 7), ("LkaFailSta", 3, 3), ("ADAS_AciFltSig", 5, 3), ("ADAS_AciFltSig_Lv2", 7, 7))
  return ", ".join(f"{name}={faults >> shift & mask}" for name, shift, mask in names if faults >> shift & mask) or "none"


def describe(status: dict | None, now_ns: int) -> str:
  if status is None or not status["armed"] or now_ns - status["t"] > STALE_NS:
    return "not armed (or the car is off)"
  state = f"turning, next {status['target']}" if status["running"] else f"waiting: {status['waiting']}" if status["waiting"] else "ready"
  return (f"armed, {state}; asked {status['command']} deg, wheel {status['wheel']} deg, motor torque {status['mdps_torque']}, "  # noqa: ISC002
          f"driver torque {status['driver_torque']}, faults {fault_names(status['faults'])}; last end: {status['end'] or '-'}")


def held_line(held: dict, seconds: float) -> str:
  return (f"asked {held['target']} deg, reached {held['wheel']} deg, wheel there after {held['follow_s']} s, {seconds:.1f} s in all, "  # noqa: ISC002
          f"motor torque now {held['mdps_torque']} max {held['mdps_torque_max']}, faults {fault_names(held['faults'])}")


def follow(sent_ns: int, angle: float, path: Path, link: Path) -> int:
  """0 when the wheel held the asked angle, 1 when it did not"""
  begun = time.monotonic()
  seen, answered = 0, False
  while (passed := time.monotonic() - begun) < (RUN_S if answered else ANSWER_S):
    status = read_status(path)
    if status is not None and status["answer"] and status["answer"][0] == sent_ns and not answered:
      if status["answer"][1] != "accepted":
        print(f"refused: {status['answer'][1]}")
        return 1
      answered = True
      print("accepted", flush=True)
    if answered:
      assert status is not None
      new = [held for held in status["held"] if held["request"] == sent_ns]
      for held in new[seen:]:
        print(held_line(held, passed), flush=True)
        if held["target"] == angle and abs(held["wheel"] - angle) <= REACHED_DEG:
          return 0
      seen = len(new)
      if not status["running"]:
        print(f"ended: {status['end']}; wheel {status['wheel']} deg, faults {fault_names(status['faults'])}")
        return 1
      if status["request"] != sent_ns:
        print("replaced by a newer request")
        return 1
      if heard():
        link.write_text(f"{sent_ns} {time.monotonic_ns()}")
      if time.monotonic_ns() - status["t"] > STALE_NS:
        print("the car stopped answering")
        return 1
    time.sleep(0.05)
  print("no end seen" if answered else "no answer: the test is not armed or the car is off; the request has expired")
  return 1


def main(argv: list[str] | None = None, params: Any = None, path: Path = STATUS_PATH, link: Path = LINK_PATH) -> int:
  parser = argparse.ArgumentParser(prog="steer-test")
  commands = parser.add_subparsers(dest="command", required=True)
  to = commands.add_parser("to")
  to.add_argument("degrees", type=float)
  for sub in (to, commands.add_parser("max")):
    sub.add_argument("side", choices=("left", "right"))
  for name in ("center", "stop", "status"):
    commands.add_parser(name)
  args = parser.parse_args(argv)
  if args.command == "to" and not 0 < args.degrees <= MAX_DEG:
    parser.error(f"more than 0 and at most {MAX_DEG:.0f} degrees")

  if args.command != "status":
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    sent_ns = time.monotonic_ns()
    if args.command == "stop":
      params.put(STOP, str(sent_ns), block=True)
      time.sleep(0.6)
  if args.command in ("status", "stop"):
    print(describe(read_status(path), time.monotonic_ns()))
    return 0

  angle = 0. if args.command == "center" else round(args.degrees if args.command == "to" else MAX_DEG, 1) * (1 if args.side == "left" else -1)
  params.put(REQUEST, f"{sent_ns} {angle}", block=True)
  return follow(sent_ns, angle, path, link)


if __name__ == "__main__":
  sys.exit(main())
