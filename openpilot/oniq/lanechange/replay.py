#!/usr/bin/env python3
"""Replay a route's carState / carControl / modelV2 through LeverDesireHelper and list the lane-change starts.

  python -m openpilot.oniq.lanechange.replay <segment dir or rlog> [...] [--need-torque 0]

Open loop: the model outputs are the ones logged, so only the starts compare (preLaneChange -> laneChangeStarting).
What happens after a start depends on the desire the logged model was given. For each start it prints the route time,
side, speed, steering pressed, both blind spots, and whether the logged run (fork or stock, from modelV2.meta)
started within 0.5 s. Logged starts we do not reproduce are listed as well.
Works on fork (0.x) and stock (1.x) logs through oniq/compat.
"""
import argparse
import re
import sys
from pathlib import Path

from openpilot.cereal import log
from openpilot.oniq.compat.logs import decompress, detect, read_log, schema
from openpilot.oniq.lanechange.lever import LeverDesireHelper

STARTING = log.LaneChangeState.laneChangeStarting
PRE = log.LaneChangeState.preLaneChange
OFF = log.LaneChangeState.off
MATCH_S = 0.5


def side(direction) -> str:
  return {1: "left", 2: "right"}.get(int(getattr(direction, "raw", direction)), "none")


def segment_files(paths: list[str]) -> list[Path]:
  out = []
  for p in map(Path, paths):
    if p.is_dir():
      for name in ("rlog.zst", "rlog.bz2", "rlog", "qlog.zst", "qlog.bz2", "qlog"):
        if (p / name).exists():
          out.append(p / name)
          break
    else:
      out.append(p)

  def seg_no(path: Path) -> int:
    m = re.search(r"--(\d+)$", path.parent.name)
    return int(m.group(1)) if m else 0
  return sorted(out, key=seg_no)


def events(f: Path):
  """All events of one log; a log cut off mid-message (the last segment of a drive) gives the events before the cut."""
  try:
    yield from read_log(f)
  except Exception as e:
    data = decompress(f.read_bytes())
    it = schema(detect(data)).Event.read_multiple_bytes(data)
    n = 0
    while True:
      try:
        ev = next(it)
      except StopIteration:
        break
      except Exception:
        print(f"{f}: truncated after {n} events ({type(e).__name__})", file=sys.stderr)
        break
      n += 1
      yield ev


def replay(files: list[Path], need_torque: int = 0, lever_min_kph: float = 40):
  dh = LeverDesireHelper(need_torque=need_torque, lever_min_kph=lever_min_kph)
  carstate = None
  lat_active = False
  t0 = None
  ours, logged = [], []
  pre = {'ours': 0, 'logged': 0}
  prev_ours = prev_logged = log.LaneChangeState.off
  for f in files:
    for ev in events(f):
      which = ev.which()
      if t0 is None:
        t0 = ev.logMonoTime
      if which == "carState":
        carstate = ev.carState
      elif which == "carControl":
        lat_active = ev.carControl.latActive
      elif which == "modelV2" and carstate is not None:
        m = ev.modelV2
        desire = m.meta.desireState
        prob = desire[log.Desire.laneChangeLeft] + desire[log.Desire.laneChangeRight] if len(desire) > 7 else 0.0
        dh.update(carstate, lat_active, prob, m)
        t = (ev.logMonoTime - t0) / 1e9
        row = (t, f.parent.name, carstate.vEgo * 3.6, carstate.steeringPressed, carstate.leftBlindspot, carstate.rightBlindspot, carstate.steeringAngleDeg)
        pre['ours'] += prev_ours == OFF and dh.lane_change_state == PRE
        if prev_ours == PRE and dh.lane_change_state == STARTING:
          ours.append((*row, side(dh.lane_change_direction)))
        state = int(getattr(m.meta.laneChangeState, 'raw', m.meta.laneChangeState))
        pre['logged'] += prev_logged == OFF and state == PRE
        if prev_logged == PRE and state == STARTING:
          logged.append((*row, side(m.meta.laneChangeDirection)))
        prev_ours, prev_logged = dh.lane_change_state, state
  return ours, logged, pre


def report(ours, logged, pre, out=sys.stdout):
  def near(t, rows):
    return any(abs(t - r[0]) <= MATCH_S for r in rows)
  w = out.write
  w("route_s  segment                      side   km/h  steerP  bsdL  bsdR  angle  logged\n")
  for t, seg, kph, pressed, lb, rb, angle, s in ours:
    w(f"{t:7.1f}  {seg:<28} {s:<6} {kph:5.0f}  {pressed!s:<6}  {lb!s:<5} {rb!s:<5} {angle:5.0f}  {'yes' if near(t, logged) else 'NO (extra)'}\n")
  missed = [r for r in logged if not near(r[0], ours)]
  for t, seg, kph, pressed, lb, rb, angle, s in missed:
    w(f"{t:7.1f}  {seg:<28} {s:<6} {kph:5.0f}  {pressed!s:<6}  {lb!s:<5} {rb!s:<5} {angle:5.0f}  logged only (MISSED)\n")
  matched = sum(near(r[0], logged) for r in ours)
  w(f"\nours {len(ours)} starts, logged {len(logged)}, matched {matched}, extra {len(ours) - matched}, missed {len(missed)}\n")
  w(f"lamp requests (off -> preLaneChange): ours {pre['ours']}, logged {pre['logged']}\n")


def main():
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("paths", nargs="+")
  ap.add_argument("--need-torque", type=int, default=0, help="0 lever only (what this tool is for), 1 stock")
  ap.add_argument("--lever-min-kph", type=float, default=40)
  args = ap.parse_args()
  report(*replay(segment_files(args.paths), args.need_torque, args.lever_min_kph))


if __name__ == "__main__":
  main()
