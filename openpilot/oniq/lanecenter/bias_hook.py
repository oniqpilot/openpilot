"""controlsd's one call into the lane-centre bias (bias.py): reads the setting, feeds a new model frame, returns the
curvature to add. 0 on any other car, with the setting off, or while lateral control is inactive."""
import math

from openpilot.oniq.lanecenter.bias import CARS, PARAM, Inputs, LaneCenterBias, lane_curvature

PARAM_EVERY = 100  # controlsd frames (1 s) between reads of the setting
STALE_FRAMES = 25  # controlsd frames (0.25 s, five model frames) without a valid modelV2 before the output drops
OFF = 0            # LaneChangeState.off


def _y0(lines, idx: int) -> float:
  if len(lines) <= idx or len(lines[idx].y) == 0:
    return math.nan
  return float(lines[idx].y[0])


def inputs(model, cs, lat_active: bool) -> Inputs:
  probs = list(model.laneLineProbs)
  return Inputs(
    v_ego=float(cs.vEgo), lat_active=bool(lat_active), steering_pressed=bool(cs.steeringPressed),
    blinker=bool(cs.leftBlinker or cs.rightBlinker),
    lane_change=int(getattr(model.meta.laneChangeState, "raw", model.meta.laneChangeState)) != OFF,
    left_y=_y0(model.laneLines, 1), right_y=_y0(model.laneLines, 2),
    left_prob=float(probs[1]) if len(probs) == 4 else 0.0, right_prob=float(probs[2]) if len(probs) == 4 else 0.0,
    left_edge_y=_y0(model.roadEdges, 0), right_edge_y=_y0(model.roadEdges, 1),
    model_curvature=float(model.action.desiredCurvature),
    lane_curvature=_lane_curvature(model.laneLines))


def _lane_curvature(lines) -> float:
  if len(lines) != 4:
    return math.nan
  return lane_curvature(list(lines[1].y), list(lines[2].y), list(lines[1].x))


class LaneCenterBiasHook:
  def __init__(self, CP, params):
    self.car_ok = CP.carFingerprint in CARS
    self.params = params
    self.enabled = False
    self.bias = LaneCenterBias()
    self._frame = 0
    self._stale = 0

  def suspend(self) -> None:
    """Something else plans the curvature (controlsd's lateralManeuverPlan branch): apply nothing, and on return
    wait for fresh lines as after a disengagement."""
    self.bias.pause()
    self._stale = STALE_FRAMES + 1

  def update(self, sm, cs, lat_active: bool) -> float:
    if not self.car_ok:
      return 0.0
    if self._frame % PARAM_EVERY == 0:
      self.enabled = self.params.get_bool(PARAM)
    self._frame += 1
    if not self.enabled:
      self.bias.reset()
      return 0.0
    if not lat_active:
      self.bias.pause()
      self._stale = STALE_FRAMES + 1
      return 0.0
    if sm.updated['modelV2'] and sm.valid['modelV2']:
      self._stale = 0
      self.bias.update(inputs(sm['modelV2'], cs, lat_active))
    else:
      self._stale += 1
      if self._stale > STALE_FRAMES:  # no fresh valid model frame: apply nothing until one comes
        self.bias.pause()
    return self.bias.output
