#!/usr/bin/env python3
"""Replay drives through the lane-centre shadow estimator and set its estimate beside the drive's known bias.

  python -m openpilot.oniq.lanecenter.replay ROUTE [ROUTE ...] [--segments 11-21] [--cache DIR] [--jobs 8] [--json OUT]

ROUTE is a route prefix: <dir>/<dongle-less route name>, e.g. .work/replay-data/00000009--4bd06ef916; its segments are
the <prefix>--<n> directories (rlog: qlogs carry almost no CAN, so no camera lines). Fork (0.x) and stock (1.x) logs
both read through oniq/compat.

Open loop: the logged drive is fed frame by frame through the same build_frame + LaneCenterShadow the daemon runs,
with each input the newest logged at or before the model frame, absent when that newest one is marked invalid (as
the daemon reads SubMaster.valid). Per route it prints
  known bias   median model offset on openpilot-steered straights (report section 3 filter: >= 20 km/h, both lines
               >= 0.8, width 2.7-4.3 m, no blinker or lane change, latActive, no steeringPressed, |curvature| < 0.001),
               with the camera's median on the same frames
  anchor       frames that meet the report's section 6 shadow filter (40-100 km/h, lines >= 0.9 and std <= 0.2, both
               curvatures < 0.001, camera geometry good, |camera - model| <= 10 cm): reproduces the report's counts
  gate         frames per first failing reason, 1 s windows accepted / rejected, runs
  estimate     the learner from zero at the end of the route, its standard error, whether confident, proposed trim
and with --chain the same learner carried route to route in the order given (persistence through Params, no decay).
"""
import argparse
import gzip
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from openpilot.oniq.compat.view import SERVICE_RENAMES
from openpilot.oniq.lanecenter import oem as oem_mod
from openpilot.oniq.lanecenter.estimator import LaneCenterShadow, Learner, model_offset
from openpilot.oniq.lanecenter.messages import build_frame, enum_int
from openpilot.oniq.lanechange.replay import events

NS = 1e-9


# ---------------------------------------------------------------- extraction

KINDS = ("model", "cs", "cc", "cal", "can")
CACHE_VERSION = "v2"  # v1 was pickle and is never read


def _model(m) -> dict:
  return {"laneLines": [{"x": list(ln.x), "y": list(ln.y)} for ln in list(m.laneLines)[:3]],
          "laneLineProbs": list(m.laneLineProbs), "laneLineStds": list(m.laneLineStds),
          "action": {"desiredCurvature": float(m.action.desiredCurvature)},
          "meta": {"laneChangeState": enum_int(m.meta.laneChangeState)}}


def extract(path: Path) -> list[list]:
  """The few fields this tool needs, as [t, kind, valid, payload] sorted by log time (kinds: KINDS; valid is the
  event's Event.valid). Plain JSON values only, so a cached extract is exactly the extract."""
  out = []
  for ev in events(path):
    w = SERVICE_RENAMES.get(ev.which(), ev.which())  # fork logs name some services differently (same ordinal)
    t, valid = ev.logMonoTime * NS, bool(ev.valid)
    if w == "modelV2":
      out.append([t, "model", valid, _model(ev.modelV2)])
    elif w == "carState":
      cs = ev.carState
      out.append([t, "cs", valid, {"vEgo": float(cs.vEgo), "steeringPressed": bool(cs.steeringPressed),
                                   "leftBlinker": bool(cs.leftBlinker), "rightBlinker": bool(cs.rightBlinker)}])
    elif w == "carControl":
      out.append([t, "cc", valid, {"latActive": bool(ev.carControl.latActive)}])
    elif w == "extrinsicsCalibration":
      cal = getattr(ev, ev.which())
      out.append([t, "cal", valid, {"calStatus": enum_int(cal.calStatus), "rpyCalib": [float(x) for x in cal.rpyCalib]}])
    elif w == "can":
      for c in ev.can:
        if c.address == oem_mod.ADDR:
          out.append([t, "can", valid, [int(c.src), bytes(c.dat).hex()]])
  out.sort(key=lambda r: r[0])
  return out


