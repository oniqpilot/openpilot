"""What our layer relies on in the stock v1.0 core, one test per contract row in CONTRACTS.md.

These are acceptance checks for porting: they pin the stock interfaces each slice plugs into. When an upstream bump
breaks one, the slice that owns the row adapts first. Nothing here touches a car, a device or drive data.
"""
import inspect
import re
import tempfile
import unittest
from pathlib import Path

from openpilot.oniq.schema.table import FORK_TSV, STOCK_TSV, clash, read_tsv


def members(table, space):
  return {name: (ordinal, typ) for (s, ordinal), (name, typ) in table.items() if s == space}


class TestSlice1MessageBoundary(unittest.TestCase):
  def setUp(self):
    self.stock = read_tsv(STOCK_TSV)

  def test_fork_slots_upstream_keeps_for_forks(self):
    event = members(self.stock, "Event")
    for i in range(20):
      self.assertIn(f"customReserved{i}", event)
    for i in range(3):
      self.assertEqual(event[f"customReservedRawData{i}"][1], "data")

  def test_custom_services_need_services_py(self):
    # services.py registers only customReservedRawData0: each custom service we publish adds a line there (a stock
    # file: allowed_paths.txt entry with the slice that needs it)
    from openpilot.cereal.services import SERVICE_LIST
    self.assertEqual([s for s in SERVICE_LIST if s.startswith("customReserved")], ["customReservedRawData0"])

  def test_collision_table_is_current(self):
    from openpilot.oniq.schema.table import HERE
    rows = clash(read_tsv(FORK_TSV), self.stock)
    with open(HERE / "clash_fork_vs_stock.tsv") as f:
      committed = [tuple(line.rstrip("\n").split("\t")) for line in f if not line.startswith("#")]
    self.assertEqual(committed, [tuple(map(str, r)) for r in rows])

  def test_known_collisions(self):
    rows = {(r[0], r[1]): (r[2], r[3]) for r in clash(read_tsv(FORK_TSV), self.stock)}
    self.assertEqual(rows[("Event", 152)], ("youtubeRoadEncodeData:EncodeData", "chestnutState:ChestnutState"))
    self.assertEqual(rows[("Event", 153)], ("youtubeRoadEncodeIdx:EncodeIndex", "chestnutGpuState:ChestnutState"))
    self.assertEqual([rows[("CarState", o)][0].split(":")[0] for o in range(58, 62)],
                     ["vCluRatio", "logCarrot", "softHoldActive", "activateCruise"])
    self.assertEqual([rows[("CarState", o)][1].split(":")[0] for o in range(58, 62)],
                     ["steeringDisengage", "stockLkas", "blockPcmEnable", "carNotReady"])
    # same bits, different unit: absolute in the fork, per kg in stock
    self.assertEqual(rows[("CarParams", 22)], ("rotationalInertia:float32", "rotationalInertiaPerMass:float32"))


class TestSlice2ReceivePath(unittest.TestCase):
  def test_interface_api(self):
    from opendbc.car.interfaces import CarInterfaceBase, CarStateBase
    self.assertEqual(list(inspect.signature(CarInterfaceBase.get_params).parameters)[:5],
                     ["candidate", "fingerprint", "car_fw", "alpha_long", "is_release"])
    self.assertIn("update", CarStateBase.__dict__)

  def test_hyundai_flags_the_bridge_reads(self):
    from opendbc.car.hyundai.values import CAR, HyundaiFlags
    self.assertEqual(HyundaiFlags.CANFD, 1 << 13)  # hioniq_bridge/frame.py _HYUNDAI_CANFD
    self.assertFalse(hasattr(HyundaiFlags, "RADAR_GROUP1"))  # fork HyundaiExtFlags: CarParams.extFlags is fork-only
    # v1.0's opendbc has no Ioniq 9; slice 2 added it in our fork (pins.tsv). The fork's ANGLE_CONTROL was 1 << 24, which
    # is HAS_LDA_BUTTON in stock: ours is 1 << 28, so raw CarParams.flags never compare across fork and stock logs.
    self.assertEqual([c for c in CAR if "IONIQ_9" in c.name], [CAR.HYUNDAI_IONIQ_9])
    self.assertEqual(HyundaiFlags.ANGLE_CONTROL, 1 << 28)
    self.assertEqual(HyundaiFlags.HAS_LDA_BUTTON, 1 << 24)

  def test_car_structs_come_from_opendbc(self):
    import openpilot.cereal
    from opendbc.car.structs import car
    self.assertFalse(hasattr(openpilot.cereal, "car"))  # hioniq_bridge/live.py imports car from openpilot.cereal
    self.assertTrue(hasattr(car, "CarParams"))


