#!/usr/bin/env python3
"""Replay 12.16 drives through the stock longitudinal planner: pack off against the pristine planner, and pack on.

  .venv/bin/python -m openpilot.oniq.long.replay --bits 0x77 --list segs.txt [--jobs 8] [--json out.json] [SEG ...]

SEG is a segment directory holding rlog.zst (fork 0.x logs, read through oniq/compat). Open loop: every logged modelV2
frame steps three planners on the newest logged inputs (alive: logged in the last second; valid: the event's flag):
  pristine  longitudinal_planner.py as of BASE (s-integrate, before the hook), loaded from git
  off       this checkout's planner, OniqLongPack unset (an empty params prefix): must equal pristine exactly
            (aTarget, shouldStop, source, speeds / accels / jerks) on every frame
  on        this checkout's planner with the pack of --bits, built as plannerd builds it (LongPack.create: none when the
            recorded carParams has no openpilot longitudinal); navi read from the fork carState (oniq/compat/fork_long.py),
            none while that carState is invalid or older than a second, as the live oniqNavi read
A segment with no complete planner frame is an error; the exit code is 1 on any error, a nonzero tripwire, no frame
compared, or --bits with planner features where no segment ran the pack.
Per segment and summed:
  off_mismatch      frames where off != pristine (must be 0)
  lower_violation   frames where the lowest candidate after the pack is above the lowest stock candidate. 0 by
                    construction (append + min); kept as a tripwire for a later change. lower_acted: frames it lowered
  on_above_off      frames where the on planner's aTarget is above the off planner's: the per-frame lowering feeds the
                    planner's state, so after a slowdown it can plan more than an unpacked planner at that moment
  cap_vs_1216       engaged frames where the pack's candidate set the plan: our aTarget and the one 12.16 itself sent
                    (its logged longitudinalPlan), median / p5 / frames below -1.0 m/s^2 each
  a_range           min / max of the on planner's aTarget (inside the panda's [-3.5, 2.0])
  caps              per source: moving frames with that cap below the cruise speed (would act), engaged ones apart,
                    lowest cap, and the cap candidate's lowest accel
  vision_vs_1216    our vision curve speed against 12.16's own (its navigation message, oniq/compat/fork_long.py) where 12.16's was below 150 km/h
  navi_vs_1216      our factory-navi target against 12.16's merged target where 12.16's source was a factory-navi one
What it cannot show: closed loop. The logged speed is 12.16's, so a cap that would have slowed the car is followed by
frames the real car drove faster; counts are "would act" frames, not a drive.
"""
import argparse
import json
import os
import subprocess
import sys
import types
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.oniq.compat.fork_long import carrot_targets, navi_input, planner_input
from openpilot.oniq.compat.logs import read_log
from openpilot.oniq.long import flags
from openpilot.oniq.long.carrot import NO_LIMIT_KPH
from openpilot.oniq.long.pack import LongPack, clu_ratio

BASE = "5632f783c"  # feature/s-integrate the pack branched from
PLANNER_PATH = "openpilot/selfdrive/controls/lib/longitudinal_planner.py"
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
NEEDED = ("carState", "selfdriveState", "controlsState", "radarState", "modelV2", "vehicleParameters")
ALIVE_NS = 1e9
NAVI_SOURCES_1216 = {"hda": "camera", "hda_section": "section", "hda_bump": "bump", "school": "school",
                     "hda_ramp": "ramp", "hda_curve": "curve"}
A_LO, A_HI = -3.5, 2.0
VISION_COMPARE_KPH = 150.  # compare vision speeds where 12.16 had an actual curve (no-curve values run 150-250)


def pristine_planner_module():
  src = subprocess.run(["git", "-C", REPO, "show", f"{BASE}:{PLANNER_PATH}"], capture_output=True, text=True, check=True).stdout
  assert "oniq" not in src, "BASE already has the hook"
  mod = types.ModuleType("pristine_longitudinal_planner")
  exec(compile(src, f"{BASE}:{PLANNER_PATH}", "exec"), mod.__dict__)
  return mod


class Sm:
  """The parts of SubMaster the planner and the pack read."""

  def __init__(self):
    self.data, self.logMonoTime, self.valid, self.alive = {}, {}, {}, {}

  def __getitem__(self, name):
    return self.data[name]

  def all_checks(self, names=None):
    return all(self.valid.get(n, False) and self.alive.get(n, False) for n in (names or self.data))


def _plan(p):
  return (float(p.output_a_target), bool(p.output_should_stop), int(p.mpc.source),
          p.v_desired_trajectory.tobytes(), p.a_desired_trajectory.tobytes(), p.j_desired_trajectory.tobytes())


class _Cap:
  def __init__(self):
    self.moving = self.engaged = 0
    self.lowest = NO_LIMIT_KPH
    self.a_min = 0.

  def add(self, kph, engaged, a_cap):
    self.moving += 1
    self.engaged += int(engaged)
    self.lowest = min(self.lowest, kph)
    if a_cap is not None:
      self.a_min = min(self.a_min, a_cap)


