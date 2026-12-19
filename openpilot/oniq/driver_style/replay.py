"""Replay manual driving against a previously frozen reference. Does not read the bus or send CAN commands."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import median

from openpilot.oniq.driver_style.observations import Observation, compare, fit, reviewed
from openpilot.oniq.driver_style.reference import decode


def matched_following(calibration: list[Observation], test: list[Observation], standard_s: float, standstill_m: float) -> dict:
  """Approximate steady-speed comparator, not the output of the MPC.

  In a steady pair the equal-speed quadratic terms cancel. Keep the static gap separate
  from time headway. Never change stop distance or any tuning field.
  """
  if not math.isfinite(standard_s) or not math.isfinite(standstill_m) or standard_s <= 0 or standstill_m <= 0:
    raise ValueError("missing baseline")
  def pairs(rows):
    return [(r.trip, r.speed_kph / 3.6, r.distance_m) for r in reviewed(rows)
            if r.kind == "follow" and r.distance_m is not None and r.speed_kph is not None]

  train, held_out = pairs(calibration), pairs(test)
  known = {r.trip for r in calibration}
  if any(r.trip in known for r in test):
    raise ValueError("a trip cannot be fitted and independently tested")
  groups = defaultdict(list)
  for trip, v, gap in train:
    groups[trip].append((gap - standstill_m) / v)
  if len(groups) < 2:
    return {"status": "insufficient_trips"}
  by_trip = [median(samples) for samples in groups.values()]
  observed = median(by_trip)
  lower, upper = min(v for _, v, _ in train), max(v for _, v, _ in train)
  eligible = [(v, gap) for _, v, gap in held_out if lower <= v <= upper]
  out = {"status": "descriptive_only", "fit_pairs": len(train), "test_pairs": len(held_out), "overlap_pairs": len(eligible),
         "observed_residual_s": round(observed, 3), "standard_s": standard_s, "static_gap_m": standstill_m,
         "fit_speed_kph": [round(lower * 3.6, 1), round(upper * 3.6, 1)]}
  if eligible:
    for name, seconds in (("standard", standard_s), ("measured", observed)):
      diffs = [standstill_m + seconds * v - gap for v, gap in eligible]
      out[name + "_median_abs_error_m"] = round(median(abs(x) for x in diffs), 3)
      out[name + "_median_bias_m"] = round(median(diffs), 3)
  return out


def evaluate(calibration: list[Observation], validation: list[Observation]) -> dict:
  from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import STOP_DISTANCE, get_T_FOLLOW

  reference = fit(calibration)
  comparison = matched_following(calibration, validation, get_T_FOLLOW(), STOP_DISTANCE)
  usable_validation = reviewed(validation)
  return {"reference": reference.as_record(), "holdout_trips": len({r.trip for r in usable_validation}),
          "validation": compare(reference, usable_validation), "following_comparison": comparison, "actuation": False}


def read_records(path: Path) -> list[Observation]:
  rows = json.loads(path.read_text(encoding="utf-8"))
  if not isinstance(rows, list):
    raise ValueError("expected an array of observed events")
  return [Observation(**row) for row in rows]


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("calibration", type=Path)
  parser.add_argument("validation", type=Path)
  parser.add_argument("--private-reference", type=Path)
  args = parser.parse_args()
  result = evaluate(read_records(args.calibration), read_records(args.validation))
  data = json.dumps(result["reference"], allow_nan=False, separators=(",", ":")).encode()
  if not decode(data):
    raise ValueError("invalid reference record")
  if args.private_reference is not None:
    # Re-evaluation may reproduce a frozen reference, never silently replace one.
    try:
      with args.private_reference.open("xb") as f:
        args.private_reference.chmod(0o600)
        f.write(data)
    except FileExistsError:
      if args.private_reference.read_bytes() != data:
        raise ValueError("different reference already exists") from None
  print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
  main()
