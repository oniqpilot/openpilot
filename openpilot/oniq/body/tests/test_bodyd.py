"""bodyd: the hioniqBody message and the manager gate."""
import unittest

from opendbc.car.structs import car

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
    for name in ("locked", "doorFrontLeft", "tailgate", "headlampLow", "headlampHigh", "headlampAuto", "brakeLamp"):
      self.assertEqual(str(getattr(msg, name)), "unknown", name)
    self.assertFalse(msg.windowFlagsKnown)
    self.assertEqual(msg.driverSeatSlide, -1)
    for name in ("driverSeatHeatRaw", "driverSeatVentRaw", "passengerSeatHeatRaw", "steeringWheelHeatRaw"):
      self.assertEqual(getattr(msg, name), -1, name)

  def test_known_values(self):
    msg = self.round_trip(BodyReading(locked=True, doorFrontLeft=False, tailgate=True, headlampLow=True, headlampHigh=False,
                                    headlampAuto=False, windowFlags=0, driverSeatSlide=0.5, brakeLamp=True, driverSeatHeatRaw=0,
                                    steeringWheelHeatRaw=2))
    self.assertEqual((str(msg.locked), str(msg.doorFrontLeft), str(msg.tailgate)), ("yes", "no", "yes"))
    self.assertEqual((str(msg.headlampLow), str(msg.headlampHigh), str(msg.brakeLamp)), ("yes", "no", "yes"))
    self.assertEqual(str(msg.headlampAuto), "no")
    self.assertTrue(msg.windowFlagsKnown)  # all closed is still known
    self.assertEqual(msg.windowFlags, 0)
    self.assertEqual(msg.driverSeatSlide, 0.5)
    self.assertEqual((msg.driverSeatHeatRaw, msg.steeringWheelHeatRaw, msg.driverSeatVentRaw), (0, 2, -1))

  def test_headlamp_auto_round_trips_both_ways(self):
    for value, want in ((True, "yes"), (False, "no"), (None, "unknown")):
      with self.subTest(headlampAuto=value):
        msg = self.round_trip(BodyReading(headlampAuto=value))
        self.assertEqual(str(msg.headlampAuto), want)
        # AUTO does not leak into the low/high flags
        self.assertEqual((str(msg.headlampLow), str(msg.headlampHigh)), ("unknown", "unknown"))


class TestGate(unittest.TestCase):
  def setUp(self):
    from openpilot.system.manager import process_config
    from openpilot.oniq.lanecenter.process import OptionalProcess
    self.enterContext(OpenpilotPrefix())
    self.params = Params()
    self.proc = process_config.managed_processes["bodyd"]
    self.assertIsInstance(self.proc, OptionalProcess)
    self.ioniq9 = car.CarParams.new_message(carFingerprint="HYUNDAI_IONIQ_9")
    self.other = car.CarParams.new_message(carFingerprint="HYUNDAI_IONIQ_5")
    self.empty = car.CarParams.new_message()  # before card publishes carParams

  def test_the_car_list_is_opendbcs(self):
    from opendbc.car.hyundai.ioniq9_body import IONIQ9_BODY_CARS
    from openpilot.system.manager import process_config
    self.assertEqual(set(process_config.HIONIQ_BODY_CARS), {str(c) for c in IONIQ9_BODY_CARS})

  def test_on_by_default_on_the_ioniq_9(self):
    self.assertTrue(self.proc.should_run(True, self.params, self.ioniq9))
    self.assertFalse(self.proc.should_run(False, self.params, self.ioniq9))
    # the default 0 the manager stores for HioniqBody does not stop it
    self.params.put_bool("HioniqBody", False, block=True)
    self.assertTrue(self.proc.should_run(True, self.params, self.ioniq9))

  def test_off_switch_on_the_ioniq_9(self):
    self.params.put_bool("HioniqBodyOff", True, block=True)
    self.assertFalse(self.proc.should_run(True, self.params, self.ioniq9))
    self.params.put_bool("HioniqBody", True, block=True)  # the other cars' opt-in does not override it
    self.assertFalse(self.proc.should_run(True, self.params, self.ioniq9))

  def test_other_cars_and_no_carparams_stay_opt_in(self):
    self.assertFalse(self.params.get_default_value("HioniqBody"))
    self.assertFalse(self.params.get_default_value("HioniqBodyOff"))
    for CP in (self.other, self.empty, None):
      with self.subTest(CP=CP and CP.carFingerprint):
        self.params.remove("HioniqBody")
        self.assertFalse(self.proc.should_run(True, self.params, CP))
        self.params.put_bool("HioniqBody", True, block=True)
        self.assertTrue(self.proc.should_run(True, self.params, CP))
        self.assertFalse(self.proc.should_run(False, self.params, CP))


if __name__ == "__main__":
  unittest.main()
