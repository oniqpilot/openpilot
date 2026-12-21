"""Exercise the production per-drive configuration without device native extensions."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

CARD = Path(__file__).resolve().parents[2] / "selfdrive/car/card.py"


class TestCornerRadarConfig(unittest.TestCase):
  def apply_config(self, param=0x240d, *, enabled=True, fingerprint="IONIQ9", passive=False,
                   long_control=True, model="hyundaiCanfd", controller=True):
    tree = ast.parse(CARD.read_text())
    init = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    node = next(node for node in init.body if isinstance(node, ast.If) and
                any(isinstance(n, ast.Name) and n.id == "corner_radar_flag" for n in ast.walk(node)))
    block = ast.Module(body=[node], type_ignores=[])
    cp = NS(carFingerprint=fingerprint, passive=passive, openpilotLongitudinalControl=long_control,
            safetyConfigs=[NS(safetyModel=model, safetyParam=param)])
    scope = {"self": NS(CP=cp, params=NS(get_bool=lambda key: enabled)),
                 "controller_available": controller, "HyundaiSafetyFlags": NS(CANFD_CORNER_RADAR=0x8800), "HyundaiCar": NS(HYUNDAI_IONIQ_9="IONIQ9"),
                 "structs": NS(CarParams=NS(SafetyModel=NS(hyundaiCanfd="hyundaiCanfd")))}
    exec(compile(block, str(CARD), "exec"), scope)
    return cp.safetyConfigs[0].safetyParam

  def test_enable_and_disable_with_cluster_display(self):
    for param in (0x040d, 0x240d, 0x440d, 0x640d):
      with self.subTest(param=param):
        self.assertEqual(self.apply_config(param), param | 0x8800)
        self.assertEqual(self.apply_config(param | 0x8800, enabled=False), param)

  def test_unrelated_model_and_vehicle_preserve_all_bits(self):
    self.assertEqual(self.apply_config(0xffff, fingerprint="other"), 0xffff)
    self.assertEqual(self.apply_config(0xffff, model="noOutput"), 0xffff)

  def test_reject_other_modes_and_missing_permissions(self):
    for kwargs in ({"fingerprint": "other"}, {"passive": True}, {"long_control": False},
                   {"model": "noOutput"}, {"controller": False}):
      with self.subTest(kwargs=kwargs):
        self.assertEqual(self.apply_config(**kwargs), 0x240d)
    for param in (0x040c, 0x2409, 0x241d, 0x0000, 0x340d, 0x77ff):
      with self.subTest(param=param):
        self.assertFalse(self.apply_config(param) & 0x8800)


if __name__ == "__main__":
  unittest.main()
