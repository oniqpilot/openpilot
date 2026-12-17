"""The schema reservation: four Event slots, their services, params and guard paths are reserved and inert.

Each tab extends only its own struct later; until then nothing publishes, every param defaults off and nothing runs.
"""
import unittest

from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.params import Params, ParamKeyType
from openpilot.oniq.guard import guard

# Event slot name -> (ordinal kept from customReservedN, whether the service is logged)
SLOTS = {"oniqNavi": (111, True), "oniqLongPlan": (112, True), "hioniqBody": (113, True), "hioniqFrame": (114, False)}
PARAMS = {"OniqNavi": ParamKeyType.BOOL, "OniqLongPack": ParamKeyType.INT,
          "HioniqBody": ParamKeyType.BOOL, "HioniqFrame": ParamKeyType.BOOL}


class TestSchemaReserve(unittest.TestCase):
  def test_event_slots_round_trip(self):
    for name, (ordinal, _) in SLOTS.items():
      with self.subTest(name):
        field = log.Event.schema.fields[name]
        self.assertEqual(field.proto.ordinal.explicit, ordinal)
        event = log.Event.new_message()
        msg = event.init(name)
        msg.version = 1
        msg.enabled = True
        msg.ts = 123456789
        with log.Event.from_bytes(event.to_bytes()) as back:
          self.assertEqual(back.which(), name)
          got = getattr(back, name)
          self.assertEqual((got.version, got.enabled, got.ts), (1, True, 123456789))

  def test_old_reserved_names_are_gone(self):
    for n in range(4, 8):
      self.assertNotIn(f"customReserved{n}", log.Event.schema.fields)

  def test_services(self):
    for name, (_, logged) in SLOTS.items():
      with self.subTest(name):
        self.assertIn(name, SERVICE_LIST)
        self.assertEqual(SERVICE_LIST[name].should_log, logged)
        self.assertGreater(SERVICE_LIST[name].frequency, 0)

  def test_params_exist_and_default_off(self):
    params = Params()
    for key, typ in PARAMS.items():
      with self.subTest(key):
        self.assertEqual(params.get_type(key), typ)
        self.assertEqual(params.get_default_value(key), 0 if typ == ParamKeyType.INT else False)

  def test_guard_allows_reserved_dirs_only(self):
    allowed = guard.read_allowed()
    inside = ["openpilot/oniq/navi/a.py", "openpilot/oniq/long/a.py", "openpilot/oniq/body/a.py",
              "openpilot/selfdrive/hioniq/a.py"]
    self.assertEqual(guard.path_problems(inside, allowed), [])
    outside = ["openpilot/selfdrive/hioniqx/a.py", "openpilot/selfdrive/other/a.py"]
    self.assertEqual(guard.path_problems(outside, allowed), outside)
    # oniq/ is allowed as a whole, so only the selfdrive/hioniq/ line is load-bearing: it must be listed on its own
    self.assertIn("openpilot/selfdrive/hioniq/", allowed)
    for d in ("navi", "long", "body"):
      self.assertIn(f"openpilot/oniq/{d}/", allowed)


if __name__ == "__main__":
  unittest.main()
