"""Synthetic straight-lane frames and 0x1B5 frames for the lane-centre tests."""
import math

import numpy as np
from opendbc.can.dbc import DBC
from opendbc.can.packer import CANPacker
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum

from openpilot.oniq.lanecenter import estimator as E
from openpilot.oniq.lanecenter.oem import ADDR, OemLanes

LINE_X = np.linspace(0.0, 60.0, 33)
WIDTH = 3.6


def lanes(offset: float, width: float = WIDTH) -> tuple[np.ndarray, np.ndarray]:
  """Left and right line y (+ right) for a car `offset` m right of the lane centre."""
  return np.full_like(LINE_X, -width / 2 - offset), np.full_like(LINE_X, width / 2 - offset)


def oem_lanes(t: float, offset: float, width: float = WIDTH, **kw) -> OemLanes:
  d = {"t": t, "left": -width / 2 - offset, "right": width / 2 - offset, "left_quality": 3, "right_quality": 3,
           "left_departure": 0, "right_departure": 0, "left_curvature": 0.0, "right_curvature": 0.0, "counter_ok": True}
  d.update(kw)
  return OemLanes(**d)


def frame(t: float, offset: float = 0.0, oem_offset: float | None = None, oem: dict | None = None, oem_age: float = 0.02,
          **kw) -> E.Frame:
  """An openpilot-steered frame on a straight, calibrated, every input fresh, both rulers agreeing unless told."""
  left, right = lanes(offset, kw.pop("width", WIDTH))
  f = E.Frame(t=t, line_x=LINE_X, left_y=left, right_y=right, left_prob=0.95, right_prob=0.95, left_std=0.1,
              right_std=0.1, model_curvature=0.0, lane_change=False, v_ego=20.0, steering_pressed=False, blinker=False,
              lat_active=True, inputs_age=0.01, cs_age=0.01, cc_age=0.01, cal_status=E.CAL_CALIBRATED, cal_age=0.1, rpy=(0.0, 0.0, 0.0),
              oem=oem_lanes(t - oem_age, offset if oem_offset is None else oem_offset, **(oem or {})))
  for k, v in kw.items():
    assert hasattr(f, k), k
    setattr(f, k, v)
  return f


class Drive:
  """Feeds frames 0.05 s apart into one LaneCenterShadow and keeps every output."""

  def __init__(self, core: E.LaneCenterShadow | None = None):
    self.core = core or E.LaneCenterShadow()
    self.t = 0.0
    self.outs: list[E.Output] = []

  def run(self, n: int, **kw) -> list[E.Output]:
    outs = []
    for _ in range(n):
      self.t += E.DT
      outs.append(self.core.step(frame(self.t, **kw)))
    self.outs += outs
    return outs

  def runs(self, count: int, seconds: float, **kw) -> None:
    """`count` separate stretches, each broken from the next by a blinker (a hard gate)."""
    for _ in range(count):
      self.run(int(seconds / E.DT), **kw)
      self.run(1, **{**kw, "blinker": True})

  @property
  def learner(self) -> E.Learner:
    return self.core.learner


# ---------------------------------------------------------------- 0x1B5 bytes

_PACKER = CANPacker("hyundai_canfd_generated")
_CRC = DBC("hyundai_canfd_generated").name_to_msg["FR_CMR_03_50ms"].sigs["FR_CMR_Crc3Val"]


def fr_cmr_03(left: float, right: float, counter: int, quality=(3, 3), departure=(0, 0), curvature=(0.0, 0.0),
              crc_ok: bool = True) -> bytes:
  """A 0x1B5 frame as the car sends it (camera sign: left negative), CRC filled in."""
  vals = {"Info_LftLnPosVal": left, "Info_RtLnPosVal": right, "FR_CMR_AlvCnt3Val": counter,
          "Info_LftLnQualSta": quality[0], "Info_RtLnQualSta": quality[1],
          "Info_LftLnDptSta": departure[0], "Info_RtLnDptSta": departure[1],
          "Info_LftLnCvtrVal": curvature[0], "Info_RtLnCvtrVal": curvature[1]}
  dat = bytearray(_PACKER.pack(ADDR, vals))
  crc = hkg_can_fd_checksum(ADDR, _CRC, dat) ^ (0 if crc_ok else 0x1)
  dat[0], dat[1] = crc & 0xFF, crc >> 8
  return bytes(dat)


def isclose(a: float, b: float, tol: float) -> bool:
  return math.isfinite(a) and abs(a - b) <= tol
