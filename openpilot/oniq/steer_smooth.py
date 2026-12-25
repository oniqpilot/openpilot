"""Smooths the model's curvature request before controlsd sends it to the steering (param OniqSteerSmooth, default off).

The model answers 20 times a second and its answers jump back and forth. Sent on unsmoothed, each step rings the steering wheel,
and in a turn that shaking was taken for a hand (opendbc hyundai steady_hand.py). A 0.10 s first-order filter at controlsd's
100 Hz, as CarrotPilot has it (a8506841a, controlsd.py smooth_value and LANELESS_CURVATURE_SMOOTH_TAU), without its extra time
constant below 30 km/h on straights. As there, the model is not told about the 0.10 s.

A start begins at the request itself, not at the wheel (there CarrotPilot differs: it filters from the angle of the wheel). The car
port's start check (values.py START_AGREE_*: within 15 deg of the wheel for 0.2 s) so sees a standing request as it is. Filtered from
the wheel, one 17 deg off would pass and turn the wheel faster than 15 deg does without the filter.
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
    self.smoothed: float | None = None  # None: not smoothing, so the next one starts at the request
    self._frame = 0

  def update(self, request: float, lat_active: bool) -> float:
    """request: the curvature asked for, on every controlsd frame. Returns the one to ask for."""
    if not self.car_ok:
      return request
    if self._frame % PARAM_EVERY == 0:
      enabled = self.params.get_bool(PARAM)
      if enabled != self.enabled:
        cloudlog.info(f"{PARAM}: {enabled}")
      self.enabled = enabled
    self._frame += 1
    if not self.enabled or not lat_active:
      self.smoothed = None
      return request
    self.smoothed = request if self.smoothed is None else self.smoothed + ALPHA * (request - self.smoothed)
    return self.smoothed
