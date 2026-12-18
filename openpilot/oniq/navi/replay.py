#!/usr/bin/env python3
"""Replay recorded drives through the navi receiver, the way navid runs it live: one receiver per route, state
carried across segments, each carState frame fed the `can` logged since the previous one.

  python -m openpilot.oniq.navi.replay ROUTE_PREFIX_OR_RLOG... [--json OUT]

ROUTE_PREFIX is a directory prefix such as .../20261213/00000013--55c1fad811 (segments --0, --1, ... in order).
Fork (12.x) and stock (v1.0) logs both work: only `can` and carState.vEgo are read, through compat.read_log.
Prints a timeline: turn cues (side, first/last distance), the limit signs, and camera / bump / school-zone spots.
"""
import argparse
import glob
import json
import os
import re
from collections.abc import Iterator
from dataclasses import asdict

from openpilot.oniq.compat.logs import read_log
from openpilot.oniq.navi.navid import can_strings
from openpilot.oniq.navi.receiver import NaviOutput, NaviReceiver


def segments(arg: str) -> list[str]:
  if os.path.isfile(arg):
    return [arg]
  found = []
  for path in glob.glob(arg + "--*"):
    m = re.search(r"--(\d+)$", path)
    rlog = next((os.path.join(path, f) for f in ("rlog.zst", "rlog.bz2", "rlog") if os.path.isfile(os.path.join(path, f))), None)
    if m and rlog:
      found.append((int(m.group(1)), rlog))
  return [p for _, p in sorted(found)]


def run(paths: list[str], receiver: NaviReceiver | None = None) -> Iterator[tuple[int, float, NaviOutput]]:
  """(carState logMonoTime ns, vEgo, output) per carState frame. A segment that cannot be read is skipped."""
  receiver = receiver or NaviReceiver()
  last_t = None
  pending = []  # `can` after a segment's last carState belongs to the next segment's first carState, as live
  for path in paths:
    try:
      events = read_log(path).events
    except Exception as e:
      print(f"skip {path}: {e}")
      continue
    for ev in sorted(events, key=lambda e: e.logMonoTime):
      which = ev.which()
      if which == "can":
        pending.append(ev)
      elif which == "carState":
        receiver.feed(can_strings(pending))
        pending = []
        v_ego = ev.carState.vEgo
        dt = (ev.logMonoTime - last_t) * 1e-9 if last_t is not None else 0.0  # as navid: carState time
        last_t = ev.logMonoTime
        yield ev.logMonoTime, v_ego, receiver.step(v_ego, dt)


def timeline(rows: Iterator[tuple[int, float, NaviOutput]]) -> dict:
  """Episodes of each published part: a new episode starts when the part appears or its identity changes."""
  turns, signs, spots = [], {"hda": [], "cluster": [], "status": []}, {"camera": [], "bump": [], "school_zone": []}
  t0 = None
  open_turn = None
  last_sign = dict.fromkeys(signs)
  open_spot = dict.fromkeys(spots)
  for t, _, out in rows:
    t0 = t if t0 is None else t0
    s = (t - t0) * 1e-9
    if out.turn is not None:
      if open_turn is None or open_turn["side"] != out.turn[0] or out.turn[1] > open_turn["last_m"] + 5:
        open_turn = {"start_s": s, "side": out.turn[0], "first_m": out.turn[1], "last_m": out.turn[1], "end_s": s}
        turns.append(open_turn)
      open_turn.update(last_m=out.turn[1], end_s=s)
    else:
      open_turn = None
    for k, kph in (("hda", out.hda_limit_kph if out.hda_valid and out.hda_limit_kph else None),
                   ("cluster", out.cluster_kph), ("status", out.status_kph)):
      if kph != last_sign[k]:
        signs[k].append({"s": s, "kph": kph})
        last_sign[k] = kph
    for k in spots:
      spot = getattr(out, k)
      cur = open_spot[k]
      if spot is None:
        open_spot[k] = None
        continue
      if cur is None or cur["kph"] != spot.kph or spot.distance > cur["last_m"] + 25:
        cur = open_spot[k] = {"start_s": s, "kph": spot.kph, "kind": spot.kind, "first_m": spot.distance,
                              "last_m": spot.distance, "on_path": spot.on_path, "end_s": s}
        spots[k].append(cur)
      cur.update(last_m=spot.distance, end_s=s)
  return {"turns": turns, "signs": signs, "spots": spots}


def main() -> None:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("routes", nargs="+")
  ap.add_argument("--json")
  a = ap.parse_args()
  result = {}
  for route in a.routes:
    paths = segments(route)
    tl = timeline(run(paths))
    result[route] = tl
    print(f"== {route} ({len(paths)} segments)")
    for x in tl["turns"]:
      print(f"  turn {'L' if x['side'] == 1 else 'R'} {x['start_s']:7.1f}-{x['end_s']:7.1f} s  {x['first_m']:6.0f} -> {x['last_m']:5.0f} m")
    for k, v in tl["signs"].items():
      print(f"  {k} limit changes: {len(v)}  values: {sorted({x['kph'] for x in v if x['kph']})}")
    for k, v in tl["spots"].items():
      for x in v:
        span = f"{x['start_s']:7.1f}-{x['end_s']:7.1f} s  {x['first_m']:6.0f} -> {x['last_m']:5.0f} m"
        print(f"  {k} {x['kph']:3d} kind {x['kind']} {span}  onPath={x['on_path']}")
  if a.json:
    with open(a.json, "w") as f:
      json.dump(result, f, indent=1, default=lambda o: asdict(o))


if __name__ == "__main__":
  main()