class TestSlice3Safety(unittest.TestCase):
  def test_safety_lives_in_opendbc(self):
    from pathlib import Path

    import opendbc
    modes = Path(opendbc.__file__).parent / "safety" / "modes"
    self.assertTrue((modes / "hyundai_canfd.h").is_file())
    self.assertTrue((modes / "hyundai_common.h").is_file())
    # slice 3 added the CAN-FD angle mode (LFA_ALT 0xCB) under safety param 1024 in our fork
    self.assertIn("HYUNDAI_PARAM_CANFD_ANGLE_STEERING = 1024", (modes / "hyundai_canfd.h").read_text())


class TestSlice4Longitudinal(unittest.TestCase):
  def test_planner_modules(self):
    from openpilot.selfdrive.controls.lib import longcontrol, longitudinal_planner
    self.assertTrue(hasattr(longitudinal_planner, "LongitudinalPlanner"))
    self.assertTrue(hasattr(longcontrol, "LongControl"))

  def test_no_fork_plan_fields(self):
    plan = members(read_tsv(STOCK_TSV), "LongitudinalPlan")
    for fork_field in ("xState", "trafficState", "signalObservationColor"):
      self.assertNotIn(fork_field, plan)


class TestSlice56Bridge(unittest.TestCase):
  def test_msgq_has_no_remote_address(self):
    from openpilot.cereal import messaging
    self.assertEqual(list(inspect.signature(messaging.sub_sock).parameters), ["endpoint", "poller", "conflate", "timeout"])
    self.assertNotIn("addr", inspect.signature(messaging.SubMaster).parameters)

  def test_services_the_bridge_subscribes(self):
    from openpilot.cereal.services import SERVICE_LIST
    for service in ("carState", "modelV2", "radarState", "radarTracks", "carParams", "navInstruction", "selfdriveState",
                    "can", "longitudinalPlan", "carControl", "extrinsicsCalibration", "pandaStates"):
      self.assertIn(service, SERVICE_LIST)
    for fork_service in ("liveTracks", "liveCalibration", "carrotNavi", "carrotMan"):
      self.assertNotIn(fork_service, SERVICE_LIST)

  def test_manager_hooks(self):
    from openpilot.system.manager import process_config
    for hook in ("always_run", "only_onroad", "only_offroad", "and_", "or_"):
      self.assertTrue(callable(getattr(process_config, hook)))
    self.assertNotIn("bridge", process_config.managed_processes)  # stock 1.0 dropped the ZMQ bridge


# Params keys the release b5f3039c hioniq code reads or writes (openpilot/selfdrive/hioniq, not tests): a subset of the
# fork registry (schema/fork/common/params_keys.h), which has 336 keys stock v1.0 does not.
FORK_PARAM_KEYS = ("HioniqBridgeEnabled", "HioniqBridgeLaunches", "HioniqBridgeStarts", "HioniqBridgeStatus",
                   "HioniqBridgeToken", "HioniqBridgeTripped", "HioniqFrameLog", "IonpilotAutoFetch", "IonpilotNewRelease",
                   "IonpilotParkedUpdate", "IonpilotTargetBranch", "IonpilotUpdateApplyRequest")
