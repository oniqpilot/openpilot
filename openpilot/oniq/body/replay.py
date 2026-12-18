"""Run the body decoder over recorded segments and print every change of the decoded state, at bodyd's 10 Hz.

  python -m openpilot.oniq.body.replay <segment dir or rlog> [...] [--json out.json]

A segment directory reads its rlog.zst (else qlog.zst). Only `can` events are read, and Event.can and CanData are the
same in the fork and stock schemas, so either dialect works. A log cut short by a power-off is read up to the cut.
Read-only; nothing is written but the optional JSON summary.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from openpilot.oniq.body.bodyd import PUBLISH_HZ
from openpilot.oniq.body.decode import FIELDS, BodyDecoder, BodyReading


def log_file(path: Path) -> Path:
  if path.is_dir():
    for name in ("rlog.zst", "rlog.bz2", "rlog", "qlog.zst", "qlog.bz2", "qlog"):
      if (path / name).exists():
        return path / name
    raise FileNotFoundError(f"no rlog or qlog in {path}")
  return path


def can_events(path: Path) -> list:
  """The file's `can` events in time order, up to a truncated tail."""
  import capnp
  from openpilot.cereal import log as stock_log
  from openpilot.oniq.compat.logs import decompress
  data = decompress(log_file(path).read_bytes())
  events = []
  try:
    for event in stock_log.Event.read_multiple_bytes(data):
      try:
        which = event.which()
      except capnp.KjException:  # a fork-only union member (12.16 driverAssistance): not a `can` event, read on
        continue
      if which == "can":
        events.append(event)
  except Exception:  # the tail of a log cut by a power-off
    pass
  return sorted(events, key=lambda e: e.logMonoTime)


def label(path: Path) -> str:
  """What the JSON calls an input: a segment folder by its name, a log in a <route>--<n> folder as <folder>/<file>,
  any other log file by its path as given (two loose files in one folder stay apart)."""
  if path.is_dir():
    return path.name
  route, sep, n = path.parent.name.rpartition("--")
  if sep and route and n.isdigit():
    return f"{path.parent.name}/{path.name}"
  return str(path)


def replay(paths: list[Path]) -> dict:
  decoder = BodyDecoder()
  period = 1_000_000_000 // PUBLISH_HZ
  changes: list[dict] = []
  seen: dict[str, set] = {name: set() for name in FIELDS}
  ticks = known_ticks = 0
  last: BodyReading | None = None
  start_ns = next_ns = None
  for path in paths:
    segment = label(path)
    for event in can_events(path):
      t = event.logMonoTime
      if start_ns is None:
        start_ns, next_ns = t, t + period
      # the ticks before this batch see only what came before it, as bodyd's would
      while next_ns is not None and next_ns < t:
        state = decoder.state(next_ns)
        ticks += 1
        known_ticks += any(v is not None for v in asdict(state).values())
        for name, value in asdict(state).items():
          seen[name].add(None if value is None else round(value, 3) if isinstance(value, float) else value)
        if state != last:
          diff = {k: v for k, v in asdict(state).items() if last is None or getattr(last, k) != v}
          changes.append({"t": round((next_ns - start_ns) / 1e9, 2), "segment": segment, **diff})
          last = state
        next_ns += period
      decoder.feed(event.can, t)
  return {"ticks": ticks, "ticks_with_any_known": known_ticks, "changes": changes,
          "values": {k: sorted(v, key=lambda x: (x is None, str(x))) for k, v in seen.items()}}


def main(argv: list[str] | None = None) -> None:
  ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  ap.add_argument("paths", nargs="+", type=Path)
  ap.add_argument("--json", type=Path)
  args = ap.parse_args(argv)
  out = replay(args.paths)
  print(f"ticks {out['ticks']} (any field known: {out['ticks_with_any_known']}), changes {len(out['changes'])}")
  for name, values in out["values"].items():
    print(f"  {name}: {values}")
  for change in out["changes"]:
    print("  " + json.dumps(change, separators=(",", ":")))
  if args.json:
    args.json.write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
  main()