def _agree(ours, theirs):
  d = np.abs(np.array(ours) - np.array(theirs)) if ours else np.array([])
  return {"frames": int(d.size), "median_abs_kph": round(float(np.median(d)), 2) if d.size else None,
          "within_5kph": round(float((d <= 5).mean()), 3) if d.size else None}


def replay_segment(seg: str, bits: int) -> dict:
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  log = read_log(os.path.join(seg, "rlog.zst"))
  cp = next(e.carParams for e in log.events if e.which() == "carParams")
  CP = SimpleNamespace(openpilotLongitudinalControl=bool(cp.openpilotLongitudinalControl),
                       longitudinalActuatorDelay=cp.longitudinalActuatorDelay)
  with OpenpilotPrefix():  # empty params: OniqLongPack reads as its default, 0
    off = LongitudinalPlanner(CP)
  assert off.long_pack is None
  pristine = pristine_planner_module().LongitudinalPlanner(CP)
  with OpenpilotPrefix():
    on = LongitudinalPlanner(CP)
  navi_now = {"inp": None}

  def navi(sm):
    return navi_now["inp"] if sm.valid["carState"] and sm.alive["carState"] else None
  on.long_pack = LongPack.create(CP, DT_MDL, params=SimpleNamespace(get=lambda key: bits), publish=False, navi=navi)

  lower = {"violation": 0, "acted": 0}
  if on.long_pack is not None:
    apply = on.long_pack.apply

    def checked(planner, sm, candidates, v_cruise, reset_state):
      out = apply(planner, sm, candidates, v_cruise, reset_state)
      lo_in, lo_out = min(c[0] for c in candidates), min(c[0] for c in out)
      lower["violation"] += int(lo_out > lo_in + 1e-9)
      lower["acted"] += int(lo_out < lo_in - 1e-9)
      return out
    on.long_pack.apply = checked

  sm = Sm()
  frames = off_mismatch = engaged_frames = on_above_off = 0
  cap_pairs = ([], [])
  logged_a = None
  a_on = []
  caps: dict[str, _Cap] = defaultdict(_Cap)
  vision_pairs, navi_pairs = ([], []), ([], [])
  sources_1216: Counter = Counter()
  last_carrot = None
  for e in log.events:
    if e.which() == "longitudinalPlan":
      logged_a = float(e.longitudinalPlan.aTarget)
      continue
    ct = carrot_targets(e)
    if ct is not None:
      last_carrot = ct
      continue
    got = planner_input(e)
    if got is None:
      continue
    name, msg = got
    sm.data[name], sm.logMonoTime[name], sm.valid[name] = msg, e.logMonoTime, e.valid
    if name == "carState" and on.long_pack is not None and on.long_pack.navi is not None:
      navi_now["inp"] = navi_input(msg)
    if name != "modelV2" or any(n not in sm.data for n in NEEDED):
      continue
    for n in sm.data:
      sm.alive[n] = e.logMonoTime - sm.logMonoTime[n] < ALIVE_NS
    pristine.update(sm)
    off.update(sm)
    frames += 1
    off_mismatch += int(_plan(pristine) != _plan(off))
    if on.long_pack is None:
      continue
    on.update(sm)
    a_on.append(float(on.output_a_target))
    on_above_off += int(on.output_a_target > off.output_a_target + 1e-6)
    cs = sm["carState"]
    engaged = str(sm["controlsState"].longControlState) != "off"
    engaged_frames += int(engaged)
    last = on.long_pack.last
    if engaged and last["a_cap"] is not None and logged_a is not None and \
       abs(float(on.output_a_target) - last["a_cap"]) < 1e-9:
      cap_pairs[0].append(float(on.output_a_target))
      cap_pairs[1].append(logged_a)
    v_cruise_kph = last["v_cruise"] * CV.MS_TO_KPH
    if cs.vEgo > 1.0 and 0 < cs.vCruise < 250:
      for source, kph in last["caps"].items():
        if kph < v_cruise_kph:
          caps[source].add(kph, engaged, last["a_cap"] if last["source"] == source else None)
    if last_carrot is not None:
      vturn_1216, desired_1216, source_1216 = last_carrot
      sources_1216[source_1216] += 1
      ratio = clu_ratio(cs.vEgo, cs.vEgoCluster)  # 12.16's targets are cluster speeds, ours real
      if "vision" in last["caps"] and vturn_1216 < VISION_COMPARE_KPH:
        vision_pairs[0].append(last["caps"]["vision"])
        vision_pairs[1].append(max(vturn_1216, 30.) * ratio)
      ours = NAVI_SOURCES_1216.get(source_1216)
      if ours is not None and ours in last["caps"]:
        navi_pairs[0].append(last["caps"][ours])
        navi_pairs[1].append(desired_1216 * ratio)
  if frames == 0:
    raise ValueError(f"no complete planner frame (needs a modelV2 after each of {', '.join(NEEDED)})")
  a = np.array(a_on)
  return {
    "seg": seg, "frames": frames, "pack": on.long_pack is not None, "engaged_frames": engaged_frames, "off_mismatch": off_mismatch,
    "lower_violation": lower["violation"], "lower_acted": lower["acted"], "on_above_off": on_above_off,
    "a_min": float(a.min()) if a.size else None, "a_max": float(a.max()) if a.size else None,
    "a_out_of_range": int(((a < A_LO - 1e-9) | (a > A_HI + 1e-9)).sum()) if a.size else 0,
    "caps": {k: vars(v) for k, v in caps.items()},
    "vision_vs_1216": _agree(*vision_pairs), "navi_vs_1216": _agree(*navi_pairs),
    "_vision_pairs": vision_pairs, "_navi_pairs": navi_pairs, "_cap_pairs": cap_pairs, "sources_1216": dict(sources_1216),
  }


