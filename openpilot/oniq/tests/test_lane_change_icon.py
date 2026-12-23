"""Card's opt-in for the cluster's lane change icons: the panda and the 0x161 copy together, or neither."""
import unittest
from types import SimpleNamespace as NS

from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.oniq.tests.test_standstill_engage import card_block

FLAG = ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_LCA_ICON


class TestOptIn(unittest.TestCase):
  def opt_in(self, *, param=0x040D, on=True, fingerprint=CAR.HYUNDAI_IONIQ_9, controller=True, before=0):
    CP = NS(carFingerprint=fingerprint, alternativeExperience=before, safetyConfigs=[NS(safetyParam=param)])
    card = NS(CP=CP, CI=NS(CC=NS(lca_icon=False)), params=NS(get_bool=lambda key: {"OniqLaneChangeIcon": on}[key]))
    exec(card_block("__init__", "OniqLaneChangeIcon"),
         {"self": card, "controller_available": controller, "HyundaiCar": CAR, "HyundaiSafetyFlags": HyundaiSafetyFlags,
          "ALTERNATIVE_EXPERIENCE": ALTERNATIVE_EXPERIENCE})
    self.assertEqual(CP.alternativeExperience == before | FLAG, card.CI.CC.lca_icon)
    self.assertEqual(param, CP.safetyConfigs[0].safetyParam)
    return CP.alternativeExperience

  def test_opt_in(self):
    self.assertEqual(FLAG, self.opt_in())
    self.assertEqual(FLAG, self.opt_in(param=0x0409))  # stock longitudinal steers too
    self.assertEqual(768 | FLAG, self.opt_in(before=768))  # beside the standstill engage and the lead smoothing
    for kw in ({"on": False}, {"fingerprint": CAR.HYUNDAI_IONIQ_5}, {"controller": False}, {"param": 0x000D}):
      self.assertEqual(768, self.opt_in(before=768, **kw), kw)


if __name__ == "__main__":
  unittest.main()
