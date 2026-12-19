"""Lane-centre bias: a small, bounded curvature added to the model's so openpilot holds the lane centre.

Why (.work/handoffs/lane-offset-report.md, 12-17..12-19 drives): on straights openpilot holds the car 6-12 cm left of
the model's lane centre; the owner drives at +5 cm. The lens is not the cause (the car's own camera on 0x1B5 agrees
with the model ruler within 1-3 cm), nor the calibration (its yaw moved 0.15 deg while the offset did not) or the
steering (commanded and actual curvature agree within 0.5e-4 1/m). The model's own neutral point sits left of its
lane midpoint, more at low speed.

How: a slow integral of (TARGET - measured offset), clamped to BIAS_MAX, rate-limited, learned only on clear straights
with both lines and room on the side it pushes to, held through short lapses and then leaked to zero. Its output fades
to zero in curves (sooner when it would push to the inside), during a blinker or a lane change, near a line or the road
edge, and at low speed. Closed loop on the measured offset, so the result does not depend on how hard the model pushes
back (its fitted gain varies about 2x between manual and engaged data).

Signs: metres and 1/m, + right, as the model's lane lines and openpilot's curvature (a left steering angle gives a
negative curvature in controlsd). A positive bias moves the car right.
"""
import math
from dataclasses import dataclass

import numpy as np

PARAM = "OniqLaneCenterBias"
CARS = ("HYUNDAI_IONIQ_9",)   # measured on this car and model only

DT = 0.05                     # s, one model frame
TARGET = 0.0                  # m, wanted car offset from the model's lane centre (the owner drives at +0.05)
KI = 4.0e-4                   # 1/m per (m s): a few seconds to settle; the fitted model loop's Routh limit is >= 6e-4
BIAS_MAX = 2.4e-4             # 1/m: 0.20 m of shift at the lower fitted model gain (1.2e-3 1/m per m), 0.11 m at 2.2e-3
RATE_MAX = 5.0e-5             # 1/m per s: from zero to BIAS_MAX in no less than 5 s
HOLD_S = 5.0                  # s: a lapse in the lines, a bend or low speed this short keeps the bias as it is
LEAK_TAU = 10.0               # s: after that it fades to zero (a signal, lane change, press or disengagement only pauses it)

LEARN_V_MIN = 8.0             # m/s (29 km/h)
APPLY_V = (6.0, 8.0)          # m/s: output fades in over this band
PROB_MIN = 0.6                # both inner lines
WIDTH = (2.4, 4.2)            # m, model lane width at the car
JUMP_MAX = 0.15               # m per frame: a larger jump in the measured offset is a line swap, not motion
LEARN_CURV_MAX = 1.0e-3       # 1/m, |model desired curvature|: learn on straights and gentle bends only
INSIDE_FADE = (4.0e-4, 1.0e-3)   # 1/m: pushing toward the inside of a bend fades out over this band
OUTSIDE_FADE = (2.0e-3, 4.0e-3)  # 1/m: pushing toward the outside fades out later
LINE_ROOM = (1.05, 1.15)      # m, camera to the line on the pushed side: none below, full above (car half width ~1 m)
EDGE_ROOM = (1.5, 1.8)        # m, camera to the road edge on the pushed side
OUTPUT_RATE = 2.0e-4          # 1/m per s: the applied value moves at most this fast (BIAS_MAX on or off in 1.2 s)


@dataclass
class Inputs:
  v_ego: float
  lat_active: bool
  steering_pressed: bool
  blinker: bool
  lane_change: bool           # modelV2.meta.laneChangeState is not off
  left_y: float               # m, laneLines[1].y[0]
  right_y: float              # m, laneLines[2].y[0]
  left_prob: float
  right_prob: float
  left_edge_y: float          # m, roadEdges[0].y[0] (nan when absent)
  right_edge_y: float         # roadEdges[1].y[0]
  model_curvature: float      # 1/m, modelV2.action.desiredCurvature
  lane_curvature: float = 0.0  # 1/m, the lane centre's bend over the next 40 m (lane_curvature()): sees a bend coming


def lane_curvature(left_y, right_y, line_x) -> float:
  """Curvature of the lane centre from x=0 to 40 m (1/m, + right), from the inner lines; nan when unknown."""
  if len(line_x) < 2 or len(left_y) != len(line_x) or len(right_y) != len(line_x) or line_x[-1] < 40.0:
    return math.nan
  c = (np.interp((0.0, 20.0, 40.0), line_x, left_y) + np.interp((0.0, 20.0, 40.0), line_x, right_y)) / 2.0
  return float((c[2] - 2.0 * c[1] + c[0]) / 400.0)


def _ramp(x: float, lo: float, hi: float) -> float:
  """0 at or below lo, 1 at or above hi."""
  return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


