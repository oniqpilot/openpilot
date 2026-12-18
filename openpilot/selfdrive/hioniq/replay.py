"""Build the app's frames from recorded segments, as the live bridge would, and summarise what is in them.

  python -m openpilot.selfdrive.hioniq.replay <segment dir or rlog> [...] [--json out.json] [--frames out.jsonl]

A stock v1.0 log goes through stock.replay_events (the same adapter the live bus uses); an old fork log (12.16) is read
with its own schema (oniq/compat/logs), so the pinned builder sees exactly what 12.16's bridge saw. Each segment is
built on its own; a log cut short by a power-off is read up to the cut. Read-only.
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
from typing import Any

from openpilot.oniq.body.replay import log_file


def simulated_body(events: list[Any]) -> list[Any]:
  """The hioniqBody messages bodyd would have published over these stock events (10 Hz, from their `can`)."""
  from openpilot.cereal import messaging
  from openpilot.oniq.body.bodyd import PUBLISH_HZ, build
  from openpilot.oniq.body.decode import BodyDecoder
  decoder, period, next_ns, out = BodyDecoder(), 1_000_000_000 // PUBLISH_HZ, None, []
  for event in sorted((e for e in events if e.which() == "can"), key=lambda e: e.logMonoTime):
    t = event.logMonoTime
    next_ns = t if next_ns is None else next_ns
    while next_ns < t:
      msg = build(decoder.state(next_ns), next_ns, valid=True)
      msg.logMonoTime = next_ns
      out.append(messaging.log_from_bytes(msg.to_bytes()))
      next_ns += period
    decoder.feed(event.can, t)
  return out


def read_events(path: Path, body: bool = False) -> tuple[str, list[Any]]:
  """(dialect, events) of one segment, up to a truncated tail. body: add the hioniqBody bodyd would publish (stock)."""
  from openpilot.oniq.compat.logs import FORK, decompress, detect, schema
  data = decompress(log_file(path).read_bytes())
  dialect = detect(data)
  events = []
  try:
    for event in schema(dialect).Event.read_multiple_bytes(data):
      events.append(event)
  except Exception:  # the tail of a log cut by a power-off
    pass
  if dialect != FORK:
    from openpilot.selfdrive.hioniq.stock import replay_events
    if body:
      events += simulated_body(events)
    events = replay_events(events)
  return dialect, events


def first_segment(path: Path) -> Path | None:
  """The route's first segment folder (<route>--0) for a segment folder or a log file in one; None when the folder is
  not named <route>--<n>, is the first segment itself, or is not there."""
  segment = path if path.is_dir() else path.parent
  route, sep, n = segment.name.rpartition("--")
  if not sep or not route or not n.isdigit() or n == "0":
    return None
  first = segment.parent / f"{route}--0"
  return first if first.is_dir() else None


def car_params(path: Path, events: list[Any]) -> Any:
  """The segment's carParams, else its route's first segment's (card publishes it rarely): what live reads from Params."""
  for source in (events, None):
    if source is None:
      first = first_segment(path)
      if first is None:
        return None
      source = read_events(first)[1]
    for event in source:
      if event.which() == "carParams":
        return event.carParams
  return None


def summarise(frames: list[dict]) -> dict:
  keys: collections.Counter = collections.Counter()
  car_keys: collections.Counter = collections.Counter()
  sources: collections.Counter = collections.Counter()
  for f in frames:
    keys.update(k for k, v in f.items() if v not in (None, [], {}))
    car_keys.update(k for k, v in (f.get("car") or {}).items() if v is not None)
    for c in f.get("cars") or []:
      sources[c.get("source")] += 1
  return {"frames": len(frames), "keys": dict(keys), "car": dict(car_keys), "carSources": dict(sources)}


def main(argv: list[str] | None = None) -> None:
  from openpilot.selfdrive.hioniq.hioniq_bridge.sources import sample_frames
  ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  ap.add_argument("paths", nargs="+", type=Path)
  ap.add_argument("--json", type=Path)
  ap.add_argument("--frames", type=Path, help="every frame as one JSON line")
  ap.add_argument("--body", action="store_true", help="stock logs: add the hioniqBody bodyd would publish (HioniqBody on)")
  args = ap.parse_args(argv)
  out: dict[str, Any] = {}
  sink = args.frames.open("w") if args.frames else None
  try:
    for path in args.paths:
      dialect, events = read_events(path, args.body)
      frames = []
      for frame in sample_frames(events, car_params=car_params(path, events)):
        text = frame.to_json()
        frames.append(json.loads(text))
        if sink is not None:
          sink.write(text + "\n")
      key = str(path)  # by full path: two segments' rlog.zst share a name
      out[key] = {"dialect": dialect, **summarise(frames)}
      s = out[key]
      print(f"{key} [{dialect}] frames {s['frames']}  cars {s['carSources']}")
      print(f"  car fields: {sorted(s['car'])}")
  finally:
    if sink is not None:
      sink.close()
  if args.json:
    args.json.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
  main()