# Fork keys a slice kept on purpose (added to params_keys.h with an allowed_paths.txt line). Same name and type as the
# fork; LaneChangeNeedTorque's default is 1 here (fork: 0), PM decision 2026-12-17.
KEPT_FORK_PARAM_KEYS = ("LaneChangeNeedTorque",  # lever-only lane change, oniq/lanechange
                        # hioniq app bridge, selfdrive/hioniq (HioniqFrameLog defaults to 0 here, fork: 1)
                        "HioniqBridgeLaunches", "HioniqBridgeStarts", "HioniqBridgeStatus", "HioniqBridgeToken",
                        "HioniqBridgeTripped", "HioniqFrameLog",
                        "SmoothStop",  # smooth stop, opendbc hyundai smooth_stop.py (default 1 as the fork)
                        "StandstillSteerTest")  # standstill steering test, opendbc hyundai standstill_steer_test.py (off, cleared with the car)


class TestSlice69Params(unittest.TestCase):
  """Params is a fixed registry: a key not in common/params_keys.h raises UnknownKeyName on get and put."""

  @classmethod
  def setUpClass(cls):
    import openpilot.common
    from openpilot.oniq.schema.table import HERE
    keys = re.compile(r'\{"([A-Za-z0-9_]+)", \{')
    cls.registry = set(keys.findall((Path(openpilot.common.__file__).parent / "params_keys.h").read_text()))
    cls.fork_registry = set(keys.findall((HERE / "fork" / "common" / "params_keys.h").read_text()))

  def test_fork_registry(self):
    # what the slices choose from: each fork key they keep is added to params_keys.h on purpose
    self.assertEqual(len(self.fork_registry - self.registry) + len(KEPT_FORK_PARAM_KEYS), 336)
    self.assertLessEqual(set(KEPT_FORK_PARAM_KEYS), self.fork_registry & self.registry)
    self.assertLessEqual(set(FORK_PARAM_KEYS) - set(KEPT_FORK_PARAM_KEYS), self.fork_registry - self.registry)
    self.assertIn("ExperimentalMode", self.fork_registry)

  def test_stock_keys_we_read(self):
    for key in ("CarParams", "CarParamsCache", "CarParamsPersistent", "CarParamsPrevRoute", "DoReboot", "UpdaterState",
                "UpdaterTargetBranch", "OpenpilotEnabledToggle", "IsMetric", "LongitudinalPersonality"):
      self.assertIn(key, self.registry)

  def test_our_keys_are_not_registered(self):
    # each one needs a params_keys.h entry: a stock file, so an allowed_paths.txt line in the slice that adds it
    for key in set(FORK_PARAM_KEYS) - set(KEPT_FORK_PARAM_KEYS):
      self.assertNotIn(key, self.registry)

  def test_experimental_mode_param_is_gone(self):
    self.assertEqual([k for k in self.registry if "Experimental" in k], [])

  def test_unregistered_key_raises(self):
    from openpilot.common.params import Params, UnknownKeyName
    with tempfile.TemporaryDirectory() as d:
      params = Params(d)
      params.check_key("CarParams")
      with self.assertRaises(UnknownKeyName):
        params.check_key(FORK_PARAM_KEYS[0])


class TestSlice7Guidance(unittest.TestCase):
  def test_stock_navigation(self):
    from openpilot.system.manager.process_config import managed_processes
    self.assertIn("navd", managed_processes)
    nav = members(read_tsv(STOCK_TSV), "NavInstruction")
    for field in ("maneuverDistance", "maneuverType", "maneuverModifier", "speedLimit", "distanceRemaining", "timeRemaining"):
      self.assertIn(field, nav)


class TestSlice8Overtake(unittest.TestCase):
  def test_desire_meta(self):
    meta = members(read_tsv(STOCK_TSV), "ModelDataV2.MetaData")
    self.assertIn("laneChangeState", meta)
    self.assertNotIn("overtakeState", meta)


class TestSlice9Release(unittest.TestCase):
  def test_updater(self):
    from openpilot.system.manager.process_config import managed_processes
    self.assertIn("updated", managed_processes)


if __name__ == "__main__":
  unittest.main()
