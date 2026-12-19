"""Replay of the turn-lamp triggers (triggers.py) and the owner (drive.py) over recorded drives.

Per route (segments in order), in log order: every modelV2 frame runs the trigger set with the newest carState /
carControl / oniqNavi, as blinkerd does; every carState frame (100 Hz) runs the owner, as card does, with the logged
lever and lamp frames, pandaStates and the newest wants. The logs carry no lamp of ours, so the owner sees the logged
lamps plus a simulated one of ours (on LAMP_ON_NS after a start, off LAMP_OFF_NS after the end, E1-A).

  gated    the triggers as on the car: only while carControl.enabled
  ungated  as if openpilot were engaged whenever in D and moving (the drives had little engaged time): a rate per hour
           of driving for each trigger, and how often it matched the driver's own blinker

Episodes: a held want, start to end. "driver" = the logged lamp on the same side (the driver's blinker; no lamp of
ours was ever lit on these drives) overlapping [start - MATCH_S, end + MATCH_S]. Driver-signal episodes are the logged
lamp episodes while moving in D; "covered" = some episode of that trigger on that side overlapped it.

  python -m openpilot.oniq.blinker.drive_replay ROUTE_SEGMENT_DIR... [--json out.json] [--only laneChange,turn,...]
"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from openpilot.oniq.blinker.drive import LAMP_ADDR, LEVER_ADDR, SPAS_PIGGYBACK, DriveOwner, Inputs
from openpilot.oniq.blinker.triggers import LEFT, RIGHT, SOURCES, Frame, Reason, Triggers

LAMP_ON_NS = 180_000_000
LAMP_OFF_NS = 860_000_000
MATCH_S = 3.0
MOVING_MS = 1.0
NAMES = {s.reason: s.param.removeprefix("OniqBlinker") for s in SOURCES}
SIDES = {LEFT: "left", RIGHT: "right"}


@dataclass
class Episode:
  reason: str
  side: str
  start: float
  end: float
  v_kph: float
  engaged: bool


@dataclass
class Run:
  enabled: set
  ungated: bool
  triggers: Triggers = field(init=False)
  owner: DriveOwner = field(default_factory=DriveOwner)
  open: dict = field(default_factory=dict)      # reason -> (side, start, v, engaged)
  episodes: list = field(default_factory=list)
  wants: tuple = ()
  lane_change_only: bool = False
  ours_on: int | None = None   # simulated lamp of ours
  ours_off: int | None = None
  ours_side: int = 0
  outputs: Counter = field(default_factory=Counter)
  masked_frames: int = 0

  def __post_init__(self):
    self.triggers = Triggers(set(self.enabled))


class Flagged:
  """a logged pandaStates as the panda would report it with the piggyback flag (none of these drives had it)"""

  def __init__(self, ps):
    self._ps = ps
    self.safetyParam = ps.safetyParam | SPAS_PIGGYBACK

  def __getattr__(self, name):
    return getattr(self._ps, name)


def route_segments(paths: list[str]) -> dict[str, list[Path]]:
  routes = defaultdict(list)
  for p in paths:
    p = Path(p)
    seg = p if p.is_dir() else p.parent
    name, _, n = seg.name.rpartition("--")
    routes[name].append((int(n), seg))
  return {r: [s for _, s in sorted(v)] for r, v in sorted(routes.items())}


def events(segments):
  from openpilot.tools.lib.logreader import LogReader
  for seg in segments:
    yield from LogReader(str(seg / "rlog.zst"))


def replay_route(segments, runs: list[Run]) -> dict:
  cs = cc = navi = panda = None
  panda_ns = 0
  t0 = None
  drive_s = moving_s = engaged_s = 0.0
  last_cs_t = None
  lamp_eps = []          # driver lamp episodes while moving in D: (side, start, end)
  lamp_open = {}
  for m in events(segments):
    w = m.which()
    t = m.logMonoTime
    t0 = t if t0 is None else t0
    if w == "carState":
      cs = m.carState
      moving = str(cs.gearShifter) == "drive" and cs.vEgo > MOVING_MS
      if last_cs_t is not None:
        dt = min((t - last_cs_t) * 1e-9, 0.1)
        drive_s += dt
        moving_s += dt if moving else 0.0
        engaged_s += dt if (cc is not None and cc.enabled) else 0.0
      last_cs_t = t
      for side, lamp in ((LEFT, cs.leftBlinker), (RIGHT, cs.rightBlinker)):
        if lamp and moving and side not in lamp_open:
          lamp_open[side] = t
        elif not lamp and side in lamp_open:
          lamp_eps.append((side, lamp_open.pop(side) * 1e-9, t * 1e-9))
      for r in runs:
        owner_step(r, t, cs, cc, panda, panda_ns)
    elif w == "carControl":
      cc = m.carControl
    elif w == "oniqNavi":
      navi = m.oniqNavi
    elif w == "pandaStates" and len(m.pandaStates):
      panda, panda_ns = m.pandaStates[0], t
    elif w == "can":
      frames = [(c.address, bytes(c.dat), c.src) for c in m.can if c.src == 0 and c.address in (LEVER_ADDR, LAMP_ADDR)]
      if frames:
        for r in runs:
          r.owner.can(t, frames)
    elif w == "modelV2" and cs is not None:
      for r in runs:
        engaged = cc is not None and cc.enabled
        if r.ungated:
          engaged = str(cs.gearShifter) == "drive" and cs.vEgo > MOVING_MS
        f = Frame(m.modelV2, cs.vEgo, engaged, navi)
        wants = r.triggers.step(f)
        r.wants = tuple(side for side, _ in wants)
        r.lane_change_only = bool(wants) and all(reason == Reason.laneChange for _, reason in wants)
        track_episodes(r, wants, t, cs.vEgo, engaged)
  end_t = (last_cs_t or 0) * 1e-9
  for side, start in lamp_open.items():
    lamp_eps.append((side, start * 1e-9, end_t))
  for r in runs:
    for reason, (side, start, v, eng) in r.open.items():
      r.episodes.append(Episode(NAMES[reason], SIDES[side], start, end_t, v, eng))
    r.open = {}
  return {"drive_h": drive_s / 3600, "moving_h": moving_s / 3600, "engaged_h": engaged_s / 3600, "lamp_episodes": lamp_eps}


def track_episodes(r: Run, wants, t, v, engaged) -> None:
  now = {reason: side for side, reason in wants}
  for reason in list(r.open):
    side, start, vmax, eng = r.open[reason]
    if now.get(reason) != side:
      r.episodes.append(Episode(NAMES[reason], SIDES[side], start, t * 1e-9, vmax * 3.6, eng))
      del r.open[reason]
    else:
      r.open[reason] = (side, start, max(vmax, v), eng or engaged)
  for reason, side in now.items():
    if reason not in r.open:
      r.open[reason] = (side, t * 1e-9, v, engaged)


def owner_step(r: Run, t, cs, cc, panda, panda_ns) -> None:
  lamps = [cs.leftBlinker, cs.rightBlinker]
  if r.ours_side:
    on = r.ours_on is not None and t >= r.ours_on and (r.ours_off is None or t < r.ours_off)
    lamps[0 if r.ours_side == 3 else 1] |= on
  fresh_panda = Flagged(panda) if panda is not None and t - panda_ns <= 500_000_000 else None
  engaged = cc is not None and cc.enabled
  if r.ungated:
    engaged = str(cs.gearShifter) == "drive" and cs.vEgo > MOVING_MS
  prev = r.owner.state
  blink = r.owner.step(Inputs(t, tuple(lamps), cs.canValid, str(cs.gearShifter) == "drive", engaged, r.wants,
                              fresh_panda, panda_ns, r.lane_change_only))
  r.outputs[blink] += 1
  r.masked_frames += any(r.owner.masks)
  if blink and prev != "on":
    r.ours_side, r.ours_on, r.ours_off = blink, t + LAMP_ON_NS, None
  if not blink and prev == "on" and r.ours_side and r.ours_off is None:
    r.ours_off = t + LAMP_OFF_NS


def summarize(runs: dict[str, Run], meta: list[dict]) -> dict:
  hours = sum(x["moving_h"] for x in meta)
  lamp_eps = [e for x in meta for e in x["lamp_episodes"]]
  out = {"drive_h": round(sum(x["drive_h"] for x in meta), 3), "moving_h": round(hours, 3),
         "engaged_h": round(sum(x["engaged_h"] for x in meta), 3),
         "driver_lamp_episodes": Counter(SIDES[s] for s, _, _ in lamp_eps)}
  for name, r in runs.items():
    per = {}
    for reason in sorted({e.reason for e in r.episodes} | {NAMES[x] for x in r.enabled}):
      eps = [e for e in r.episodes if e.reason == reason]
      matched = [e for e in eps if any(SIDES[s] == e.side and a - MATCH_S <= e.end and b + MATCH_S >= e.start
                                       for s, a, b in lamp_eps)]
      covered = [ep for ep in lamp_eps if any(SIDES[ep[0]] == e.side and ep[1] - MATCH_S <= e.end and ep[2] + MATCH_S >= e.start
                                              for e in eps)]
      per[reason] = {
        "episodes": len(eps), "per_moving_hour": round(len(eps) / hours, 1) if hours else None,
        "sides": dict(Counter(e.side for e in eps)), "with_driver_lamp": len(matched),
        "without_driver_lamp": len(eps) - len(matched), "without_per_moving_hour": round((len(eps) - len(matched)) / hours, 1) if hours else None,
        "driver_lamps_covered": f"{len(covered)}/{len(lamp_eps)}",
        "duration_s_p50": round(sorted(e.end - e.start for e in eps)[len(eps) // 2], 2) if eps else None,
        "examples": [{"side": e.side, "start": round(e.start, 2), "dur": round(e.end - e.start, 2), "kph": round(e.v_kph),
                      "driver": e in matched} for e in eps[:12]],
      }
    owner_events = Counter((e["action"], e.get("why") or e.get("reason") or "") for e in r.owner.events)
    out[name] = {"enabled": sorted(NAMES[x] for x in r.enabled), "triggers": per,
                 "owner": {"frames": dict(r.outputs), "masked_frames": r.masked_frames, "latched": r.owner.latched,
                           "events": {f"{a}: {w}" if w else a: n for (a, w), n in owner_events.most_common()}}}
  return out


def navi_replay(prefixes: list[str]) -> dict:
  """Trigger d on drives without oniqNavi in the log (the fork drives with guided turns): navid's receiver over raw CAN,
  its output through messages.fill into the navi source and its hold, as blinkerd runs it (engaged assumed). Ground
  truth: the lamp bits of 0x413 (bus 0) and the lever 0x3C1 from the same CAN."""
  from openpilot.cereal import messaging
  from openpilot.oniq.navi.messages import fill
  from openpilot.oniq.navi.replay import read_log, segments
  from openpilot.oniq.navi.navid import can_strings
  from openpilot.oniq.navi.receiver import NaviReceiver
  from openpilot.oniq.blinker.drive import parse_lever
  from openpilot.oniq.blinker.triggers import Hold, navi
  src = next(s for s in SOURCES if s.param == "OniqBlinkerNavi")
  out = {}
  for prefix in prefixes:
    rx, hold = NaviReceiver(), Hold(src.on_s, src.off_s)
    eps, lamp_eps, lamp_open, lamp_last, lever_eps = [], [], {}, {}, []
    cur, last_t, last_model_t, pending, moving_s = None, None, None, [], 0.0
    for path in segments(prefix):
      try:
        evs = sorted(read_log(path).events, key=lambda e: e.logMonoTime)
      except Exception as e:
        print(f"skip {path}: {e}")
        continue
      for ev in evs:
        w, t = ev.which(), ev.logMonoTime
        if w == "can":
          pending.append(ev)
          for c in ev.can:
            if c.src != 0 or len(c.dat) != 8:
              continue
            if c.address == LAMP_ADDR:
              for side, bit in ((LEFT, 0x08), (RIGHT, 0x20)):
                if c.dat[7] & bit:
                  lamp_open.setdefault(side, t * 1e-9)
                  lamp_last[side] = t * 1e-9
                elif side in lamp_open and t * 1e-9 - lamp_last[side] > 1.0:  # dark for longer than a flash gap
                  lamp_eps.append((side, lamp_open.pop(side), lamp_last[side]))
            elif c.address == LEVER_ADDR:
              lever = parse_lever(bytes(c.dat))
              if lever is not None and lever.active:
                lever_eps.append(t * 1e-9)
        elif w == "carState":
          rx.feed(can_strings(pending))
          pending = []
          v = ev.carState.vEgo
          dt = (t - last_t) * 1e-9 if last_t is not None else 0.0
          last_t = t
          moving_s += dt if v > MOVING_MS else 0.0
          o = rx.step(v, dt)
          if last_model_t is not None and t - last_model_t < 50_000_000:
            continue  # blinkerd runs at 20 Hz
          last_model_t = t
          msg = messaging.new_message("oniqNavi")
          fill(msg.oniqNavi, o, t)
          side = hold.update(navi(Frame(None, v, True, msg.oniqNavi)))
          dist = o.turn[1] if o.turn is not None else None
          if side and (cur is None or cur["side"] != SIDES[side]):
            cur = {"side": SIDES[side], "start": t * 1e-9, "first_m": dist, "kph": round(v * 3.6), "end": t * 1e-9, "last_m": dist}
            eps.append(cur)
          elif side and cur is not None:
            cur.update(end=t * 1e-9, last_m=dist if dist is not None else cur["last_m"])
          elif not side:
            cur = None
    for side, start in lamp_open.items():
      lamp_eps.append((side, start, (last_t or 0) * 1e-9))
    for e in eps:
      e["driver_lamp"] = any(SIDES[s] == e["side"] and a - MATCH_S <= e["end"] and b + MATCH_S >= e["start"] for s, a, b in lamp_eps)
      e["first_s"] = round(e["first_m"] / (e["kph"] / 3.6), 1) if e["first_m"] is not None and e["kph"] > 0 else None
    out[prefix.rsplit("/", 1)[-1]] = {"moving_h": round(moving_s / 3600, 3), "episodes": eps,
                                      "driver_lamp_episodes": len(lamp_eps),
                                      "driver_lamps_covered": sum(any(e["side"] == SIDES[s] and a - MATCH_S <= e["end"] and b + MATCH_S >= e["start"]
                                                                      for e in eps) for s, a, b in lamp_eps)}
  return out


def main(argv=None):
  ap = argparse.ArgumentParser()
  ap.add_argument("segments", nargs="+")
  ap.add_argument("--json", type=Path)
  ap.add_argument("--navi", action="store_true", help="the arguments are route prefixes for navi_replay")
  args = ap.parse_args(argv)
  if args.navi:
    res = navi_replay(args.segments)
    print(json.dumps(res, indent=1, default=str))
    if args.json:
      args.json.write_text(json.dumps(res, indent=1, default=str))
    return 0
  every = {s.reason for s in SOURCES}
  configs = {"off": (set(), False), "gated": (every, False), "ungated": (every, True)}
  totals = {name: Run(*cfg) for name, cfg in configs.items()}
  meta = []
  for route, segs in route_segments(args.segments).items():
    runs = {name: Run(*cfg) for name, cfg in configs.items()}  # card and blinkerd restart every onroad session
    meta.append(replay_route(segs, list(runs.values())))
    for name, r in runs.items():
      t = totals[name]
      t.episodes += r.episodes
      t.outputs.update(r.outputs)
      t.masked_frames += r.masked_frames
      t.owner.events += r.owner.events
      t.owner.latched = "; ".join(x for x in (t.owner.latched, r.owner.latched) if x)
    print(route, {k: round(v, 3) for k, v in meta[-1].items() if k.endswith("_h")}, flush=True)
  res = summarize(totals, meta)
  print(json.dumps(res, indent=1, default=str))
  if args.json:
    args.json.write_text(json.dumps(res, indent=1, default=str))
  off = totals["off"]
  return 0 if set(off.outputs) <= {0} and off.masked_frames == 0 else 1


if __name__ == "__main__":
  raise SystemExit(main())
