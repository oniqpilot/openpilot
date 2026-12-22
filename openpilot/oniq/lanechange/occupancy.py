"""Adjacent lane occupancy from the existing radarTracks and modelV2 streams."""
import math

import numpy as np

# CarrotPilot SideState checks the immediate gap, relative speed and closing time.
HOLD_NS = 300_000_000
FRESH_NS = 150_000_000
CAMERA_TO_RADAR = 1.52  # same offset as radard.RADAR_TO_CAMERA


def unsafe_gap(d, v_rel, v_ego):
  if not all(map(math.isfinite, (d, v_rel, v_ego))) or not -5 <= d < 160:
    return False
  if d <= 5:
    return True
  min_gap = max(6., min(12., 0.30 * v_ego))
  if v_rel < -0.5:
    ttc = np.interp(v_ego, [0., 15., 30.], [2., 3., 3.5])
    return d / -v_rel < ttc or d + 1.5 * v_rel < min_gap
  return d < min_gap and v_rel < 1.


def fresh_radar(radar, valid, age_ns):
  if valid and 0 <= age_ns <= FRESH_NS and not any(
    (radar.errors.canError, radar.errors.radarFault, radar.errors.wrongConfig)
  ):
    return radar
  return None


def _lane_bounds(model, left):
  if model is None or len(model.laneLines) != 4 or len(model.laneLineProbs) != 4:
    return None
  inner, outer = (1, 0) if left else (2, 3)
  sign = -1 if left else 1
  lines = []
  for idx in (inner, outer):
    line = model.laneLines[idx]
    if model.laneLineProbs[idx] > 0.5 and len(line.x) == len(line.y) and len(line.x) > 1:
      x = np.asarray(line.x)
      y = sign * np.asarray(line.y)
      if np.isfinite(x).all() and np.isfinite(y).all() and (np.diff(x) > 0).all():
        lines.append((x, y))
        continue
    lines.append(None)
  return tuple(lines)


def occupied(model, radar, v_ego, *, vision=True):
  """Return left/right vetoes. Side geometry is sampled at each object's longitudinal position."""
  if not math.isfinite(v_ego):
    return False, False

  candidates = []
  if radar is not None:
    candidates.extend((p.dRel, -p.yRel, p.vRel, abs(v_ego + p.vRel) < 1.5) for p in radar.points)
  if vision and model is not None:
    candidates.extend((lead.x[0] - CAMERA_TO_RADAR, lead.y[0], lead.v[0] - v_ego, False)
                      for lead in getattr(model, "leadsV3", ()) if lead.prob > 0.5 and lead.x and lead.y and lead.v)
  candidates = [(d, y, stationary) for d, y, v_rel, stationary in candidates
                if 0.5 < abs(y) < 12 and unsafe_gap(d, v_rel, v_ego)]
  if not candidates:
    return False, False

  result = [False, False]
  for i, left in enumerate((True, False)):
    inner, outer = _lane_bounds(model, left) or (None, None)
    sign = -1 if left else 1
    for d, y, stationary in candidates:
      if sign * y <= 0:
        continue
      # A stationary radar-only return can come from a guardrail. Require a
      # return inside both observed lane lines, with margin from either line.
      if stationary and (inner is None or outer is None):
        continue
      x = d + CAMERA_TO_RADAR
      near = np.interp(x, *inner) if inner is not None else 1.8
      far = np.interp(x, *outer) if outer is not None else near + 3.7
      margin = 0.5 if stationary else 0.2
      if near + margin < sign * y < far + (-margin if stationary else margin):
        result[i] = True
        break
  return tuple(result)
