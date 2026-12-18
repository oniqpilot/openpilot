"""The copied Carrot / 12.16 code is the code it says it is, and the ported functions give Carrot's numbers."""
import hashlib
from pathlib import Path

from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.long import carrot, flags
from openpilot.oniq.long.carrot import DrivingMode, calculate_current_speed, get_carrot_accel
from openpilot.oniq.long.navi import NaviCurve, NaviInput, NaviSources, curve_enabled, navi_speed

HERE = Path(__file__).resolve().parents[1]
REPO = HERE.parents[2]
# sha256 of Carrot a8506841a openpilot/selfdrive/carrot/curve_speed.py (12.16 b5f3039cd's is byte-identical)
CURVE_SPEED_SHA256 = "d9b06878e0b06b30c5334d90c0a75a33b9a72d32475ac1b4ac57de1913f2767c"
HEADER_LINES = 2
ALL = NaviSources(True, True, True, True, True, True)


def body(path: Path) -> bytes:
  return b"".join(path.read_bytes().splitlines(keepends=True)[HEADER_LINES:])


def curve(**kw):
  base = {"distance": 100., "ref_kph": 50., "curvature": 0.01, "road_allowed": True, "route_active": False, "route_state": 0,
          "is_ramp": True}
  return NaviCurve(**(base | kw))


class TestCarrotPort(OpenpilotTestCase):
  def test_curve_speed_is_carrots(self):
    self.assertEqual(hashlib.sha256(body(HERE / "curve_speed.py")).hexdigest(), CURVE_SPEED_SHA256)

  def test_calculate_current_speed(self):
    self.assertEqual(calculate_current_speed(10., 60., 7., 1.2), 60.)  # inside the margin: the target itself
    vt = 60 / 3.6
    d = 300 - vt * 7  # past the margin: v^2 = vt^2 + 2 a d
    self.assertAlmostEqual(calculate_current_speed(300., 60., 7., 1.2), (vt ** 2 + 2 * 1.2 * d) ** 0.5 * 3.6)
    self.assertEqual(calculate_current_speed(1e6, 60., 7., 1.2), 250)

  def test_accel_profile_1216_values_and_modes(self):
    self.assertEqual(carrot.CRUISE_MAX_VALS_1216, (1.6, 1.6, 1.6, 1.3, 1.1, 0.95, 0.8))
    for v_kph, mode, want in ((0, DrivingMode.Normal, 1.6), (80, DrivingMode.Normal, 1.1), (200, DrivingMode.Normal, 0.8),
                              (80, DrivingMode.Eco, 1.1 * 0.9), (80, DrivingMode.Safe, 1.1 * 0.8),
                              (80, DrivingMode.High, 1.1 * 1.2)):
      self.assertAlmostEqual(get_carrot_accel(v_kph / 3.6, mode), want, msg=f"{v_kph} {mode}")

  def test_navi_camera_bump_school_section(self):
    self.assertEqual(navi_speed(NaviInput(), ALL), (carrot.NO_LIMIT_KPH, ""))
    kph, src = navi_speed(NaviInput(camera_kph=60., camera_distance=50.), ALL)
    self.assertEqual(src, "camera")
    self.assertAlmostEqual(kph, 63.)  # within the 7 s margin: the target, 60 * 1.05
    self.assertEqual(navi_speed(NaviInput(camera_kph=60., camera_distance=50.), NaviSources())[1], "")  # off
    kph, src = navi_speed(NaviInput(section_kph=80.), ALL)
    self.assertEqual(src, "section")
    self.assertAlmostEqual(kph, 84.)
    self.assertEqual(navi_speed(NaviInput(bump_distance=5.), ALL), (35., "bump"))
    self.assertEqual(navi_speed(NaviInput(bump_distance=1.), ALL)[1], "")  # within AutoNaviSpeedBumpEndDistance: done
    self.assertEqual(navi_speed(NaviInput(school_zone=True, camera_kph=60., camera_distance=50.), ALL), (30., "school"))

  def test_navi_curve_ramp_only_by_default(self):
    self.assertTrue(curve_enabled(curve(), ramp_control=True, curve_control=False))
    self.assertFalse(curve_enabled(curve(is_ramp=False), ramp_control=True, curve_control=False))
    self.assertFalse(curve_enabled(curve(road_allowed=False), True, True))
    self.assertFalse(curve_enabled(curve(route_state=3), True, True))
    self.assertTrue(curve_enabled(curve(route_state=3, route_active=True), True, True))
    self.assertTrue(curve_enabled(curve(route_state=2), True, True))  # a handed-off ramp
    self.assertFalse(curve_enabled(curve(route_state=2, is_ramp=False), True, True))
    self.assertEqual(navi_speed(NaviInput(curve=curve(distance=0.)), NaviSources(ramp_curve=True)), (50., "ramp"))

  def test_flags_parse(self):
    for off in (0, -1, None, "x", 1 << 20):  # 1 << 20: unknown bits only
      self.assertIsNone(flags.parse(off), off)
    p = flags.parse(flags.VISION_CURVE)
    self.assertEqual((p.bits, p.mode), (flags.VISION_CURVE, DrivingMode.Normal))
    p = flags.parse(DrivingMode.Eco.value << flags.MODE_SHIFT)
    self.assertEqual(p.mode, DrivingMode.Eco)
    self.assertTrue(p.has(flags.ACCEL_PROFILE))  # a mode turns the profile on

  def test_flags_read_needs_openpilot_long(self):
    class P:
      def get(self, key):
        assert key == flags.PARAM
        return flags.VISION_CURVE

    class Broken:
      def get(self, key):
        raise RuntimeError

    on = type("CP", (), {"openpilotLongitudinalControl": True})()
    off = type("CP", (), {"openpilotLongitudinalControl": False})()
    self.assertEqual(flags.read(on, P()).bits, flags.VISION_CURVE)
    self.assertIsNone(flags.read(off, P()))
    self.assertIsNone(flags.read(on, Broken()))

  def test_param_registered_default_off(self):
    header = (REPO / "openpilot/common/params_keys.h").read_text()
    self.assertIn('{"OniqLongPack", {PERSISTENT, INT, "0"}}', header)
