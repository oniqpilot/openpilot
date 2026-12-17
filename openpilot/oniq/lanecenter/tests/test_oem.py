"""0x1B5 decoding: sign and scale through opendbc's own packer, and every frame we must not trust."""
import unittest

from openpilot.oniq.lanecenter import oem
from openpilot.oniq.lanecenter.tests.helpers import fr_cmr_03, isclose, oem_lanes

SCALE = 0.0039625  # m per bit (DBC)


class TestDecode(unittest.TestCase):
  def feed(self, d, dat, src=oem.BUS, t=1.0):
    d.feed(oem.ADDR, dat, src, t)

  def test_sign_scale_and_offset(self):
    d = oem.OemDecoder()
    self.feed(d, fr_cmr_03(-1.6, 2.0, 7, curvature=(2e-4, 4e-4)))
    o = d.latest
    assert o is not None
    assert isclose(o.left, -1.6, SCALE) and isclose(o.right, 2.0, SCALE)
    # closer to the left line: the car is left of centre, negative
    assert isclose(o.offset, -0.2, SCALE) and isclose(o.width, 3.6, 2 * SCALE)
    assert isclose(o.curvature, 3e-4, 2e-6)
    assert (o.left_quality, o.right_quality, o.left_departure, o.right_departure) == (3, 3, 0, 0)

  def test_only_the_car_bus(self):
    d = oem.OemDecoder()
    for src in (2, 128, 130):
      self.feed(d, fr_cmr_03(-1.6, 2.0, 7), src=src)
    d.feed(0x1B6, fr_cmr_03(-1.6, 2.0, 7), oem.BUS, 1.0)
    assert d.latest is None

  def test_bad_crc_or_length_is_dropped_and_breaks_counter_continuity(self):
    d = oem.OemDecoder()
    self.feed(d, fr_cmr_03(-1.8, 1.8, 1), t=1.0)
    self.feed(d, fr_cmr_03(-1.0, 2.6, 2, crc_ok=False), t=1.05)
    self.feed(d, fr_cmr_03(-1.0, 2.6, 3)[:24], t=1.1)
    assert d.bad_crc == 2 and d.latest is not None and isclose(d.latest.left, -1.8, SCALE)
    self.feed(d, fr_cmr_03(-1.8, 1.8, 4), t=1.15)
    assert d.latest is not None and not d.latest.counter_ok  # nothing proves 3 -> 4 followed a good 2

  def test_counter_continuity_and_wrap(self):
    d = oem.OemDecoder()
    self.feed(d, fr_cmr_03(-1.8, 1.8, 254))
    assert d.latest is not None and not d.latest.counter_ok  # the first frame has nothing to follow
    self.feed(d, fr_cmr_03(-1.8, 1.8, 255))
    assert d.latest.counter_ok
    self.feed(d, fr_cmr_03(-1.8, 1.8, 0))
    assert d.latest.counter_ok
    self.feed(d, fr_cmr_03(-1.8, 1.8, 2))
    assert not d.latest.counter_ok
    self.feed(d, fr_cmr_03(-1.8, 1.8, 2))
    assert not d.latest.counter_ok  # a repeat is not a step


class TestProblem(unittest.TestCase):
  def test_good(self):
    assert oem.problem(oem_lanes(1.0, -0.05), 1.05) is None
    assert oem.problem(oem_lanes(1.02, -0.05), 1.0) is None  # live: drained after the model frame, a little newer

  def test_rejections(self):
    cases = {
      "missing": [(None, 1.0), (oem_lanes(1.0, 0.0), 1.0 + oem.FRESH_S + 0.01), (oem_lanes(1.0 + oem.FRESH_S + 0.01, 0.0), 1.0)],
      "counter": [(oem_lanes(1.0, 0.0, counter_ok=False), 1.0)],
      "quality": [(oem_lanes(1.0, 0.0, left_quality=1), 1.0), (oem_lanes(1.0, 0.0, right_quality=0), 1.0)],
      "departure": [(oem_lanes(1.0, 0.0, right_departure=1), 1.0)],
      "order": [(oem_lanes(1.0, 0.0, left=0.2, right=3.8), 1.0), (oem_lanes(1.0, 0.0, left=-3.8, right=-0.2), 1.0)],
    }
    for want, items in cases.items():
      for lanes, now in items:
        with self.subTest(want=want, lanes=lanes):
          assert oem.problem(lanes, now) == want


if __name__ == "__main__":
  unittest.main()
