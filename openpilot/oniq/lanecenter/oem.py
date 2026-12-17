"""The front camera's own lane lines: Hyundai CAN-FD 0x1B5 FR_CMR_03_50ms, decoded from raw `can`.

Read here, not in opendbc's carstate: a message added to the car's CANParser feeds canValid, and stock CarState has no
field for it. The signal layout comes from opendbc's hyundai_canfd_generated.dbc, so this file holds no bit positions.

Sign convention is the model's: metres from the camera, + right. The left line is negative, the right one positive.
"""
import math
from dataclasses import dataclass

from opendbc.can.dbc import DBC, Signal
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum

ADDR = 0x1B5
BUS = 0                # the car side; src 130 is the panda's forwarded copy, src 2 appears only around startup
LENGTH = 32
QUALITY_OK = (2, 3)    # Info_*LnQualSta: 2 and 3 are the camera's confident line codes
FRESH_S = 0.1          # 20 Hz message: a sample more than two periods from the model frame, either way, is stale

_DBC = "hyundai_canfd_generated"
_MSG = "FR_CMR_03_50ms"


@dataclass(frozen=True)
class OemLanes:
  t: float               # s, log time of the frame
  left: float            # m, + right
  right: float
  left_quality: int
  right_quality: int
  left_departure: int
  right_departure: int
  left_curvature: float  # 1/m
  right_curvature: float
  counter_ok: bool       # this frame's alive counter followed the previous one

  @property
  def offset(self) -> float:
    """Where the camera sits in its lane, m, + right of the lane centre."""
    return -(self.left + self.right) / 2.0

  @property
  def width(self) -> float:
    return self.right - self.left

  @property
  def curvature(self) -> float:
    return (self.left_curvature + self.right_curvature) / 2.0


def problem(lanes: OemLanes | None, now: float) -> str | None:
  """Why this sample cannot vouch for the lane, or None when it can."""
  # Live, `can` is drained after the model frame arrives, so the newest 0x1B5 can be a few ms newer than it.
  if lanes is None or not abs(now - lanes.t) <= FRESH_S:
    return "missing"
  if not all(math.isfinite(x) for x in (lanes.left, lanes.right, lanes.left_curvature, lanes.right_curvature)):
    return "notFinite"
  if not lanes.counter_ok:
    return "counter"
  if lanes.left_quality not in QUALITY_OK or lanes.right_quality not in QUALITY_OK:
    return "quality"
  if lanes.left_departure or lanes.right_departure:
    return "departure"
  if not (lanes.left < 0.0 < lanes.right):
    return "order"
  return None


class OemDecoder:
  """Feed every `can` frame; keeps the newest valid 0x1B5 from BUS. A frame with a bad CRC or length is dropped."""

  def __init__(self):
    sigs = DBC(_DBC).name_to_msg[_MSG].sigs
    self._crc: Signal = sigs["FR_CMR_Crc3Val"]
    self._counter: Signal = sigs["FR_CMR_AlvCnt3Val"]
    self._sigs = {k: sigs[v] for k, v in {
      "left": "Info_LftLnPosVal", "right": "Info_RtLnPosVal",
      "left_quality": "Info_LftLnQualSta", "right_quality": "Info_RtLnQualSta",
      "left_departure": "Info_LftLnDptSta", "right_departure": "Info_RtLnDptSta",
      "left_curvature": "Info_LftLnCvtrVal", "right_curvature": "Info_RtLnCvtrVal",
    }.items()}
    self.latest: OemLanes | None = None
    self.bad_crc = 0
    self._last_counter: int | None = None

  @staticmethod
  def _value(sig: Signal, dat: bytes) -> float:
    raw = sig.get_raw_value(dat)
    if sig.is_signed and raw >> (sig.size - 1):
      raw -= 1 << sig.size
    return raw * sig.factor + sig.offset

  def feed(self, address: int, dat: bytes, src: int, t: float) -> None:
    if address != ADDR or src != BUS:
      return
    if len(dat) != LENGTH or self._crc.get_raw_value(dat) != hkg_can_fd_checksum(ADDR, self._crc, bytearray(dat)):
      self.bad_crc += 1
      self._last_counter = None  # the next good frame cannot prove continuity
      return
    counter = self._counter.get_raw_value(dat)
    counter_ok = self._last_counter is not None and counter == (self._last_counter + 1) % (self._counter.max_counter + 1)
    self._last_counter = counter
    v = {k: self._value(s, dat) for k, s in self._sigs.items()}
    if not all(math.isfinite(x) for x in v.values()):
      return
    self.latest = OemLanes(
      t=t, left=v["left"], right=v["right"],
      left_quality=int(v["left_quality"]), right_quality=int(v["right_quality"]),
      left_departure=int(v["left_departure"]), right_departure=int(v["right_departure"]),
      left_curvature=v["left_curvature"], right_curvature=v["right_curvature"], counter_ok=counter_ok)
