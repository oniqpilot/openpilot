"""OniqLaneChangeLamp (차선 변경 중 깜박이 유지, user 2026-12-19): on by default, it means drive mode with the laneChange
source, whatever the older keys hold (the manager stored their defaults on the car)."""
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker.blinkerd import read_enabled
from openpilot.oniq.blinker.piggyback import MODE_DRIVE, MODE_OFF, MODE_TEST, PARAM_LANE_CHANGE_LAMP, PARAM_MODE, read_mode
from openpilot.oniq.blinker.triggers import Reason
from openpilot.system.manager.process_config import oniq_blinker


class TestLaneChangeLamp(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.params = Params()
    for key in (PARAM_LANE_CHANGE_LAMP, PARAM_MODE, "OniqBlinkerLaneChange", "OniqBlinkerTurn", "OniqBlinkerAvoid", "OniqBlinkerNavi"):
      self.params.put(key, self.params.get(key, return_default=True), block=True)  # as the manager stores them

  def test_default_is_on_and_the_others_stay_off(self):
    assert self.params.get(PARAM_LANE_CHANGE_LAMP, return_default=True) is True
    assert self.params.get(PARAM_MODE) == 0
    assert read_mode(self.params) == MODE_DRIVE
    assert read_enabled(self.params) == {Reason.laneChange}  # turn, avoid, navi stay off
    assert oniq_blinker(True, self.params, None)
    assert not oniq_blinker(False, self.params, None)

  def test_a_stored_mode_does_not_turn_it_off(self):
    for stored in (0, 1, 2):
      self.params.put(PARAM_MODE, stored, block=True)
      assert read_mode(self.params) == MODE_DRIVE, stored

  def test_off_falls_back_to_the_older_settings(self):
    self.params.put_bool(PARAM_LANE_CHANGE_LAMP, False, block=True)
    assert read_mode(self.params) == MODE_OFF
    assert read_enabled(self.params) == set()
    assert not oniq_blinker(True, self.params, None)
    self.params.put(PARAM_MODE, 1, block=True)
    assert read_mode(self.params) == MODE_TEST  # the parked test needs the lamp setting off
    self.params.put(PARAM_MODE, 2, block=True)
    self.params.put_bool("OniqBlinkerLaneChange", True, block=True)
    assert read_mode(self.params) == MODE_DRIVE and read_enabled(self.params) == {Reason.laneChange}
