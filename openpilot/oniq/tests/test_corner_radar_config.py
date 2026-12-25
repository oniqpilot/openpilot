"""The corner radar request to the panda is never made; every other bit of the safety param stays."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

CARD = Path(__file__).resolve().parents[2] / "selfdrive/car/card.py"
FLAG = 0x8800


class TestCornerRadarConfig(unittest.TestCase):
  def apply_config(self, param, fingerprint="IONIQ9", model="hyundaiCanfd"):
    tree = ast.parse(CARD.read_text())
    init = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    node = next(node for node in init.body if isinstance(node, ast.If) and "CANFD_CORNER_RADAR" in ast.unparse(node))
    cp = NS(carFingerprint=fingerprint, safetyConfigs=[NS(safetyModel=model, safetyParam=param)])
    scope = {"self": NS(CP=cp), "HyundaiSafetyFlags": NS(CANFD_CORNER_RADAR=FLAG), "HyundaiCar": NS(HYUNDAI_IONIQ_9="IONIQ9"),
             "structs": NS(CarParams=NS(SafetyModel=NS(hyundaiCanfd="hyundaiCanfd")))}  # no params: there is no setting to read
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(CARD), "exec"), scope)
    return cp.safetyConfigs[0].safetyParam

  def test_cleared_and_nothing_else_touched(self):
    for param in (0x040d, 0x240d, 0x440d, 0x640d, 0x2409, 0x0000):
      with self.subTest(param=param):
        self.assertEqual(self.apply_config(param), param)
        self.assertEqual(self.apply_config(param | FLAG), param)

  def test_other_models_and_cars_keep_all_bits(self):
    self.assertEqual(self.apply_config(0xffff, fingerprint="other"), 0xffff)
    self.assertEqual(self.apply_config(0xffff, model="noOutput"), 0xffff)


if __name__ == "__main__":
  unittest.main()
