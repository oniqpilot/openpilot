"""Smooths the model's curvature request before controlsd sends it to the steering (param OniqSteerSmooth, default on).

The model answers 20 times a second and its answers jump back and forth. Sent on unsmoothed, each step rings the steering wheel,
and in a turn that shaking was taken for a hand (opendbc hyundai steady_hand.py). A 0.10 s first-order filter at controlsd's
100 Hz, as CarrotPilot has it (a8506841a, controlsd.py smooth_value and LANELESS_CURVATURE_SMOOTH_TAU), without its extra time
constant below 30 km/h on straights. As there, the model is not told about the 0.10 s.

While not steering controlsd follows the wheel, so every start begins there. The car port's start check (values.py START_AGREE_*:
within 15 deg of the wheel for 0.2 s) then lets a request up to 17 deg off steer, and still holds one further off.
"""
import math

from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog

CARS = ("HYUNDAI_IONIQ_9",)
PARAM = "OniqSteerSmooth"
PARAM_EVERY = 100  # controlsd frames (1 s) between reads of the setting
TAU = 0.10  # s
ALPHA = 1 - math.exp(-DT_CTRL / TAU)


class SteerSmooth:
  def __init__(self, CP, params):
    self.car_ok = CP.carFingerprint in CARS
    self.params = params
    self.enabled = False
    self._frame = 0

  def update(self, request: float, last: float, lat_active: bool) -> float:
    """request: the curvature asked for. last: the one controlsd sent on the frame before. Returns the one to ask for."""
    if not self.car_ok:
      return request
    if self._frame % PARAM_EVERY == 0:
      enabled = self.params.get_bool(PARAM)
      if enabled != self.enabled:
        cloudlog.info(f"{PARAM}: {enabled}")
      self.enabled = enabled
    self._frame += 1
    if not self.enabled or not lat_active:
      return request
    return last + ALPHA * (request - last)