class LaneCenterBias:
  """update() once per model frame; `output` is the curvature to add (1/m, + right). `reason` says what limited the
  learning this frame: ok, inactive, steering, signal, speed, lines, curve or room."""

  def __init__(self):
    self.bias = 0.0             # learned, 1/m
    self.output = 0.0           # applied, 1/m
    self.offset = math.nan      # measured car offset, m
    self.reason = "inactive"
    self._since_ok = math.inf   # s since the last learning frame
    self._since_lines = math.inf
    self._room = 0.0            # last measured room on the pushed side, used through a short line lapse
    self._last_offset = math.nan

  def reset(self) -> None:
    self.__init__()  # type: ignore[misc]

  @staticmethod
  def room(i: Inputs, side: float) -> float:
    """Room to push toward `side` (+1 right, -1 left), 0..1, from the camera-to-line and camera-to-edge distances."""
    line = i.right_y if side > 0 else -i.left_y
    edge = i.right_edge_y if side > 0 else -i.left_edge_y
    room = _ramp(line, *LINE_ROOM)
    if math.isfinite(edge):
      room = min(room, _ramp(edge, *EDGE_ROOM))
    return room

  def pause(self) -> None:
    """Lateral control is off: nothing is applied, the learned bias is kept (it is the model's lean, not the road's) and
    the output comes back through OUTPUT_RATE on the next engagement."""
    self.output = 0.0
    self.reason = "inactive"
    self._last_offset = math.nan
    self._room = 0.0            # nothing measured since: the next engagement must see the lines before it pushes
    self._since_lines = math.inf

  def update(self, i: Inputs) -> float:
    if not i.lat_active:
      self.pause()
      return self.output
    if not all(map(math.isfinite, (i.v_ego, i.model_curvature))):
      self.reset()
      return self.output

    # the sharper of what the model steers now and where the lane goes: fades before the bend, not in it
    lane_k = i.lane_curvature if math.isfinite(i.lane_curvature) else 0.0
    bend = i.model_curvature if abs(i.model_curvature) >= abs(lane_k) else lane_k
    offset = -(i.left_y + i.right_y) / 2.0
    width = i.right_y - i.left_y
    jumped = math.isfinite(self._last_offset) and abs(offset - self._last_offset) > JUMP_MAX
    self._last_offset = offset if math.isfinite(offset) else math.nan
    self.offset = offset
    lines_seen = (math.isfinite(offset) and math.isfinite(width) and min(i.left_prob, i.right_prob) >= PROB_MIN and
                  WIDTH[0] < width < WIDTH[1])
    lines_ok = lines_seen and not jumped  # a jump is not learned from, but its lines still count for room below
    error = TARGET - offset if lines_ok else 0.0

    if lines_ok:
      self._since_lines = 0.0
      side = math.copysign(1.0, self.bias if self.bias != 0.0 else error)
      self._room = self.room(i, side)
      learn_room = self.room(i, math.copysign(1.0, error))
    else:
      self._since_lines += DT
      if self._since_lines > HOLD_S:
        self._room = 0.0
      elif lines_seen and self.bias != 0.0:  # a jumped frame's confident lines can only take room away
        self._room = min(self._room, self.room(i, math.copysign(1.0, self.bias)))
      elif self.bias != 0.0:  # a valid road edge still counts while the lines lapse
        edge = i.right_edge_y if self.bias > 0 else -i.left_edge_y
        if math.isfinite(edge):
          self._room = min(self._room, _ramp(edge, *EDGE_ROOM))
      learn_room = 0.0

    if i.steering_pressed:
      reason = "steering"
    elif i.blinker or i.lane_change:
      reason = "signal"
    elif i.v_ego < LEARN_V_MIN:
      reason = "speed"
    elif not lines_ok:
      reason = "lines"
    elif abs(bend) >= LEARN_CURV_MAX:
      reason = "curve"
    elif learn_room < 1.0:
      reason = "room"
    else:
      reason = "ok"
    self.reason = reason

    if reason == "ok":
      self._since_ok = 0.0
      step = float(np.clip(KI * error * DT, -RATE_MAX * DT, RATE_MAX * DT))
      self.bias = float(np.clip(self.bias + step, -BIAS_MAX, BIAS_MAX))
    else:
      self._since_ok += DT
      # a signal, lane change or press only pauses it; anything that leaves the lane unmeasured for long, fades it
      if reason not in ("steering", "signal") and self._since_ok > HOLD_S:
        self.bias *= math.exp(-DT / LEAK_TAU)

    # The output fades; the learned bias is kept through a bend, a lane change or a press and used again after it.
    # Each curvature fades on its own: a bend ahead to one side is not hidden by a sharper steer to the other.
    side = math.copysign(1.0, self.bias)
    gain = 1.0
    for k in (i.model_curvature, lane_k):
      inside = side * k > 0.0  # curvature + right: pushing right in a right bend pushes to the inside
      gain = min(gain, 1.0 - _ramp(abs(k), *(INSIDE_FADE if inside else OUTSIDE_FADE)))
    gain *= _ramp(i.v_ego, *APPLY_V) * self._room
    if i.steering_pressed or i.blinker or i.lane_change:
      gain = 0.0
    target = self.bias * gain
    self.output = float(np.clip(target, self.output - OUTPUT_RATE * DT, self.output + OUTPUT_RATE * DT))
    return self.output