def aggregate(rows: list[dict]) -> dict:
  ok = [r for r in rows if "error" not in r]
  out = {"segments": len(rows), "errors": [r for r in rows if "error" in r], "pack_segments": sum(r["pack"] for r in ok)}
  for k in ("frames", "engaged_frames", "off_mismatch", "lower_violation", "lower_acted", "on_above_off", "a_out_of_range"):
    out[k] = sum(r[k] for r in ok)
  mins = [r["a_min"] for r in ok if r["a_min"] is not None]
  maxs = [r["a_max"] for r in ok if r["a_max"] is not None]
  out["a_min"], out["a_max"] = (min(mins) if mins else None), (max(maxs) if maxs else None)
  caps: dict = {}
  for r in ok:
    for k, v in r["caps"].items():
      c = caps.setdefault(k, {"moving": 0, "engaged": 0, "lowest": NO_LIMIT_KPH, "a_min": 0., "segments": 0})
      c["moving"] += v["moving"]
      c["engaged"] += v["engaged"]
      c["lowest"] = min(c["lowest"], v["lowest"])
      c["a_min"] = min(c["a_min"], v["a_min"])
      c["segments"] += 1
  out["caps"] = caps
  for key in ("_vision_pairs", "_navi_pairs"):
    ours = [x for r in ok for x in r[key][0]]
    theirs = [x for r in ok for x in r[key][1]]
    out[key[1:].replace("_pairs", "_vs_1216")] = _agree(ours, theirs)
  ours = np.array([x for r in ok for x in r["_cap_pairs"][0]])
  theirs = np.array([x for r in ok for x in r["_cap_pairs"][1]])
  out["cap_vs_1216"] = {"frames": int(ours.size), **{f"{name}_{stat}": (round(float(f(a)), 3) if a.size else None)
                                                     for name, a in (("ours", ours), ("1216", theirs))
                                                     for stat, f in (("median", np.median),
                                                                     ("p5", lambda x: np.percentile(x, 5)))},
                        "ours_below_-1": int((ours < -1.0).sum()), "1216_below_-1": int((theirs < -1.0).sum())}
  src: Counter = Counter()
  for r in ok:
    src.update(r["sources_1216"])
  out["sources_1216"] = dict(src.most_common())
  return out


def _run(args):
  seg, bits = args
  try:
    return replay_segment(seg, bits)
  except Exception as e:  # one unreadable segment must not end a 427-segment run; it is listed in errors
    return {"seg": seg, "error": f"{type(e).__name__}: {e}"}


def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
  ap.add_argument("segments", nargs="*")
  ap.add_argument("--list", help="file with one segment directory per line")
  ap.add_argument("--bits", type=lambda s: int(s, 0), default=flags.FEATURES & ~flags.CRUISE_STEP_10)
  ap.add_argument("--jobs", type=int, default=os.cpu_count())
  ap.add_argument("--json", help="write the per-segment rows and the summary here")
  args = ap.parse_args(argv)
  segs = list(args.segments)
  if args.list:
    segs += [ln.strip() for ln in open(args.list) if ln.strip()]
  if not segs:
    ap.error("no segments given")
  with ProcessPoolExecutor(args.jobs) as ex:
    rows = list(ex.map(_run, [(s, args.bits) for s in segs]))
  summary = aggregate(rows)
  if args.json:
    with open(args.json, "w") as f:
      json.dump({"bits": args.bits, "summary": summary,
                 "rows": [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]}, f, indent=1)
  print(json.dumps(summary, indent=1))
  return 0 if passed(summary, args.bits) else 1


def passed(summary: dict, bits: int) -> bool:
  """Every segment read, something compared, and the tripwires at 0."""
  pack_expected = bool(bits & flags.PLANNER)
  return not summary["errors"] and summary["frames"] > 0 and (summary["pack_segments"] > 0 or not pack_expected) \
    and summary["off_mismatch"] == 0 and summary["lower_violation"] == 0 and summary["a_out_of_range"] == 0


if __name__ == "__main__":
  sys.exit(main())