# The shape of each kind's payload, as extract() writes it: a dict has exactly these keys, [x] is a list of x, and a
# number is a JSON float (extract() writes every one through float(), so an integer there, which may not even fit a
# float, is not ours).
_NUM, _ARR = "num", ["num"]
PAYLOAD = {
  "model": {"laneLines": [{"x": _ARR, "y": _ARR}], "laneLineProbs": _ARR, "laneLineStds": _ARR,
            "action": {"desiredCurvature": _NUM}, "meta": {"laneChangeState": int}},
  "cs": {"vEgo": _NUM, "steeringPressed": bool, "leftBlinker": bool, "rightBlinker": bool},
  "cc": {"latActive": bool},
  "cal": {"calStatus": int, "rpyCalib": _ARR},
}


def _fits(v, shape) -> bool:
  if shape == _NUM:
    return isinstance(v, float)
  if shape is int:
    return isinstance(v, int) and not isinstance(v, bool)
  if shape is bool:
    return isinstance(v, bool)
  if isinstance(shape, list):
    return isinstance(v, list) and all(_fits(x, shape[0]) for x in v)
  return isinstance(v, dict) and v.keys() == shape.keys() and all(_fits(v[k], shape[k]) for k in shape)


def _can_ok(p) -> bool:
  if not (isinstance(p, list) and len(p) == 2 and _fits(p[0], int) and isinstance(p[1], str)):
    return False
  try:
    bytes.fromhex(p[1])
  except ValueError:
    return False
  return True


def _well_formed(recs) -> bool:
  """Every record is [t, kind, valid, payload] with the payload extract() writes for that kind."""
  if not isinstance(recs, list):
    return False
  for r in recs:
    if not (isinstance(r, list) and len(r) == 4 and isinstance(r[0], float) and r[1] in KINDS and isinstance(r[2], bool)):
      return False
    if not (_can_ok(r[3]) if r[1] == "can" else _fits(r[3], PAYLOAD[r[1]])):
      return False
  return True


def extract_cached(path: Path, cache: Path | None) -> list[list]:
  """extract(), kept as gzipped JSON in `cache`. Reading a cache file runs no code (JSON, never pickle); a file that is
  unreadable or not an extract is a miss and is rewritten. Each writer uses its own temporary file, then an atomic
  rename, so concurrent replays of one segment cannot trip over each other. A hit must have exactly the record shape
  extract() writes (_well_formed), so a hand-made or damaged entry is rebuilt from the log instead of reaching
  build_frame."""
  if cache is None:
    return extract(path)
  st = path.stat()
  key = hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{CACHE_VERSION}".encode()).hexdigest()[:16]
  f = cache / f"{path.parent.name}-{key}.json.gz"
  try:
    recs = json.loads(gzip.decompress(f.read_bytes()))
    if _well_formed(recs):
      return recs
  except Exception:  # missing, unreadable, truncated, bad gzip or DEFLATE (zlib.error), bad JSON: all a miss
    pass
  recs = extract(path)
  cache.mkdir(parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=cache, prefix=f.name + ".", suffix=".tmp")
  try:
    with os.fdopen(fd, "wb") as out:
      out.write(gzip.compress(json.dumps(recs, separators=(",", ":")).encode(), compresslevel=3))
    os.replace(tmp, f)
  except BaseException:
    Path(tmp).unlink(missing_ok=True)
    raise
  return recs


def _ns(x):
  """JSON payload -> the attribute access build_frame uses on capnp readers."""
  if isinstance(x, dict):
    return SimpleNamespace(**{k: _ns(v) for k, v in x.items()})
  if isinstance(x, list):
    return [_ns(v) for v in x]
  return x


def segment_logs(prefix: str, segments: set[int] | None = None) -> list[Path]:
  base = Path(prefix)
  out = []
  for d in base.parent.glob(base.name + "--*"):
    m = re.fullmatch(re.escape(base.name) + r"--(\d+)", d.name)
    if not m or (segments is not None and int(m.group(1)) not in segments):
      continue
    for name in ("rlog.zst", "rlog.bz2", "rlog"):
      if (d / name).exists():
        out.append((int(m.group(1)), d / name))
        break
  return [p for _, p in sorted(out)]


# ---------------------------------------------------------------- descriptive filters (the report's)

