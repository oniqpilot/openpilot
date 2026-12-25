"""The lamp stays on through a lane change (user 2026-12-19), built in since 2026-12-25: drive mode with the laneChange source,
whatever the older switches hold."""
import itertools

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker.blinkerd import read_enabled
from openpilot.oniq.blinker.piggyback import MODE_DRIVE, PARAM_MODE, SPAS_PIGGYBACK, BlinkerPiggyback, read_mode
from openpilot.oniq.blinker.tests.test_piggyback import ioniq9_params
from openpilot.oniq.blinker.triggers import Reason
from openpilot.system.manager.process_config import oniq_blinker


class TestLaneChangeLamp(OpenpilotTestCase):
  def test_nothing_stored_turns_it_off(self):
    params = Params()
    for lamp, mode, source in itertools.product((None, False, True), (None, 0, 1, 2), (None, False, True)):
      for key, value in (("OniqLaneChangeLamp", lamp), (PARAM_MODE, mode), ("OniqBlinkerLaneChange", source)):
        if value is None:
          params.remove(key)
        else:
          params.put(key, value, block=True)
      with self.subTest(lamp=lamp, mode=mode, source=source):
        self.assertEqual(read_mode(params), MODE_DRIVE)
        self.assertEqual(read_enabled(params), {Reason.laneChange})  # turn, avoid, navi stay off
        self.assertTrue(oniq_blinker(True, params, None))
        self.assertFalse(oniq_blinker(False, params, None))
        CP = ioniq9_params()
        self.assertEqual(BlinkerPiggyback(CP, params).mode, MODE_DRIVE)
        self.assertTrue(CP.safetyConfigs[-1].safetyParam & SPAS_PIGGYBACK)
