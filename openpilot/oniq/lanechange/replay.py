#!/usr/bin/env python3
"""Replay a route's carState / carControl / modelV2 through LeverDesireHelper and list the lane-change starts.

  python -m openpilot.oniq.lanechange.replay <segment dir or rlog> [...] [--need-torque 0]

Open loop: the model outputs are the ones logged, so only the starts compare (preLaneChange -> laneChangeStarting).
What happens after a start depends on the desire the logged model was given. For each start it prints the route time,
side, speed, steering pressed, both blind spots, and whether the logged run (fork or stock, from modelV2.meta)
started to the same side within 0.5 s. Logged starts we do not reproduce are listed as well.
Works on fork (0.x) and stock (1.x) logs through oniq/compat.
"""
import argparse
import re
import sys
from pathlib import Path

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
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


GAP_RESET_S = 1.0  # a longer gap between model samples (missing segment): start over, the state is unknown


def replay(files: list[Path], need_torque: int = 0, lever_min_kph: float = 40):
  """The helper runs at the model rate (DT_MDL) whatever the log's sampling, so its timers (BSD hold, room sustain,
  timeout) follow log time: between two logged model samples it is stepped round(dt / DT_MDL) - 1 times on the previous
  sample's inputs (sample and hold), then once on the new sample at its own time. A qlog's 200 ms modelV2 gives 3 held
  steps and 1 new one. A gap over GAP_RESET_S starts a fresh helper."""
  def new_helper():
    return LeverDesireHelper(need_torque=need_torque, lever_min_kph=lever_min_kph)
  dh = new_helper()
  carstate = None
  lat_active = False
  t0 = None
  t_model = None
  held = None
  ours, logged = [], []
  pre = {'ours': 0, 'logged': 0}
  prev_logged = log.LaneChangeState.off

  def row(seg, cs):
    return (seg, cs.vEgo * 3.6, cs.steeringPressed, cs.leftBlindspot, cs.rightBlindspot, cs.steeringAngleDeg)

  def step(t, inputs):
    seg, cs, lat, prob, m = inputs
    before = dh.lane_change_state
    dh.update(cs, lat, prob, m)
    pre['ours'] += before == OFF and dh.lane_change_state == PRE
    if before == PRE and dh.lane_change_state == STARTING:
      ours.append((t, *row(seg, cs), side(dh.lane_change_direction)))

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
        t = (ev.logMonoTime - t0) / 1e9
        desire = m.meta.desireState
        prob = desire[log.Desire.laneChangeLeft] + desire[log.Desire.laneChangeRight] if len(desire) > 7 else 0.0
        if t_model is not None and t - t_model > GAP_RESET_S:
          dh, held = new_helper(), None
        if held is not None:
          steps = max(1, round((t - t_model) / DT_MDL))
          for k in range(1, steps):
            step(t_model + k * DT_MDL, held)
        held = (f.parent.name, carstate, lat_active, prob, m)
        step(t, held)
        t_model = t
        state = int(getattr(m.meta.laneChangeState, 'raw', m.meta.laneChangeState))
        pre['logged'] += prev_logged == OFF and state == PRE
        if prev_logged == PRE and state == STARTING:
          logged.append((t, *row(f.parent.name, carstate), side(m.meta.laneChangeDirection)))
        prev_logged = state
  return ours, logged, pre


def matches(row, rows) -> bool:
  """Same side, within MATCH_S."""
  return any(abs(row[0] - r[0]) <= MATCH_S and row[-1] == r[-1] for r in rows)


def report(ours, logged, pre, out=sys.stdout):
  w = out.write
  w("route_s  segment                      side   km/h  steerP  bsdL  bsdR  angle  logged\n")
  for r in ours:
    t, seg, kph, pressed, lb, rb, angle, s = r
    w(f"{t:7.1f}  {seg:<28} {s:<6} {kph:5.0f}  {pressed!s:<6}  {lb!s:<5} {rb!s:<5} {angle:5.0f}  {'yes' if matches(r, logged) else 'NO (extra)'}\n")
  missed = [r for r in logged if not matches(r, ours)]
  for t, seg, kph, pressed, lb, rb, angle, s in missed:
    w(f"{t:7.1f}  {seg:<28} {s:<6} {kph:5.0f}  {pressed!s:<6}  {lb!s:<5} {rb!s:<5} {angle:5.0f}  logged only (MISSED)\n")
  matched = sum(matches(r, logged) for r in ours)
  w(f"\nours {len(ours)} starts, logged {len(logged)}, matched {matched}, extra {len(ours) - matched}, missed {len(missed)}\n")
  w(f"lamp requests (off -> preLaneChange): ours {pre['ours']}, logged {pre['logged']}\n")
  return matched, len(ours) - matched, len(missed)


def main():
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("paths", nargs="+")
  ap.add_argument("--need-torque", type=int, default=0, help="0 lever only (what this tool is for), 1 stock")
  ap.add_argument("--lever-min-kph", type=float, default=40)
  args = ap.parse_args()
  report(*replay(segment_files(args.paths), args.need_torque, args.lever_min_kph))


if __name__ == "__main__":
  main()
