"""bodyd: the hioniqBody message and the manager gate."""
import unittest

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.body import bodyd
from openpilot.oniq.body.decode import BodyReading


class TestMessage(unittest.TestCase):
  def round_trip(self, state):
    event = bodyd.build(state, 123)
    return messaging.log_from_bytes(event.to_bytes()).hioniqBody

  def test_unknown_is_the_schema_default(self):
    msg = self.round_trip(BodyReading())
    self.assertEqual((msg.version, msg.enabled, msg.ts), (bodyd.VERSION, True, 123))
    for name in ("locked", "doorFrontLeft", "tailgate", "headlampLow", "headlampHigh", "brakeLamp"):
      self.assertEqual(str(getattr(msg, name)), "unknown", name)
    self.assertFalse(msg.windowFlagsKnown)
    self.assertEqual(msg.driverSeatSlide, -1)
    for name in ("driverSeatHeatRaw", "driverSeatVentRaw", "passengerSeatHeatRaw", "steeringWheelHeatRaw"):
      self.assertEqual(getattr(msg, name), -1, name)

  def test_known_values(self):
    msg = self.round_trip(BodyReading(locked=True, doorFrontLeft=False, tailgate=True, headlampLow=True, headlampHigh=False,
                                    windowFlags=0, driverSeatSlide=0.5, brakeLamp=True, driverSeatHeatRaw=0,
                                    steeringWheelHeatRaw=2))
    self.assertEqual((str(msg.locked), str(msg.doorFrontLeft), str(msg.tailgate)), ("yes", "no", "yes"))
    self.assertEqual((str(msg.headlampLow), str(msg.headlampHigh), str(msg.brakeLamp)), ("yes", "no", "yes"))
    self.assertTrue(msg.windowFlagsKnown)  # all closed is still known
    self.assertEqual(msg.windowFlags, 0)
    self.assertEqual(msg.driverSeatSlide, 0.5)
    self.assertEqual((msg.driverSeatHeatRaw, msg.steeringWheelHeatRaw, msg.driverSeatVentRaw), (0, 2, -1))


class TestGate(unittest.TestCase):
  def test_off_by_default_and_onroad_only(self):
    from openpilot.system.manager import process_config
    from openpilot.oniq.lanecenter.process import OptionalProcess
    self.enterContext(OpenpilotPrefix())
    params = Params()
    proc = process_config.managed_processes["bodyd"]
    self.assertIsInstance(proc, OptionalProcess)
    self.assertFalse(proc.should_run(True, params, None))
    params.put_bool("HioniqBody", True, block=True)
    try:
      self.assertTrue(proc.should_run(True, params, None))
      self.assertFalse(proc.should_run(False, params, None))
    finally:
      params.remove("HioniqBody")


if __name__ == "__main__":
  unittest.main()
