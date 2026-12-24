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
from types import SimpleNamespace

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.oniq.compat.logs import decompress, detect, read_log, schema
from openpilot.oniq.lanechange.lever import DEFAULT_MIN_KPH, LeverDesireHelper

UNKNOWN = SimpleNamespace(vEgo=0., leftBlindspot=True, rightBlindspot=True)  # no fresh carState: both sides count as occupied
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


GAP_RESET_S = 1.0  # a longer gap between model samples (missing segment): the lane-change state starts over
FRESH_S = 0.25  # an input older than this at a step is unknown (qlog carState is 10 Hz; a decimated model 5 Hz)


class Inputs:
  """carState / carControl as logged, looked up at a step's time: the newest one logged at or before it."""
  def __init__(self):
    self.cs: list[tuple[float, object]] = []
    self.lat: list[tuple[float, bool]] = []

  @staticmethod
  def at(hist, t):
    for i in range(len(hist) - 1, -1, -1):
      if hist[i][0] <= t:
        del hist[:i]  # steps only move forward
        return hist[0]
    return None

  def carstate(self, t):
    """(carState, latActive) logged at or before t, None when either is missing or older than FRESH_S."""
    cs, lat = self.at(self.cs, t), self.at(self.lat, t)
    if cs is None or lat is None or t - cs[0] > FRESH_S or t - lat[0] > FRESH_S:
      return None
    return cs[1], lat[1]


def replay(files: list[Path], need_torque: int = 0, lever_min_kph: float = DEFAULT_MIN_KPH):
  """The helper runs on a DT_MDL clock in log time whatever the log's sampling, so its timers (BSD hold, room sustain,
  timeout) follow route time. Each logged modelV2 is a step at its own time. The steps between two samples (every
  DT_MDL; one within DT_MDL / 2 of the next sample is that sample's) run when the next sample arrives, so the log is
  known on both sides of them.

  Every step uses the newest carState / carControl logged at or before it. A step between samples is a full helper
  update only when the two samples are at most FRESH_S apart and both inputs are at most FRESH_S old. Otherwise
  nothing can start: the lane-change state is left as it is, the room count restarts, and the blind-spot hold keeps
  counting. A blind spot that is not known (no fresh carState) counts as occupied. A model gap over GAP_RESET_S
  starts the lane-change state over and keeps the blind-spot holds."""
  def new_helper(old=None):
    h = LeverDesireHelper(need_torque=need_torque, lever_min_kph=lever_min_kph)
    if old is not None:
      h.gate = old.gate
    return h
  dh = new_helper()
  inputs = Inputs()
  t0 = None
  model = None  # (t, segment, modelV2, prob) of the newest sample
  ours, logged = [], []
  pre = {'ours': 0, 'logged': 0}
  prev_logged = log.LaneChangeState.off

  def row(seg, cs):
    return (seg, cs.vEgo * 3.6, cs.steeringPressed, cs.leftBlindspot, cs.rightBlindspot, cs.steeringAngleDeg)

  def step(t, model_fresh=True):
    assert model is not None
    _, seg, m, prob = model
    fresh = inputs.carstate(t)
    if fresh is None or not model_fresh:
      cs = fresh[0] if fresh is not None else None
      dh.left.clear_geometry()
      dh.right.clear_geometry()
      dh.gate.update(round(t * 1e9), UNKNOWN if cs is None else cs)
      return
    cs, lat = fresh
    before = dh.lane_change_state
    dh.update(cs, lat, prob, m, now_ns=round(t * 1e9))
    pre['ours'] += before == OFF and dh.lane_change_state == PRE
    if before == PRE and dh.lane_change_state == STARTING:
      ours.append((t, *row(seg, cs), side(dh.lane_change_direction)))

  for f in files:
    for ev in events(f):
      which = ev.which()
      if t0 is None:
        t0 = ev.logMonoTime
      t = (ev.logMonoTime - t0) / 1e9
      if which == "carState":
        inputs.cs.append((t, ev.carState))
      elif which == "carControl":
        inputs.lat.append((t, ev.carControl.latActive))
      elif which == "modelV2":
        m = ev.modelV2
        desire = m.meta.desireState
        prob = desire[log.Desire.laneChangeLeft] + desire[log.Desire.laneChangeRight] if len(desire) > 7 else 0.0
        if model is not None:
          dt = t - model[0]
          for k in range(1, max(1, round(dt / DT_MDL))):
            step(model[0] + k * DT_MDL, model_fresh=dt <= FRESH_S)
          if dt > GAP_RESET_S:
            dh = new_helper(dh)
        model = (t, f.parent.name, m, prob)
        step(t)
        state = int(getattr(m.meta.laneChangeState, 'raw', m.meta.laneChangeState))
        pre['logged'] += prev_logged == OFF and state == PRE
        if prev_logged == PRE and state == STARTING:
          cs = inputs.at(inputs.cs, t)
          logged.append((t, *(row(f.parent.name, cs[1]) if cs else (f.parent.name, 0.0, False, False, False, 0.0)),
                         side(m.meta.laneChangeDirection)))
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
  ap.add_argument("--lever-min-kph", type=float, default=DEFAULT_MIN_KPH)
  args = ap.parse_args()
  report(*replay(segment_files(args.paths), args.need_torque, args.lever_min_kph))


if __name__ == "__main__":
  main()