def op_straight(f, offset: float) -> bool:
  """Report section 3: openpilot steering a straight with both lines seen."""
  if not (f.inputs_age <= 0.1 and f.lat_active and not f.steering_pressed and not f.blinker and not f.lane_change):
    return False
  if not (f.v_ego >= 20 / 3.6 and min(f.left_prob, f.right_prob) >= 0.8 and math.isfinite(offset)):
    return False
  return 2.7 <= float(f.right_y[0] - f.left_y[0]) <= 4.3 and abs(f.model_curvature) < 1e-3


def anchor(f, offset: float) -> bool:
  """Report section 6: the shadow probe's frame filter (no holds, windows or counter check)."""
  if not op_straight(f, offset) or not (40 / 3.6 <= f.v_ego <= 100 / 3.6):
    return False
  if min(f.left_prob, f.right_prob) < 0.9 or max(f.left_std, f.right_std) > 0.2:
    return False
  o = f.oem
  if o is None or not (0 <= f.t - o.t <= oem_mod.FRESH_S):
    return False
  if o.left_quality not in oem_mod.QUALITY_OK or o.right_quality not in oem_mod.QUALITY_OK or o.left_departure or o.right_departure:
    return False
  return 2.7 < o.width < 4.3 and abs(o.curvature) < 1e-3 and abs(o.offset - offset) <= 0.10


# ---------------------------------------------------------------- replay

@dataclass
class RouteResult:
  name: str
  segments: int = 0
  frames: int = 0
  known: list[float] = field(default_factory=list)
  known_oem: list[float] = field(default_factory=list)
  anchor: list[float] = field(default_factory=list)
  reasons: Counter = field(default_factory=Counter)
  windows: Counter = field(default_factory=Counter)
  trace: list[tuple] = field(default_factory=list)  # (route s, estimate, se, n, trim) per accepted window
  learner: Learner | None = None
  bad_crc: int = 0


def replay_records(name: str, segs: list[list[list]], learner: Learner | None = None) -> RouteResult:
  core = LaneCenterShadow(learner)
  dec = oem_mod.OemDecoder()
  res = RouteResult(name, segments=len(segs))
  last: dict[str, tuple] = {}  # kind -> (t, payload) of the newest message, (None, None) when it was marked invalid
  t0 = None
  for recs in segs:
    for t, kind, valid, p in recs:
      if kind == "can":
        if valid:  # the daemon skips an invalid can event the same way
          dec.feed(oem_mod.ADDR, bytes.fromhex(p[1]), p[0], t)
        continue
      if kind != "model":
        last[kind] = (t, _ns(p)) if valid else (None, None)
        continue
      t0 = t if t0 is None else t0
      args = []
      for k in ("cs", "cc", "cal"):
        tk, pk = last.get(k, (None, None))
        args += [pk, tk]
      f = build_frame(_ns(p), t, *args, dec.latest, model_valid=valid)
      out = core.step(f)
      res.frames += 1
      res.reasons[out.reason] += 1
      if out.window != "none":
        res.windows[out.window] += 1
      if out.window == "accepted":
        res.trace.append((round(t - t0, 2), out.estimate, out.estimate_se, out.windows, out.proposed_trim))
      off = model_offset(f)
      if op_straight(f, off):
        res.known.append(off)
        o = f.oem
        if o is not None and oem_mod.problem(o, f.t) is None:
          res.known_oem.append(o.offset)
      if anchor(f, off):
        res.anchor.append(off)
  res.learner = core.learner
  res.bad_crc = dec.bad_crc
  return res


def _cm(x: float | None) -> str:
  """A value already in cm, signed, or - when there is none."""
  return "-" if x is None or not math.isfinite(x) else f"{x:+.1f}"


def _median(xs) -> float | None:
  return float(np.median(xs)) if len(xs) else None


