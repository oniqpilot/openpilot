"""Card's opt-in for the lead display smoothing: the panda and the 0x161 copy together, or neither."""
import unittest
from types import SimpleNamespace as NS

from opendbc.car.hyundai.lead_smooth import LeadSmooth
from opendbc.car.hyundai.values import CAR, HyundaiSafetyFlags
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.oniq.tests.test_standstill_engage import card_block

FLAG = ALTERNATIVE_EXPERIENCE.HYUNDAI_CANFD_LEAD_SMOOTH


class TestOptIn(unittest.TestCase):
  def opt_in(self, *, param=0xEC0D, on=True, fingerprint=CAR.HYUNDAI_IONIQ_9, controller=True, before=0):
    CP = NS(carFingerprint=fingerprint, alternativeExperience=before, safetyConfigs=[NS(safetyParam=param)])
    card = NS(CP=CP, CI=NS(CS=NS(lead_smooth=LeadSmooth())), params=NS(get_bool=lambda key: {"OniqLeadSmooth": on}[key]))
    exec(card_block("__init__", "OniqLeadSmooth"),
         {"self": card, "controller_available": controller, "HyundaiCar": CAR, "HyundaiSafetyFlags": HyundaiSafetyFlags,
          "ALTERNATIVE_EXPERIENCE": ALTERNATIVE_EXPERIENCE})
    self.assertEqual(CP.alternativeExperience == before | FLAG, card.CI.CS.lead_smooth.enabled)
    self.assertEqual(param, CP.safetyConfigs[0].safetyParam)
    return CP.alternativeExperience

  def test_opt_in(self):
    self.assertEqual(FLAG, self.opt_in())
    self.assertEqual(256 | FLAG, self.opt_in(before=256))  # beside the standstill engage
    for kw in ({"on": False}, {"fingerprint": CAR.HYUNDAI_IONIQ_5}, {"controller": False}, {"param": 0xAC0D}):
      self.assertEqual(256, self.opt_in(before=256, **kw), kw)


if __name__ == "__main__":
  unittest.main()