def summary(r: RouteResult) -> dict:
  L = r.learner or Learner()
  return {
    "route": r.name, "segments": r.segments, "model_frames": r.frames,
    "known_bias_cm": None if not r.known else round(100 * _median(r.known), 2), "known_n": len(r.known),
    "known_oem_cm": None if not r.known_oem else round(100 * _median(r.known_oem), 2), "known_oem_n": len(r.known_oem),
    "anchor_frames": len(r.anchor), "anchor_median_cm": None if not r.anchor else round(100 * _median(r.anchor), 2),
    "eligible_frames": r.reasons.get("ok", 0), "reasons": dict(r.reasons.most_common()), "windows": dict(r.windows),
    "estimate_cm": round(100 * L.mean, 2), "estimate_oem_cm": round(100 * L.mean_oem, 2),
    "se_cm": None if not math.isfinite(L.se) else round(100 * L.se, 2), "n_windows": round(L.n, 1), "runs": L.runs,
    "valid_s": round(L.valid_seconds, 1), "confident": L.confident, "proposed_trim_cm": round(100 * L.trim, 2),
    "resets": L.resets, "bad_crc": r.bad_crc,
  }


def print_summary(s: dict, label: str = "") -> None:
  top = ", ".join(f"{k} {v}" for k, v in list(s["reasons"].items())[:9])
  lines = [
    f"{s['route']}{label}: {s['segments']} segments, {s['model_frames']} model frames, bad CRC {s['bad_crc']}",
    f"  known bias   model {_cm(s['known_bias_cm'])} cm (n={s['known_n']}), camera {_cm(s['known_oem_cm'])} cm (n={s['known_oem_n']})",
    f"  anchor       {s['anchor_frames']} frames, median {_cm(s['anchor_median_cm'])} cm",
    f"  gate         eligible {s['eligible_frames']}; first failing: {top}",
    f"  windows      {s['windows'] or '{}'}; runs {s['runs']}, valid {s['valid_s']} s",
    f"  estimate     {_cm(s['estimate_cm'])} cm (camera {_cm(s['estimate_oem_cm'])}), se {s['se_cm']} cm, n {s['n_windows']}",
    f"               confident {s['confident']}, proposed trim {_cm(s['proposed_trim_cm'])} cm, resets {s['resets']}",
  ]
  print("\n".join(lines))


def parse_segments(spec: str | None) -> set[int] | None:
  if not spec:
    return None
  out: set[int] = set()
  for part in spec.split(","):
    a, _, b = part.partition("-")
    out.update(range(int(a), int(b or a) + 1))
  return out


def main(argv: list[str] | None = None) -> None:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("routes", nargs="+", help="route prefixes; ROUTE:SEGMENTS limits segments, e.g. prefix:11-21")
  ap.add_argument("--cache", type=Path, help="directory for per-segment extracts (fast reruns)")
  ap.add_argument("--jobs", type=int, default=4)
  ap.add_argument("--chain", action="store_true", help="also carry one learner through the routes in order")
  ap.add_argument("--json", type=Path, help="write the summaries (and traces) here")
  args = ap.parse_args(argv)

  plan = []  # (label, files) in the order given; kept by position, so two selections of one route stay two inputs
  for spec in args.routes:
    prefix, _, segs = spec.partition(":") if re.search(r":\d", spec) else (spec, "", "")
    files = segment_logs(prefix, parse_segments(segs))
    if not files:
      sys.exit(f"no rlog segments for {spec}")
    plan.append((Path(prefix).name + (f":{segs}" if segs else ""), files))

  flat = [f for _, files in plan for f in files]
  with ProcessPoolExecutor(args.jobs) as ex:
    done = iter(list(ex.map(extract_cached, flat, [args.cache] * len(flat))))
  extracted = [[next(done) for _ in files] for _, files in plan]

  out = {"routes": [], "chain": []}
  for (name, _), segs in zip(plan, extracted, strict=True):
    r = replay_records(name, segs)
    s = summary(r)
    print_summary(s)
    out["routes"].append({**s, "trace": r.trace})
  if args.chain:
    print("\nchained (one learner through the routes in order, saved and loaded between them):")
    learner = None
    now = 0.0
    for (name, _), segs in zip(plan, extracted, strict=True):
      if learner is not None:
        learner = Learner.from_dict(json.loads(json.dumps(learner.to_dict(now))), now)
      r = replay_records(name, segs, learner)
      learner = r.learner
      s = summary(r)
      print_summary(s, " (chained)")
      out["chain"].append({**s, "trace": r.trace})
  if args.json:
    args.json.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
  main()
